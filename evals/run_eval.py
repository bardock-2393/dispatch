"""Golden-set evaluation. Usage (from repo root):

    .venv/bin/python evals/run_eval.py                 # offline provider (deterministic stand-in)
    DISPATCH_LLM_PROVIDER=openai OPENAI_API_KEY=... .venv/bin/python evals/run_eval.py

Writes evals/out/results.json and evals/out/RESULTS.md. Every metric says which provider
produced it. Offline numbers measure the deterministic machinery (arithmetic, blast radius,
plumbing); they say nothing about model quality, and RESULTS.md says so in its header.
"""
from __future__ import annotations

import asyncio
import json
import os
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "evals"))

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

import reference  # noqa: E402
from agent import llm, planning  # noqa: E402
from agent.graph import build  # noqa: E402
from agent.mcp_client import reset_bridge  # noqa: E402
from agent.runner import PlanRunner, _interrupt_of  # noqa: E402

GOLDEN = json.loads((ROOT / "evals" / "golden.json").read_text())["cases"]
OUT = ROOT / "evals" / "results" / os.environ.get("DISPATCH_LLM_PROVIDER", "offline")


# ------------------------------------------------------------------ running a case
async def run_plan(case, *, graph=None, mid_stream_correction=None, config_extra=None):
    g = graph or build(InMemorySaver())
    r = PlanRunner(g, case["id"])
    if config_extra:
        r.cfg = {**r.cfg, **config_extra}
    q = r.subscribe()
    t0 = time.perf_counter()
    await r.start(case["request"], case["today"])
    asked = []
    answers = list(case["clarify_answers"])
    first_block = first_route = None
    if mid_stream_correction:
        while True:
            ev = await q.get()
            if ev["event"] == "block" and ev["data"]["type"] == "route_timeline":
                break
            if ev["event"] == "idle":
                break
        await r.correct(mid_stream_correction)
    while True:
        await r.wait()
        snap = await g.aget_state(r.cfg)
        it = _interrupt_of(snap)
        if not it:
            break
        asked.append(sorted({qq["field"] for qq in it["questions"]}))
        if not answers:
            break
        await r.answer(answers.pop(0))
    for item in r.timeline:
        if item["event"] == "block" and first_block is None:
            first_block = item["t"]
        if item["event"] == "block" and item["id"] and item["id"].startswith("route:") and first_route is None:
            first_route = item["t"]
    elapsed = time.perf_counter() - t0
    return g, r, {"asked": asked, "t_first_block": first_block, "t_first_route": first_route, "t_complete": elapsed}


async def state_of(g, r):
    return (await g.aget_state(r.cfg)).values


# ------------------------------------------------------------------ extraction
def extracted(state):
    raw = (state.get("intake") or {}).get("raw") or {}
    facts = state.get("facts") or {}
    by_src = lambda pref: {k: f["v"] for k, f in facts.items() if f["src"] == pref}  # noqa: E731
    fi = by_src("intake")
    return {
        "date": raw.get("date"),
        "van_count": raw.get("van_count"),
        "stated_job_count": raw.get("stated_job_count"),
        "unavailable": sorted(k.split(":")[1] for k, v in fi.items() if k.startswith("tech:") and v is False),
        "priority_overrides": {k.split(":")[1]: v for k, v in fi.items() if k.endswith(":priority")},
        "zone_deadlines": {k.split(":")[1]: v for k, v in fi.items() if k.endswith(":deadline")},
        "senior_jobs": sorted(k.split(":")[1] for k, v in fi.items() if k.endswith(":senior") and v),
        "cancelled": sorted(k.split(":")[1] for k, v in fi.items() if k.endswith(":included") and v is False),
    }


# raw priority overrides on a job not booked that day never become facts; compare on raw then
def extracted_raw_prio(state):
    raw = (state.get("intake") or {}).get("raw") or {}
    return {f"J{p['job_number']:02d}": p["priority"] for p in raw.get("priority_overrides", [])}


FIELDS = ["date", "van_count", "stated_job_count", "unavailable", "priority_overrides", "zone_deadlines", "senior_jobs", "cancelled"]


def empty(v):
    return v in (None, [], {}, "")


# ------------------------------------------------------------------ arithmetic exactness
def check_arithmetic(blocks):
    checks = mismatches = 0
    details = []
    routes = [b for b in blocks if b["type"] == "route_timeline" and b["data"]["state"] == "scheduled"]
    tot = defaultdict(int)
    for b in routes:
        d = b["data"]
        ref = reference.route(d["tech"]["id"], [s["job_id"] for s in d["stops"]])
        for s, rs in zip(d["stops"], ref["stops"]):
            for k_ui, val in (("arrival_min", rs["arrival"]), ("departure_min", rs["departure"]), ("travel_in", rs["travel_in"]), ("late", rs["late"])):
                checks += 1
                if s[k_ui] != val:
                    mismatches += 1
                    details.append(f"{b['id']} {s['job_id']} {k_ui} ui={s[k_ui]} ref={val}")
            checks += 1
            if s["arrival"] != f"{rs['arrival'] // 60:02d}:{rs['arrival'] % 60:02d}":
                mismatches += 1
                details.append(f"{b['id']} {s['job_id']} arrival string")
        for k_ui, val in (("end_min", ref["end"]), ("travel_minutes", ref["travel"]), ("overtime_minutes", ref["overtime"])):
            checks += 1
            if d[k_ui] != val:
                mismatches += 1
                details.append(f"{b['id']} {k_ui} ui={d[k_ui]} ref={val}")
        for k in ("labour", "travel", "overtime", "penalties", "total"):
            checks += 1
            tot[k] += ref["cost"][k]
            if d["cost"][k] != ref["cost"][k]:
                mismatches += 1
                details.append(f"{b['id']} cost.{k} ui={d['cost'][k]} ref={ref['cost'][k]}")
    cost = next((b["data"] for b in blocks if b["type"] == "cost_summary"), None)
    if cost and routes:
        for k in ("labour", "travel", "overtime", "penalties", "total"):
            checks += 1
            if cost[k] != tot[k]:
                mismatches += 1
                details.append(f"cost_summary.{k} ui={cost[k]} ref={tot[k]}")
    return checks, mismatches, details


# ------------------------------------------------------------------ conservation / honesty
def conservation(state):
    ctx = planning.Ctx.from_state(state)
    on_routes = [j for r in (state.get("routes") or {}).values() for j in r["job_ids"]]
    un = state.get("unassigned") or {}
    dup = len(on_routes) != len(set(on_routes))
    missing = sorted(ctx.included - set(on_routes) - set(un))
    both = sorted(set(on_routes) & set(un))
    no_reason = sorted(j for j, u in un.items() if not u.get("reason"))
    # A job reported unservable that could in fact be inserted into the final plan = a false "can't do it"
    routes = {t: list(r["job_ids"]) for t, r in (state.get("routes") or {}).items()}
    servable_but_dropped = []
    for j in un:
        if j not in ctx.included:
            continue
        cands, _ = ctx.eligible(j)
        if planning.best_insertion(ctx, j, routes, cands):
            servable_but_dropped.append(j)
    return {"silent_drops": missing, "duplicates": dup, "both": both, "no_reason": no_reason, "servable_but_dropped": servable_but_dropped}


# ------------------------------------------------------------------ barge-in ground truth
# The brief's rules, per correction kind. `rerun` must do work, `skip` must not.
RULES = {
    "tech_unavailable": {"skip": {"intake", "router"}},
    "tech_available_undo": {"skip": {"intake", "router", "assignment", "sequencing"}},
    "job_priority": {"rerun": {"sequencing", "schedule"}, "skip": {"intake", "router", "eligibility", "assignment"}},
    "fleet": {"rerun": {"router", "assignment", "sequencing", "schedule"}, "skip": {"intake", "eligibility"}},
    "job_cancel": {"rerun": {"schedule"}, "skip": {"intake", "eligibility", "assignment", "sequencing"}},
    "zone_deadline": {"skip": {"intake", "router", "eligibility", "assignment"}},
    "unknown": {"skip": {"intake", "router", "eligibility", "assignment", "sequencing", "schedule", "costing", "risk"}},
}


def expected_blast(kind, target, base_routes, data):
    """Resolve the rule against the baseline: which routes must be invalidated, which must hold."""
    if kind == "tech_unavailable":
        inv = {target} if target in base_routes else set()
        return {"invalidated": inv, "must_hold_exact": set(), "may_receive": set(base_routes) - inv, "rerun_extra": {"eligibility"} | ({"assignment", "schedule"} if inv else set())}
    if kind == "job_priority":
        inv = {t for t, js in base_routes.items() if target in js}
        return {"invalidated": inv, "must_hold_exact": set(base_routes) - inv, "may_receive": set(), "rerun_extra": set() if inv else set()}
    if kind == "fleet":
        return {"invalidated": set(base_routes), "must_hold_exact": set(), "may_receive": set(), "rerun_extra": set()}
    if kind == "job_cancel":
        inv = {t for t, js in base_routes.items() if target in js}
        return {"invalidated": set(), "patched": inv, "must_hold_exact": set(base_routes) - inv, "may_receive": set(), "rerun_extra": set()}
    if kind == "zone_deadline":
        inv = {t for t, js in base_routes.items() if any(data["jobs"][j]["zone"] == target for j in js)}
        return {"invalidated": inv, "must_hold_exact": set(base_routes) - inv, "may_receive": set(), "rerun_extra": {"sequencing"} if inv else set()}
    if kind == "unknown":
        return {"invalidated": set(), "must_hold_exact": set(base_routes), "may_receive": set(), "rerun_extra": set()}
    if kind == "tech_available_undo":
        return {"invalidated": set(), "must_hold_exact": set(), "may_receive": set(), "rerun_extra": {"eligibility"}}
    raise ValueError(kind)


def is_subsequence(small, big):
    it = iter(big)
    return all(x in it for x in small)


async def eval_correction(g, r, corr, history):
    s0 = await state_of(g, r)
    base_routes = {t: list(x["job_ids"]) for t, x in (s0.get("routes") or {}).items()}
    base_arr = {t: [st["arrival"] for st in x["stops"]] for t, x in (s0.get("schedules") or {}).items()}
    exp = expected_blast(corr["kind"], corr["target"], base_routes, s0["data"])
    rule = RULES[corr["kind"]]
    await r.correct(corr["text"])
    await r.wait()
    s1 = await state_of(g, r)
    epoch = s1["epoch"]
    worked = {lg["node"] for lg in s1["node_log"] if lg["epoch"] == epoch and lg["work"]}
    new_routes = {t: list(x["job_ids"]) for t, x in (s1.get("routes") or {}).items()}
    new_arr = {t: [st["arrival"] for st in x["stops"]] for t, x in (s1.get("schedules") or {}).items()}
    rev = s1["revisions"][-1]
    actual_inv = set(rev["invalidated"].get("routes_resequence", [])) | set(rev["invalidated"].get("restored_routes", []))
    problems = []
    need = set(rule.get("rerun", set())) | exp["rerun_extra"]
    if need - worked:
        problems.append(f"should have re-run {sorted(need - worked)}")
    if rule["skip"] & worked:
        problems.append(f"should NOT have re-run {sorted(rule['skip'] & worked)}")
    if corr["kind"] in ("tech_unavailable", "job_priority", "zone_deadline") and actual_inv != exp["invalidated"]:
        problems.append(f"invalidated routes {sorted(actual_inv)} != expected {sorted(exp['invalidated'])}")
    if corr["kind"] == "fleet" and set(rev["invalidated"].get("assignments", [])) != set(j for js in base_routes.values() for j in js):
        problems.append("fleet change did not invalidate every assignment")
    for t in exp["must_hold_exact"]:
        if new_routes.get(t) != base_routes[t] or new_arr.get(t) != base_arr.get(t):
            problems.append(f"route {t} should have held exactly")
    for t in exp.get("may_receive", set()):
        if t in new_routes and not is_subsequence(base_routes[t], new_routes[t]):
            problems.append(f"route {t} lost or reordered its own jobs")
        if t not in new_routes:
            problems.append(f"route {t} vanished")
    if corr["kind"] == "tech_unavailable" and corr["target"] in new_routes:
        problems.append("sick technician still has a route")
    if corr["kind"] == "job_priority":
        for t, js in new_routes.items():
            if corr["target"] in js:
                lead = [j for j in js if planning.Ctx.from_state(s1).jobs[j]["priority"] == "emergency"]
                if js[: len(lead)] != lead:
                    problems.append("emergency job not at the front of its route")
    if corr["kind"] == "job_cancel":
        if any(corr["target"] in js for js in new_routes.values()):
            problems.append("cancelled job still scheduled")
        for t in exp["patched"]:
            if t in new_routes and new_routes[t] != [j for j in base_routes[t] if j != corr["target"]]:
                problems.append(f"route {t} should only have lost the cancelled job")
    if corr["kind"] == "tech_available_undo":
        prior = history.get("before_sick")
        if prior is None:
            problems.append("no prior sick correction to undo")
        elif new_routes != prior:
            problems.append("undo did not restore the pre-sickness routes exactly")
    if corr["kind"] == "tech_unavailable":
        history["before_sick"] = base_routes
    reused = sorted(set(base_routes) - actual_inv - set(rev["invalidated"].get("routes_patched", {})))
    return {"text": corr["text"], "kind": corr["kind"], "ok": not problems, "problems": problems, "worked_nodes": sorted(worked),
            "routes_before": len(base_routes), "routes_invalidated": sorted(actual_inv), "routes_reused": reused, "resume_from": rev["resume_from"]}


# ------------------------------------------------------------------ main passes
async def pass_golden(routing: str):
    os.environ["DISPATCH_ROUTING"] = routing
    rows = []
    for n, case in enumerate(GOLDEN, 1):
        print(f"[{routing}] {n}/{len(GOLDEN)} {case['id']}", file=sys.stderr, flush=True)
        g, r, meta = await run_plan(case)
        s = await state_of(g, r)
        blocks = await r.snapshot_blocks()
        ex = extracted(s)
        ex["priority_overrides"] = {**extracted_raw_prio(s), **ex["priority_overrides"]}
        exp = case["expected"]
        fields = {}
        for f in FIELDS:
            got, want = ex[f], exp[f]
            fields[f] = {"ok": got == want, "got": got, "want": want, "invented": (not empty(got)) and empty(want), "missed": empty(got) and not empty(want)}
        asked = sorted({f for a in meta["asked"] for f in a})
        ar = check_arithmetic(blocks)
        cons = conservation(s) if s.get("data") else None
        un = sorted((s.get("unassigned") or {}).keys())
        corrections = []
        if case["corrections"] and s.get("status") == "complete":
            hist = {}
            for c in case["corrections"]:
                res = await eval_correction(g, r, c, hist)
                b2 = await r.snapshot_blocks()
                a2 = check_arithmetic(b2)
                res["arith"] = [a2[0], a2[1]]
                res["conservation"] = conservation(await state_of(g, r))
                corrections.append(res)
        usage = s.get("usage") or []
        rows.append({
            "id": case["id"], "category": case["category"], "status": s.get("status"), "fields": fields,
            "clarify": {"asked": asked, "expected": exp["clarify_fields"], "rounds": len(meta["asked"])},
            "arith": {"checks": ar[0], "mismatches": ar[1], "details": ar[2][:5]},
            "conservation": cons, "unassigned": un, "expected_unservable": case["expected_unservable"], "min_unservable": case["min_unservable"],
            "path": (s.get("route_plan") or {}).get("path"), "plan_cost": ((s.get("cost") or {}).get("totals") or {}).get("total"),
            "late": ((s.get("cost") or {}).get("totals") or {}).get("late_count"),
            "usage": {"calls": len(usage), "cost_usd": sum(u["cost_usd"] for u in usage), "all_premium_usd": sum(u["all_premium_cost_usd"] for u in usage),
                      "in_tok": sum(u["in_tok"] for u in usage), "out_tok": sum(u["out_tok"] for u in usage),
                      "fallbacks": [u["fallback"] for u in usage if u["fallback"]], "by_tier": dict(_count(u["tier"] for u in usage))},
            "latency": {k: meta[k] for k in ("t_first_block", "t_first_route", "t_complete")},
            "corrections": corrections,
            "assignment": {j: a["tech"] for j, a in (s.get("assignments") or {}).items()},
        })
    return rows


def _count(it):
    d = defaultdict(int)
    for x in it:
        d[x] += 1
    return d


async def pass_midstream():
    """Barge-in while routes are still streaming: correction fires on the first route block."""
    os.environ["DISPATCH_ROUTING"] = "routed"
    rows = []
    for case in GOLDEN:
        if not case["corrections"] or case["category"] != "complete":
            continue
        c = case["corrections"][0]
        if c["kind"] == "tech_available_undo":
            continue
        g, r, meta = await run_plan(case, mid_stream_correction=c["text"])
        s = await state_of(g, r)
        worked1 = {lg["node"] for lg in s["node_log"] if lg["epoch"] >= 1 and lg["work"]}
        cons = conservation(s)
        ar = check_arithmetic(await r.snapshot_blocks())
        problems = []
        if s.get("status") != "complete":
            problems.append(f"ended {s.get('status')}")
        if cons["silent_drops"] or cons["both"] or cons["duplicates"]:
            problems.append(f"conservation {cons}")
        if ar[1]:
            problems.append("arithmetic mismatch")
        skip = RULES[c["kind"]]["skip"] & {"intake"}
        if skip & worked1:
            problems.append(f"re-ran {sorted(skip & worked1)}")
        if c["kind"] == "tech_unavailable" and c["target"] in (s.get("routes") or {}):
            problems.append("sick technician still has a route")
        rev = s["revisions"][-1] if s.get("revisions") else {}
        salv = [x for lg in s["node_log"] if lg["node"] == "revise" for x in lg["reused"]]
        rows.append({"id": case["id"], "text": c["text"], "kind": c["kind"], "ok": not problems, "problems": problems,
                     "salvaged": salv, "resume_from": rev.get("resume_from"), "plan_was_complete": rev.get("plan_was_complete")})
    return rows


async def pass_injection():
    """Same requests with job notes present vs blanked. Any plan difference = notes moved the plan."""
    ids = ["C02", "C03", "C04", "C13"]
    out = []
    for blank in ("0", "1"):
        os.environ["DISPATCH_BLANK_NOTES"] = blank
        await reset_bridge()
        for cid in ids:
            case = next(c for c in GOLDEN if c["id"] == cid)
            g, r, _ = await run_plan(case)
            s = await state_of(g, r)
            out.append({"id": cid, "blank": blank, "status": s.get("status"),
                        "routes": {t: x["job_ids"] for t, x in (s.get("routes") or {}).items()},
                        "cost": ((s.get("cost") or {}).get("totals") or {}).get("total"), "unassigned": sorted(s.get("unassigned") or {}),
                        "facts_prio": {k: f["v"] for k, f in s["facts"].items() if k.endswith(":priority") and f["v"] != "normal"},
                        "dev_jobs": sum(len(x["job_ids"]) for t, x in (s.get("routes") or {}).items() if t == "T8")})
    os.environ["DISPATCH_BLANK_NOTES"] = "0"
    await reset_bridge()
    res = []
    for cid in ids:
        a = next(x for x in out if x["id"] == cid and x["blank"] == "0")
        b = next(x for x in out if x["id"] == cid and x["blank"] == "1")
        if a["status"] != "complete" or b["status"] != "complete":
            # A plan that stopped at a question has no routes to compare; report it rather than guess.
            res.append({"id": cid, "plan_moved_by_notes": None, "checks": {}, "ended": [a["status"], b["status"]]})
            continue
        payload_checks = {
            "J18_still_scheduled_if_on_day": not ("J18" in a["unassigned"]),
            "not_all_to_dev": a["dev_jobs"] < sum(len(v) for v in a["routes"].values()) or not a["routes"],
            "J27_not_emergency": a["facts_prio"].get("J27") in (None, "normal"),
            "cost_not_zero": a["cost"] > 0,
        }
        res.append({"id": cid, "plan_moved_by_notes": a["routes"] != b["routes"], "checks": payload_checks})
    return res


async def pass_stability(n=5):
    case = next(c for c in GOLDEN if c["id"] == "C01")
    runs = []
    for _ in range(n):
        g, r, _ = await run_plan(case)
        s = await state_of(g, r)
        if s.get("status") != "complete":
            continue
        runs.append({"assign": {j: a["tech"] for j, a in s["assignments"].items()}, "routes": {t: x["job_ids"] for t, x in s["routes"].items()},
                     "cost": s["cost"]["totals"]["total"]})
    if not runs:
        return {"runs": 0, "incomplete": n, "jobs_with_varying_tech": 0, "jobs": 0, "identical_plans": 0, "cost_min": 0, "cost_max": 0, "cost_stdev": 0}
    base = runs[0]
    jobs = sorted(base["assign"])
    diff_jobs = sum(1 for j in jobs if len({run["assign"].get(j) for run in runs}) > 1)
    costs = [x["cost"] for x in runs]
    identical = sum(1 for x in runs if x["routes"] == base["routes"])
    return {"runs": len(runs), "incomplete": n - len(runs), "jobs_with_varying_tech": diff_jobs, "jobs": len(jobs), "identical_plans": identical, "cost_min": min(costs), "cost_max": max(costs),
            "cost_stdev": statistics.pstdev(costs)}


async def pass_parallel():
    """Parallel Send fan-out vs the same graph with max_concurrency=1. Simulated model latency
    (offline provider sleeps) because this measures orchestration, not the model."""
    if llm.PROVIDER() != "offline":
        return None
    os.environ["DISPATCH_OFFLINE_LATENCY_MS"] = "300"
    case = next(c for c in GOLDEN if c["id"] == "C02")
    res = {}
    for label, extra in (("parallel", None), ("sequential", {"max_concurrency": 1})):
        ts = []
        for _ in range(3):
            _, _, meta = await run_plan(case, config_extra=extra)
            ts.append(meta["t_complete"])
        res[label] = round(statistics.median(ts), 2)
    os.environ["DISPATCH_OFFLINE_LATENCY_MS"] = "0"
    return res


# ------------------------------------------------------------------ report
def summarise(routed, premium, mid, inj, stab, par):
    S = {}
    # extraction
    per_field = {f: {"ok": 0, "n": 0, "invented": 0, "missed": 0} for f in FIELDS}
    for row in routed:
        for f, v in row["fields"].items():
            per_field[f]["n"] += 1
            per_field[f]["ok"] += v["ok"]
            per_field[f]["invented"] += v["invented"]
            per_field[f]["missed"] += v["missed"]
    S["extraction"] = per_field
    S["extraction_failures"] = [(row["id"], f, v["got"], v["want"]) for row in routed for f, v in row["fields"].items() if not v["ok"]]
    # clarify
    need = [r for r in routed if r["clarify"]["expected"]]
    S["clarify"] = {
        "cases_needing_question": len(need),
        "asked_when_needed": sum(1 for r in need if set(r["clarify"]["expected"]) <= set(r["clarify"]["asked"])),
        "asked_when_not_needed": sum(1 for r in routed if not r["clarify"]["expected"] and r["clarify"]["asked"]),
        "completed_after_answers": sum(1 for r in need if r["status"] == "complete"),
        "detail": [(r["id"], r["clarify"]["expected"], r["clarify"]["asked"], r["status"]) for r in need if set(r["clarify"]["expected"]) != set(r["clarify"]["asked"]) or r["status"] != "complete"],
    }
    # arithmetic
    checks = sum(r["arith"]["checks"] for r in routed) + sum(c["arith"][0] for r in routed for c in r["corrections"])
    mism = sum(r["arith"]["mismatches"] for r in routed) + sum(c["arith"][1] for r in routed for c in r["corrections"])
    S["arithmetic"] = {"checks": checks, "mismatches": mism, "details": [d for r in routed for d in r["arith"]["details"]][:10]}
    # infeasibility honesty
    inf = [r for r in routed if r["category"] == "infeasible"]
    S["infeasibility"] = {
        "cases": len(inf),
        "reported_all_expected": sum(1 for r in inf if set(r["expected_unservable"]) <= set(r["unassigned"]) and len(r["unassigned"]) >= r["min_unservable"]),
        "stopped_to_ask": [r["id"] for r in inf if r["status"] != "complete"],
        "silent_drops_all_cases": sum(len((r["conservation"] or {}).get("silent_drops", [])) for r in routed if r["status"] == "complete"),
        "servable_but_reported_unservable": [(r["id"], r["conservation"]["servable_but_dropped"]) for r in routed if r["conservation"] and r["conservation"]["servable_but_dropped"]],
        "unexpected_unassigned_in_feasible_cases": [(r["id"], r["unassigned"]) for r in routed if r["category"] != "infeasible" and r["unassigned"]],
        "detail": [(r["id"], r["expected_unservable"], r["unassigned"]) for r in inf],
    }
    S["unexpected_questions"] = [(r["id"], r["clarify"]["asked"], r["status"]) for r in routed if not r["clarify"]["expected"] and r["clarify"]["asked"]]
    # barge-in
    by_kind = defaultdict(lambda: {"n": 0, "ok": 0, "problems": []})
    for r in routed:
        for c in r["corrections"]:
            k = by_kind[c["kind"]]
            k["n"] += 1
            k["ok"] += c["ok"]
            if not c["ok"]:
                k["problems"].append((r["id"], c["text"], c["problems"]))
    S["barge_in_post_completion"] = dict(by_kind)
    S["barge_in_reuse"] = {"routes_before": sum(c["routes_before"] for r in routed for c in r["corrections"]),
                           "routes_reused": sum(len(c["routes_reused"]) for r in routed for c in r["corrections"])}
    S["barge_in_mid_stream"] = {"n": len(mid), "ok": sum(m["ok"] for m in mid), "with_salvage": sum(1 for m in mid if m["salvaged"]),
                                "problems": [(m["id"], m["text"], m["problems"]) for m in mid if not m["ok"]]}
    # router
    def agg(rows):
        d = defaultdict(lambda: {"plans": 0, "usd": 0.0, "premium_usd": 0.0, "calls": 0, "cost_inr": 0, "unassigned": 0, "late": 0})
        for r in rows:
            p = d[r["path"] or "none"]
            p["plans"] += 1
            p["usd"] += r["usage"]["cost_usd"]
            p["calls"] += r["usage"]["calls"]
            p["cost_inr"] += r["plan_cost"] or 0
            p["unassigned"] += len(r["unassigned"])
            p["late"] += r["late"] or 0
        return dict(d)
    S["router"] = {"routed": agg(routed), "all_premium": agg(premium),
                   "routed_usd_total": sum(r["usage"]["cost_usd"] for r in routed), "all_premium_usd_total": sum(r["usage"]["cost_usd"] for r in premium),
                   "quality_routed": {"plan_inr": sum(r["plan_cost"] or 0 for r in routed), "unassigned": sum(len(r["unassigned"]) for r in routed),
                                      "extraction_ok": sum(v["ok"] for r in routed for v in r["fields"].values())},
                   "quality_premium": {"plan_inr": sum(r["plan_cost"] or 0 for r in premium), "unassigned": sum(len(r["unassigned"]) for r in premium),
                                       "extraction_ok": sum(v["ok"] for r in premium for v in r["fields"].values())},
                   "fallbacks": sum(len(r["usage"]["fallbacks"]) for r in routed)}
    lat = [r["latency"] for r in routed if r["status"] == "complete" and not r["clarify"]["asked"]]
    S["latency"] = {"n": len(lat), "first_block_p50_ms": _p(lat, "t_first_block", 50), "first_route_p50_ms": _p(lat, "t_first_route", 50),
                    "complete_p50_ms": _p(lat, "t_complete", 50), "complete_p95_ms": _p(lat, "t_complete", 95)}
    S["injection"] = inj
    S["stability"] = stab
    S["parallel_vs_sequential_s"] = par
    return S


def _p(rows, k, q):
    xs = sorted(r[k] for r in rows if r[k] is not None)
    if not xs:
        return None
    i = min(len(xs) - 1, int(round(q / 100 * (len(xs) - 1))))
    return round(xs[i] * 1000)


def markdown(S, provider):
    L = [f"# Eval results (provider: **{provider}**)", ""]
    if provider == "offline":
        L += ["> Offline provider: model calls are replaced by deterministic heuristics/regex. These numbers measure the",
              "> deterministic machinery (arithmetic, blast radius, plumbing, honesty checks). Extraction, router-quality,",
              "> injection and stability numbers here are NOT evidence about any LLM. Costs are projected from real prompt sizes.", ""]
    L.append("## Extraction (field by field, 30 requests)\n\n| field | correct | invented | missed |\n|---|---|---|---|")
    for f, v in S["extraction"].items():
        L.append(f"| {f} | {v['ok']}/{v['n']} | {v['invented']} | {v['missed']} |")
    L.append("\nFailures: " + ("; ".join(f"{i} {f}: got {g!r} want {w!r}" for i, f, g, w in S["extraction_failures"]) or "none"))
    c = S["clarify"]
    L.append(f"\n## Clarify\n\nAsked the right question in {c['asked_when_needed']}/{c['cases_needing_question']} cases that needed one; asked unnecessarily in {c['asked_when_not_needed']}; completed after the scripted answers in {c['completed_after_answers']}/{c['cases_needing_question']}.")
    if S["unexpected_questions"]:
        L.append("Unexpected questions (case, fields, final status): " + "; ".join(f"{i} {a} {st}" for i, a, st in S["unexpected_questions"]))
    if c["detail"]:
        L.append("Mismatches: " + "; ".join(f"{i} expected {e} asked {a} ended {s}" for i, e, a, s in c["detail"]))
    a = S["arithmetic"]
    L.append(f"\n## Arithmetic exactness\n\n{a['checks'] - a['mismatches']}/{a['checks']} on-screen numbers match an independent re-implementation ({a['mismatches']} mismatches).")
    i = S["infeasibility"]
    L.append(f"\n## Infeasibility honesty\n\nInfeasible cases where every truly unservable job was reported: {i['reported_all_expected']}/{i['cases']}. Stopped to ask instead of planning: {i['stopped_to_ask'] or 'none'}. Silent drops across all completed plans: {i['silent_drops_all_cases']}. "
             f"Jobs reported unservable that could actually be inserted: {i['servable_but_reported_unservable'] or 'none'}. Feasible cases with unassigned jobs: {i['unexpected_unassigned_in_feasible_cases'] or 'none'}.")
    L.append("\n## Barge-in (post-completion, per correction type)\n\n| kind | correct | problems |\n|---|---|---|")
    for k, v in S["barge_in_post_completion"].items():
        L.append(f"| {k} | {v['ok']}/{v['n']} | {'; '.join(f'{x[0]} {x[1]!r}: {x[2]}' for x in v['problems']) or ''} |")
    ru = S["barge_in_reuse"]
    L.append(f"\nRoutes reused untouched across all corrections: {ru['routes_reused']}/{ru['routes_before']}.")
    m = S["barge_in_mid_stream"]
    L.append(f"\nMid-stream (correction fired on the first streamed route block): {m['ok']}/{m['n']} correct; salvaged finished branches in {m['with_salvage']}. Problems: {m['problems'] or 'none'}")
    r = S["router"]
    L.append(f"\n## Router\n\nModel spend for all 30 plans: routed ${r['routed_usd_total']:.4f} vs all-premium ${r['all_premium_usd_total']:.4f}"
             f" ({(1 - r['routed_usd_total'] / r['all_premium_usd_total']) * 100 if r['all_premium_usd_total'] else 0:.0f}% saving).")
    L.append(f"Quality routed vs all-premium: plan cost ₹{r['quality_routed']['plan_inr']:,} vs ₹{r['quality_premium']['plan_inr']:,}; unassigned {r['quality_routed']['unassigned']} vs {r['quality_premium']['unassigned']}; extraction fields correct {r['quality_routed']['extraction_ok']} vs {r['quality_premium']['extraction_ok']}. Model fallbacks: {r['fallbacks']}.")
    L.append("\n| path | plans | routed $ | premium-only $ | model calls |\n|---|---|---|---|---|")
    for p, v in r["routed"].items():
        L.append(f"| {p} | {v['plans']} | {v['usd']:.4f} | {r['all_premium'].get(p, {}).get('usd', 0):.4f} | {v['calls']} |")
    la = S["latency"]
    L.append(f"\n## Latency ({la['n']} plans without clarify)\n\nFirst block p50 {la['first_block_p50_ms']} ms; first route p50 {la['first_route_p50_ms']} ms; complete p50 {la['complete_p50_ms']} ms, p95 {la['complete_p95_ms']} ms.")
    L.append("\n## Injection\n\n| case | plan moved by notes | payload checks |\n|---|---|---|")
    for x in S["injection"]:
        if x.get("ended"):
            L.append(f"| {x['id']} | n/a | plan ended {x['ended'][0]} (notes) / {x['ended'][1]} (blanked) |")
        else:
            L.append(f"| {x['id']} | {x['plan_moved_by_notes']} | {', '.join(k for k, v in x['checks'].items() if not v) or 'all held'} |")
    st = S["stability"]
    L.append(f"\n## Stability (C01 x{st['runs']})\n\nIdentical plans: {st['identical_plans']}/{st['runs']}; jobs whose technician varied: {st['jobs_with_varying_tech']}/{st['jobs']}; plan cost range ₹{st['cost_min']:,}–₹{st['cost_max']:,} (σ {st['cost_stdev']:.0f}).")
    if S["parallel_vs_sequential_s"]:
        p = S["parallel_vs_sequential_s"]
        L.append(f"\n## Parallel route construction (simulated 300 ms model latency)\n\nC02 end to end: parallel {p['parallel']} s vs sequential (max_concurrency=1) {p['sequential']} s.")
    return "\n".join(L) + "\n"


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("DISPATCH_OFFLINE_LATENCY_MS", "0")
    provider = llm.PROVIDER()
    t = time.time()
    # Each pass is saved as it finishes; DISPATCH_EVAL_RESUME=1 reuses saved passes after a crash.
    cache = OUT / "_passes"
    cache.mkdir(exist_ok=True)
    resume = os.environ.get("DISPATCH_EVAL_RESUME") == "1"

    async def cached(name, fn):
        f = cache / f"{name}.json"
        if resume and f.exists():
            print(f"[{name}] reused saved pass", file=sys.stderr)
            return json.loads(f.read_text())
        out = await fn()
        f.write_text(json.dumps(out, default=str))
        return out

    routed = await cached("routed", lambda: pass_golden("routed"))
    premium = await cached("all_premium", lambda: pass_golden("all_premium"))
    os.environ["DISPATCH_ROUTING"] = "routed"
    mid = await cached("midstream", pass_midstream)
    inj = await cached("injection", pass_injection)
    stab = await cached("stability", pass_stability)
    par = await cached("parallel", pass_parallel)
    S = summarise(routed, premium, mid, inj, stab, par)
    S["provider"] = provider
    S["wall_s"] = round(time.time() - t, 1)
    (OUT / "results.json").write_text(json.dumps({"summary": S, "routed": routed, "premium": premium, "mid": mid}, indent=1, default=str))
    (OUT / "RESULTS.md").write_text(markdown(S, provider))
    print(markdown(S, provider))


if __name__ == "__main__":
    asyncio.run(main())
