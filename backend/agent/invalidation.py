"""Blast-radius computation for barge-in. The centre of the design; see DESIGN.md.

Mechanism (not a correction-type lookup table):

1. A correction is parsed into *fact patches*: `tech:T1:available=False`, `fleet:size=3`,
   `job:J07:priority=emergency`, `zone:BAN:deadline=14:00`, `job:J05:included=False`.
   Correction-type knowledge lives only in that parser.
2. Every planning artifact records, when it is created, the fact keys it read (`deps`):
     eligibility[J]  <- job:J:included, job:J:senior, tech:T:available for every T with J's skill
     assignment[J]   <- job:J:included, job:J:senior, tech:<assignee>:available, fleet:size
     route[T]  order <- tech:T:available, job:j:priority for j on it, zone:z:deadline for zones on it
               membership <- assignment[j] for j on it      (artifact -> artifact edge)
     unassigned[J]   <- job:J:*, tech:T:available for T with the skill, fleet:size, zone deadline,
                        job:*:included (a cancellation elsewhere may free capacity)
     route_plan      <- fleet:size
     schedule[T] / cost / risk <- derived; keyed by a signature of their inputs and recomputed
                        whenever that signature no longer matches.
   Every artifact implicitly depends on plan:date.
3. Invalidation = artifacts whose deps intersect the changed keys, closed over the
   artifact->artifact edges. Two strengths for routes:
     * an *order* dep changed  -> the route is dropped and re-sequenced;
     * only *membership* changed (a job left) -> the route is patched: departed jobs removed,
       remaining order kept. Nothing about the remaining jobs' order was invalidated.
4. Resume point = the earliest node in topological order that now has missing work. Every
   node is incremental: it computes only missing artifacts and reuses the rest.

The deps are hand-declared per artifact type, which is the honest limit: the *rules* are a
small dependency schema I wrote, not something inferred. A fully general version would
record reads automatically (wrap the fact store so every `fact()` call during an artifact's
computation is captured, as Salsa/Adapton-style incremental systems do). See DESIGN.md.
"""
from __future__ import annotations

import hashlib
import json
from fnmatch import fnmatchcase

NODE_ORDER = ["intake", "router", "eligibility", "assignment", "sequencing", "schedule", "costing", "risk", "compose"]


def sig(obj) -> str:
    return hashlib.sha1(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:12]


def route_sig(route: dict) -> str:
    return sig(route["job_ids"])


def schedules_sig(schedules: dict) -> str:
    return sig({t: s.get("route_sig") for t, s in sorted(schedules.items())})


def _hit(deps, changed: set[str]) -> bool:
    if "plan:date" in changed:
        return True
    for d in deps or []:
        if "*" in d:
            if any(fnmatchcase(c, d) for c in changed):
                return True
        elif d in changed:
            return True
    return False


def compute_invalidation(state: dict, changed: set[str]) -> dict:
    """Which artifacts the changed facts invalidate. Pure function of state; no writes."""
    elig = sorted(j for j, e in (state.get("eligibility") or {}).items() if _hit(e.get("deps"), changed))
    assign = sorted(j for j, a in (state.get("assignments") or {}).items() if _hit(a.get("deps"), changed))
    unassigned = sorted(j for j, u in (state.get("unassigned") or {}).items() if _hit(u.get("deps"), changed))
    reseq, patched = [], {}
    gone = set(assign)
    for t, r in sorted((state.get("routes") or {}).items()):
        if _hit(r.get("deps"), changed):
            reseq.append(t)
        elif gone & set(r["job_ids"]):
            patched[t] = [j for j in r["job_ids"] if j in gone]
    rp = state.get("route_plan")
    route_plan = bool(rp) and _hit(rp.get("deps"), changed)
    return {
        "eligibility": elig,
        "assignments": assign,
        "unassigned": unassigned,
        "routes_resequence": reseq,
        "routes_patched": patched,
        "route_plan": route_plan,
        "date_changed": "plan:date" in changed,
    }


def tombstones(state: dict, inv: dict, epoch: int) -> dict:
    """State update that applies an invalidation atomically (one superstep)."""
    if inv["date_changed"]:
        reset = {"__reset__": True}
        return {"eligibility": reset, "assignments": reset, "routes": reset, "schedules": reset, "unassigned": reset,
                "route_plan": None, "cost": None, "risk": None, "data": None}
    upd: dict = {
        "eligibility": {j: None for j in inv["eligibility"]},
        "assignments": {j: None for j in inv["assignments"]},
        "unassigned": {j: None for j in inv["unassigned"]},
        "routes": {},
        "schedules": {},
    }
    routes = state.get("routes") or {}
    for t in inv["routes_resequence"]:
        upd["routes"][t] = None
        upd["schedules"][t] = None
    for t, removed in inv["routes_patched"].items():
        keep = [j for j in routes[t]["job_ids"] if j not in removed]
        if keep:
            upd["routes"][t] = {**routes[t], "job_ids": keep, "source": "patched", "epoch": epoch,
                                "reason": routes[t]["reason"], "removed": removed}
        else:
            upd["routes"][t] = None
        upd["schedules"][t] = None
    if inv["route_plan"]:
        upd["route_plan"] = None
    return upd


def anything(inv: dict) -> bool:
    return bool(inv["eligibility"] or inv["assignments"] or inv["unassigned"] or inv["routes_resequence"]
                or inv["routes_patched"] or inv["route_plan"] or inv["date_changed"])


def work_needed(state: dict, node: str) -> bool:
    """Does `node` have anything to compute in this state? Drives the resume point."""
    from agent.state import fact

    data = state.get("data")
    if node == "intake":
        return not state.get("intake") or not data or data.get("date") != fact(state, "plan:date")
    included = {j for j in (data or {}).get("jobs", {}) if fact(state, f"job:{j}:included", True)}
    if node == "router":
        return not state.get("route_plan")
    if node == "eligibility":
        el = state.get("eligibility") or {}
        return bool(included - set(el)) or bool(set(el) - included)
    if node == "assignment":
        a, u = state.get("assignments") or {}, state.get("unassigned") or {}
        return bool(included - set(a) - set(u)) or bool(set(a) - included)
    if node == "sequencing":
        routes = state.get("routes") or {}
        techs = {a["tech"] for a in (state.get("assignments") or {}).values()}
        return any(t not in routes for t in techs)
    if node == "schedule":
        routes, sch = state.get("routes") or {}, state.get("schedules") or {}
        return any(sch.get(t, {}).get("route_sig") != route_sig(r) for t, r in routes.items()) or bool(set(sch) - set(routes))
    if node in ("costing", "risk"):
        art = state.get("cost" if node == "costing" else "risk")
        return not art or art.get("sig") != schedules_sig(state.get("schedules") or {})
    return node == "compose"


def resume_point(state: dict) -> str:
    for n in NODE_ORDER:
        if work_needed(state, n):
            return n
    return "compose"
