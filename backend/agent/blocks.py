"""State -> UI blocks. Deterministic: the UI is a pure function of checkpointed state (+ the
provisional route orders streamed by in-flight sequencing branches). That is what makes a
page refresh safe: rebuild from the checkpoint and you get the same blocks."""
from __future__ import annotations

from agent import llm
from agent.invalidation import NODE_ORDER
from agent.planning import Ctx
from agent.spec import validate_block
from agent.state import fact
from core.arithmetic import min_to_hm


def _stop(ctx: Ctx, jid: str, st: dict | None, inserted: bool) -> dict:
    j = ctx.jobs[jid]
    d = {"job_id": jid, "site": j["site"], "zone": j["zone"], "skill": j["skill"], "priority": j["priority"],
         "window": f"{j['window_start']}–{j['window_end']}", "senior": jid in ctx.senior_jobs, "inserted": inserted,
         "hard_deadline": ctx.deadlines.get(j["zone"])}
    if st:
        d.update(arrival=min_to_hm(st["arrival"]), departure=min_to_hm(st["departure"]), arrival_min=st["arrival"],
                 departure_min=st["departure"], travel_in=st["travel_in"], late=st["late"], early=st["early"])
    return d


def _tech(ctx, t):
    x = ctx.techs[t]
    return {"id": t, "name": x["name"], "level": x["level"], "home_zone": x["home_zone"], "shift_start": x["shift_start"], "shift_end": x["shift_end"]}


def _change(t, cur_ids, cur_arr, baseline):
    if baseline is None:
        return {"status": None}
    b_sched = baseline["schedules"].get(t)
    b_route = (baseline["routes"].get(t) or {}).get("job_ids")
    if b_route is None:
        return {"status": "new", "detail": "New route", "moved_in": cur_ids}
    moved_in = [j for j in cur_ids if j not in b_route]
    moved_out = [j for j in b_route if j not in cur_ids]
    if cur_ids == b_route:
        if b_sched and cur_arr is not None and b_sched["job_ids"] == cur_ids and b_sched["arrivals"] != cur_arr:
            return {"status": "times_shifted", "detail": "Same jobs and order; times moved"}
        return {"status": "unchanged", "detail": "Survived the correction untouched"}
    if not moved_in and not moved_out:
        return {"status": "changed", "detail": "Re-sequenced", "moved_in": [], "moved_out": []}
    return {"status": "changed", "detail": "Jobs moved", "moved_in": moved_in, "moved_out": moved_out}


def build_blocks(state: dict, provisional: dict | None = None, running_node: str | None = None, interrupt: dict | None = None) -> list[dict]:
    provisional = provisional or {}
    blocks: list[dict] = []
    data = state.get("data")
    status = state.get("status") or "intake"
    epoch = state.get("epoch", 0)
    revs = state.get("revisions") or []
    latest = revs[-1] if revs else None
    baseline = latest["baseline"] if latest else None
    in_progress = status not in ("complete", "blocked")
    if interrupt:
        status = "clarifying"

    ctx = Ctx.from_state(state) if data else None
    routes = state.get("routes") or {}
    sch = state.get("schedules") or {}
    unassigned = state.get("unassigned") or {}
    rp = state.get("route_plan") or {}
    blocks.append({"id": "header", "type": "plan_header", "data": {
        "date": fact(state, "plan:date"), "status": status, "epoch": epoch, "path": rp.get("path"), "path_reason": rp.get("reason"),
        "fleet": fact(state, "fleet:size"), "vans_used": len([r for r in routes.values() if r["job_ids"]]),
        "jobs_total": len(ctx.included) if ctx else 0, "jobs_scheduled": sum(len(s["job_ids"]) for s in sch.values()),
        "message": state.get("message"), "provider": llm.PROVIDER(), "running_node": running_node if in_progress else None}})

    if interrupt:
        blocks.append({"id": "clarify", "type": "clarify_prompt", "data": {"round": interrupt.get("round", 1), "questions": interrupt.get("questions", [])}})

    # Revision diffs, newest first
    for rev in reversed(revs):
        e = rev["epoch"]
        logs = [lg for lg in state.get("node_log") or [] if lg["epoch"] == e]
        reran = [{"node": lg["node"], "items": lg["recomputed"], "tier": lg["tier"], "note": lg["note"]} for lg in logs if lg["work"] and lg["node"] != "revise"]
        ran_nodes = {r["node"] for r in reran}
        skipped = [n for n in NODE_ORDER if n not in ran_nodes and n != "compose"]
        b = rev["baseline"]
        survived, changed, removed = [], [], []
        if e == epoch:
            for t in sorted(set(b["routes"]) | set(routes)):
                cur = (routes.get(t) or {}).get("job_ids")
                old = (b["routes"].get(t) or {}).get("job_ids")
                cur_arr = [s["arrival"] for s in sch[t]["stops"]] if t in sch else None
                old_s = b["schedules"].get(t) or {}
                old_arr = old_s.get("arrivals") if old_s.get("job_ids") == old else None  # baseline may be untimed (mid-stream)
                if cur is None and old is not None:
                    removed.append(t)
                elif cur == old and (cur_arr == old_arr or cur_arr is None or old_arr is None):
                    survived.append(t)
                else:
                    changed.append(t)
        else:
            survived = rev.get("preserved_routes_at_invalidation", [])
        name = lambda t: ctx.techs[t]["name"] if ctx and t in ctx.techs else t  # noqa: E731
        blocks.append({"id": f"revision:{e}", "type": "revision_diff", "data": {
            "epoch": e, "corrections": [{"text": c["text"], "patches": c["patches"]} for c in rev["corrections"]],
            "changed_facts": [{"key": k, **{kk: vv for kk, vv in v.items()}} for k, v in rev["changed_facts"].items()],
            "notes": rev["notes"], "resume_from": rev["resume_from"], "reran": reran, "skipped": skipped,
            "survived_routes": [name(t) for t in survived], "changed_routes": [name(t) for t in changed],
            "removed_routes": [name(t) for t in removed], "plan_was_complete": rev["plan_was_complete"],
            "in_progress": e == epoch and in_progress}})

    if ctx:
        shown = set()
        for t in sorted(set(routes) | set(provisional)):
            r = routes.get(t)
            if r:
                job_ids, inserted = r["job_ids"], set(r.get("inserted") or [])
                if r.get("epoch") != epoch:
                    inserted = set()
            else:
                job_ids, inserted = provisional[t], set()
            s = sch.get(t)
            if s and s["job_ids"] != job_ids:
                s = None
            stops_by = {st["job_id"]: st for st in s["stops"]} if s else {}
            cur_arr = [st["arrival"] for st in s["stops"]] if s else None
            d = {"tech": _tech(ctx, t), "state": "scheduled" if s else "sequenced",
                 "stops": [_stop(ctx, j, stops_by.get(j), j in inserted) for j in job_ids],
                 "reason": (r or {}).get("reason"), "source": (r or {}).get("source", "provisional"),
                 "change": _change(t, job_ids, cur_arr, baseline)}
            if s:
                d.update(end_of_route=min_to_hm(s["end_of_route"]), end_min=s["end_of_route"], travel_minutes=s["travel_minutes"],
                         overtime_minutes=s["overtime_minutes"], cost=s["cost"])
            blocks.append({"id": f"route:{t}", "type": "route_timeline", "data": d})
            shown.add(t)
        if baseline:
            for t, br in sorted((baseline.get("routes") or {}).items()):
                if t in shown or t not in ctx.techs:
                    continue
                blocks.append({"id": f"route:{t}", "type": "route_timeline", "data": {
                    "tech": _tech(ctx, t), "state": "removed", "stops": [_stop(ctx, j, None, False) for j in br["job_ids"] if j in ctx.jobs],
                    "reason": None, "source": "removed", "change": {"status": "removed", "detail": "Route withdrawn", "moved_out": br["job_ids"]}}})

        if state.get("assignments") or unassigned or status == "complete":
            blocks.append({"id": "unassigned", "type": "unassigned_jobs", "data": {
                "total_jobs": len(ctx.included),
                "jobs": [{"job_id": j, "site": ctx.jobs[j]["site"], "skill": ctx.jobs[j]["skill"], "priority": ctx.jobs[j]["priority"],
                          "kind": u["kind"], "reason": u["reason"]} for j, u in sorted(unassigned.items()) if j in ctx.jobs]}})

        cost = state.get("cost")
        if cost:
            tot = cost["totals"]
            bt = baseline["cost_total"] if baseline else None
            blocks.append({"id": "cost", "type": "cost_summary", "data": {**{k: tot[k] for k in ("labour", "travel", "overtime", "penalties", "total", "travel_minutes", "overtime_minutes", "late_count", "routes")},
                                                                          "baseline_total": bt, "delta": (tot["total"] - bt) if bt is not None else None}})
        rk = state.get("risk")
        if rk:
            row = rk.get("row")
            blocks.append({"id": "risk", "type": "risk_note", "data": {
                "assumption": rk["assumption"], "mitigation": rk["mitigation"], "source": rk.get("source", "heuristic"),
                "evidence": {"kind": row["kind"], "job_id": row["job_id"], "tech": ctx.techs[row["tech_id"]]["name"], "slack_min": row["slack"], "detail": row["detail"]} if row else None}})

    blocks.append({"id": "correction_bar", "type": "correction_bar", "data": {
        "enabled": status != "blocked",
        "suggestions": ["Ravi's out sick", "Job 7 just became an emergency", "Only three vans, one's in the shop", "Ravi's back, actually"]}})

    out = []
    for b in blocks:
        try:
            out.append(validate_block(b))
        except Exception as e:  # never send a malformed block
            out.append({"id": b["id"], "type": "error", "data": {"message": f"block failed validation: {e}"[:300]}})
    return out
