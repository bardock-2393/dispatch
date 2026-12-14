"""Deterministic planning helpers.

Used for: (a) the offline provider's assignment/sequencing decisions, (b) validating and
repairing model output, (c) incremental re-homing of orphaned jobs after a barge-in.

Search scoring calls core.arithmetic in-process (thousands of evaluations; one MCP round trip
each would be absurd). The *authoritative* numbers shown to a user always come from the MCP
compute_schedule tool in the Schedule node. Same pure function, so they cannot disagree;
the arithmetic eval checks that they don't.
"""
from __future__ import annotations

from dataclasses import dataclass

from core import arithmetic
from core.arithmetic import hm_to_min, min_to_hm

PRIORITY_RANK = {"emergency": 0, "high": 1, "normal": 2}
BIG = 10**7


@dataclass
class Ctx:
    techs: dict
    jobs: dict           # job_id -> job (priority overridden by facts)
    matrix: dict
    rates: dict
    available: set       # tech ids available today
    fleet: int
    deadlines: dict      # zone -> "HH:MM" hard latest finish
    senior_jobs: set
    included: set        # job ids to plan

    @classmethod
    def from_state(cls, state: dict) -> "Ctx":
        facts = state.get("facts") or {}
        data = state["data"]
        jobs = {}
        for jid, j in data["jobs"].items():
            pr = facts.get(f"job:{jid}:priority", {}).get("v", j["priority"])
            jobs[jid] = {**j, "priority": pr}
        available = {t for t in data["techs"] if facts.get(f"tech:{t}:available", {}).get("v", data["techs"][t]["rostered"])}
        deadlines = {k.split(":")[1]: f["v"] for k, f in facts.items() if k.startswith("zone:") and k.endswith(":deadline") and f["v"]}
        senior = {k.split(":")[1] for k, f in facts.items() if k.startswith("job:") and k.endswith(":senior") and f["v"]}
        included = {jid for jid in jobs if facts.get(f"job:{jid}:included", {}).get("v", True)}
        fleet = facts.get("fleet:size", {}).get("v") or len(available)
        return cls(data["techs"], jobs, data["matrix"], data["rates"], available, int(fleet), deadlines, senior, included)

    # ---- eligibility
    def skilled(self, jid: str) -> list[str]:
        return sorted(t for t, tech in self.techs.items() if self.jobs[jid]["skill"] in tech["skills"])

    def eligible(self, jid: str) -> tuple[list[str], str | None]:
        """Available technicians with the skill (seniors only when the dispatcher asked).
        Returns (techs, note). Senior falls back to anyone skilled, with a note, rather
        than making a job unservable over a preference."""
        cands = [t for t in self.skilled(jid) if t in self.available]
        if jid in self.senior_jobs:
            seniors = [t for t in cands if self.techs[t]["level"] == "senior"]
            if seniors:
                return seniors, None
            return cands, "senior requested but none available; any skilled technician allowed"
        return cands, None

    # ---- scoring
    def route(self, tech_id: str, job_ids: list[str]) -> dict:
        return arithmetic.compute_route(self.techs[tech_id], [self.jobs[j] for j in job_ids], self.matrix, self.rates, self.deadlines)

    def objective(self, tech_id: str, job_ids: list[str]) -> int:
        r = self.route(tech_id, job_ids)
        score = r["cost"]["total"] + BIG * len(arithmetic.hard_violations(r))
        # emergencies must lead the route
        seen_non_emergency = False
        for j in job_ids:
            if self.jobs[j]["priority"] == "emergency":
                if seen_non_emergency:
                    score += BIG // 10
            else:
                seen_non_emergency = True
        return score

    def feasible(self, tech_id: str, job_ids: list[str]) -> bool:
        return not arithmetic.hard_violations(self.route(tech_id, job_ids))


def _sort_key(ctx: Ctx, jid: str):
    j = ctx.jobs[jid]
    dl = ctx.deadlines.get(j["zone"])
    return (PRIORITY_RANK[j["priority"]], hm_to_min(dl) if dl else 24 * 60, hm_to_min(j["window_end"]), jid)


def sequence(ctx: Ctx, tech_id: str, job_ids: list[str]) -> list[str]:
    """Order one route: urgency-first seed, then relocate/2-opt local search on true cost."""
    order = sorted(job_ids, key=lambda j: _sort_key(ctx, j))
    best = ctx.objective(tech_id, order)
    improved = True
    while improved:
        improved = False
        n = len(order)
        for i in range(n):  # relocate one job
            for k in range(n):
                if i == k:
                    continue
                cand = order[:i] + order[i + 1:]
                cand.insert(k, order[i])
                s = ctx.objective(tech_id, cand)
                if s < best:
                    order, best, improved = cand, s, True
                    break
            if improved:
                break
        if improved:
            continue
        for i in range(n - 1):  # 2-opt segment reversal
            for k in range(i + 2, n + 1):
                cand = order[:i] + order[i:k][::-1] + order[k:]
                s = ctx.objective(tech_id, cand)
                if s < best:
                    order, best, improved = cand, s, True
                    break
            if improved:
                break
    return order


def best_insertion(ctx: Ctx, jid: str, routes: dict[str, list[str]], allowed: list[str]):
    """Cheapest feasible insertion that keeps every existing route's order intact.
    Opens an idle technician's route only while vans remain. Returns (tech, pos, delta) or None."""
    active = [t for t, r in routes.items() if r]
    vans_left = ctx.fleet - len(active)
    best = None
    for t in allowed:
        cur = routes.get(t) or []
        if not cur and vans_left <= 0:
            continue
        base = ctx.objective(t, cur) if cur else 0
        for pos in range(len(cur) + 1):
            cand = cur[:pos] + [jid] + cur[pos:]
            if not ctx.feasible(t, cand):
                continue
            delta = ctx.objective(t, cand) - base
            if best is None or delta < best[2] or (delta == best[2] and t < best[0]):
                best = (t, pos, delta)
    return best


def diagnose_unservable(ctx: Ctx, jid: str, routes: dict[str, list[str]]) -> tuple[str, str]:
    """Why a job could not be placed. Returns (kind, human reason). Deterministic text."""
    j = ctx.jobs[jid]
    skilled = ctx.skilled(jid)
    names = lambda ts: ", ".join(ctx.techs[t]["name"] for t in ts)  # noqa: E731
    if not skilled:
        return "no_skill", f"No technician has the '{j['skill']}' skill."
    avail = [t for t in skilled if t in ctx.available]
    if not avail:
        return "no_available_tech", f"Every technician with '{j['skill']}' ({names(skilled)}) is unavailable."
    dl = ctx.deadlines.get(j["zone"])
    if dl and all(not ctx.feasible(t, [jid]) for t in avail):
        return "deadline_unreachable", f"Cannot finish before the {dl} deadline even as anyone's first job."
    active = [t for t, r in routes.items() if r]
    if len(active) >= ctx.fleet and not any(t in active for t in avail):
        vans = "the only van is" if ctx.fleet == 1 else f"all {ctx.fleet} vans are"
        return "no_van", f"No van left: {vans} committed to technicians without '{j['skill']}'."
    return "no_capacity", "No route has room for it without breaking a hard deadline or the overtime cap."


def greedy_plan(ctx: Ctx, job_ids: list[str], eligible: dict[str, list[str]], seed: dict[str, list[str]] | None = None):
    """From scratch (no seed): pick which technicians get the vans, then insert.
    With a seed (incremental mode): insert into the existing routes, keeping their order."""
    if seed is None:
        return _plan_with_van_choice(ctx, job_ids, eligible)
    return _insert_all(ctx, job_ids, eligible, seed)


def _plan_with_van_choice(ctx: Ctx, job_ids, eligible):
    """Greedy insertion alone is myopic about vans: it opens routes in urgency order and can
    spend the last van on someone who cannot do the remaining skill (found by the golden set:
    3 vans -> four install jobs falsely reported unservable). So: enumerate van sets, rank by
    how many jobs they can even cover, run insertion on the best few, keep the plan with the
    fewest unservable jobs, then lowest cost."""
    from itertools import combinations

    techs = sorted({t for j in job_ids for t in eligible.get(j, [])})
    k = min(ctx.fleet, len(techs))
    if k == 0:
        return _insert_all(ctx, job_ids, eligible, {})
    scored = []
    for combo in combinations(techs, k):
        cs = set(combo)
        covered = sum(1 for j in job_ids if cs & set(eligible.get(j, [])))
        urgent = sum(1 for j in job_ids if ctx.jobs[j]["priority"] != "normal" and cs & set(eligible.get(j, [])))
        scored.append((-covered, -urgent, combo))
    scored.sort()
    best = None
    for _, _, combo in scored[:12]:
        restricted = {j: [t for t in eligible.get(j, []) if t in combo] for j in job_ids}
        routes, assigned, failed = _insert_all(ctx, job_ids, restricted, {})
        for j in failed:  # diagnose against the full eligibility, not the restricted one
            kind, why = diagnose_unservable(ctx, j, routes)
            failed[j] = {"kind": kind, "reason": why}
        total = sum(ctx.objective(t, r) for t, r in routes.items() if r)
        key = (len(failed), total)
        if best is None or key < best[0]:
            best = (key, routes, assigned, failed)
    return best[1], best[2], best[3]


def _insert_all(ctx: Ctx, job_ids, eligible, seed):
    routes: dict[str, list[str]] = {t: list(r) for t, r in (seed or {}).items()}
    assignments, unassigned = {}, {}
    for jid in sorted(job_ids, key=lambda j: _sort_key(ctx, j)):
        hit = best_insertion(ctx, jid, routes, eligible.get(jid, []))
        if hit is None:
            kind, why = diagnose_unservable(ctx, jid, routes)
            unassigned[jid] = {"kind": kind, "reason": why}
            continue
        t, pos, delta = hit
        routes.setdefault(t, []).insert(pos, jid)
        assignments[jid] = {"tech": t, "pos": pos, "delta": delta}
    return routes, assignments, unassigned


def slack_table(ctx: Ctx, schedules: dict) -> list[dict]:
    """Deterministic fragility measures, smallest slack first. Feeds the Risk node."""
    rows = []
    for t, s in schedules.items():
        for st in s["stops"]:
            rows.append({"kind": "window", "tech_id": t, "job_id": st["job_id"], "slack": st["window_end"] - st["arrival"],
                         "detail": f"arrives {min_to_hm(st['arrival'])}, window closes {min_to_hm(st['window_end'])}"})
            if st["hard_deadline"] is not None:
                rows.append({"kind": "hard_deadline", "tech_id": t, "job_id": st["job_id"], "slack": st["hard_deadline"] - st["departure"],
                             "detail": f"finishes {min_to_hm(st['departure'])}, hard deadline {min_to_hm(st['hard_deadline'])}"})
        if s["job_ids"]:
            rows.append({"kind": "shift_end", "tech_id": t, "job_id": s["job_ids"][-1], "slack": s["shift_end"] - s["end_of_route"],
                         "detail": f"back home {min_to_hm(s['end_of_route'])}, shift ends {min_to_hm(s['shift_end'])}"})
    rows.sort(key=lambda r: (r["slack"], r["kind"] != "hard_deadline", r["tech_id"], r["job_id"]))
    return rows
