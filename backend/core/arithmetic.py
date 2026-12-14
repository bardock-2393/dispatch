"""Deterministic schedule and cost arithmetic. No model output ever reaches a number.

Implements the brief's formulas literally:

  arrival(job_n)   = shift_start + sum(travel + duration for prior jobs) + travel_to(job_n)
  travel_time      = matrix[previous_zone][job_zone]   (home zone for the first job)
  end_of_route     = arrival(last) + duration(last) + travel home
  overtime_minutes = max(0, end_of_route - shift_end)
  route_cost       = labour_rate * on_clock_minutes
                   + travel_rate * travel_minutes
                   + labour_rate * overtime_multiplier * overtime_minutes
                   + penalty * count(arrival > window_end)

Interpretation decisions (each is a question we raised with VenXR, see DESIGN.md):
  * The brief's arrival formula sums only *prior* jobs; read literally the first job
    would be reached with zero travel, which contradicts "home zone for the first job".
    We add the travel leg into job_n itself.
  * No waiting: a technician who arrives before window_start starts immediately.
    The formula has no wait term. Early arrivals are flagged, never silently shifted.
  * on_clock_minutes = min(end_of_route, shift_end) - shift_start. Overtime minutes are
    billed only by the overtime term, never twice.
  * A technician with no jobs is not dispatched and costs 0.
  * Money: computed exactly with Fraction, each route's line items rounded half-up to
    the rupee, route total = sum of rounded line items, plan total = sum of route totals.
    So every displayed figure adds up exactly.
"""
from __future__ import annotations

from fractions import Fraction


def hm_to_min(hm: str) -> int:
    h, m = hm.split(":")
    return int(h) * 60 + int(m)


def min_to_hm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def round_rupee(x: Fraction) -> int:
    """Round half-up to the nearest rupee (all our amounts are non-negative)."""
    return int((x + Fraction(1, 2)) // 1)


def compute_route(
    tech: dict,
    ordered_jobs: list[dict],
    matrix: dict[str, dict[str, int]],
    rates: dict,
    zone_deadlines: dict[str, str] | None = None,
) -> dict:
    """Times, travel, overtime, cost and hard-constraint violations for one route."""
    zone_deadlines = zone_deadlines or {}
    shift_start = hm_to_min(tech["shift_start"])
    shift_end = hm_to_min(tech["shift_end"])
    t = shift_start
    prev = tech["home_zone"]
    travel_total = 0
    stops = []
    for job in ordered_jobs:
        leg = matrix[prev][job["zone"]]
        travel_total += leg
        t += leg
        arrival = t
        departure = arrival + job["duration"]
        w_start, w_end = hm_to_min(job["window_start"]), hm_to_min(job["window_end"])
        deadline = zone_deadlines.get(job["zone"])
        stops.append(
            {
                "job_id": job["id"],
                "zone": job["zone"],
                "travel_in": leg,
                "arrival": arrival,
                "departure": departure,
                "window_start": w_start,
                "window_end": w_end,
                "late": arrival > w_end,
                "early": arrival < w_start,
                "hard_deadline": hm_to_min(deadline) if deadline else None,
                "misses_hard_deadline": bool(deadline) and departure > hm_to_min(deadline),
            }
        )
        t = departure
        prev = job["zone"]

    if ordered_jobs:
        travel_home = matrix[prev][tech["home_zone"]]
        travel_total += travel_home
        end_of_route = t + travel_home
    else:
        travel_home = 0
        end_of_route = shift_start

    overtime = max(0, end_of_route - shift_end)
    on_clock = max(0, min(end_of_route, shift_end) - shift_start)
    late_count = sum(1 for s in stops if s["late"])

    per_min = Fraction(rates["labour_rate_per_hour"]) / 60
    mult = Fraction(str(rates["overtime_multiplier"]))
    labour = round_rupee(per_min * on_clock)
    travel_cost = round_rupee(Fraction(str(rates["travel_rate_per_minute"])) * travel_total)
    overtime_cost = round_rupee(per_min * mult * overtime)
    penalties = round_rupee(Fraction(rates["late_penalty"]) * late_count)

    over_cap = overtime > rates.get("max_overtime_minutes", 10**9)
    return {
        "tech_id": tech["id"],
        "job_ids": [j["id"] for j in ordered_jobs],
        "stops": stops,
        "shift_start": shift_start,
        "shift_end": shift_end,
        "travel_home": travel_home,
        "end_of_route": end_of_route,
        "travel_minutes": travel_total,
        "on_clock_minutes": on_clock,
        "overtime_minutes": overtime,
        "late_count": late_count,
        "exceeds_overtime_cap": over_cap,
        "cost": {
            "labour": labour,
            "travel": travel_cost,
            "overtime": overtime_cost,
            "penalties": penalties,
            "total": labour + travel_cost + overtime_cost + penalties,
        },
    }


def hard_violations(route: dict) -> list[dict]:
    """Hard (unservable) violations: missed stated deadlines and overtime beyond the cap.
    Window misses are *soft*: the brief prices them with a penalty."""
    out = []
    for s in route["stops"]:
        if s["misses_hard_deadline"]:
            out.append({"kind": "hard_deadline", "job_id": s["job_id"], "detail": f"finishes {min_to_hm(s['departure'])}, deadline {min_to_hm(s['hard_deadline'])}"})
    if route["exceeds_overtime_cap"]:
        out.append({"kind": "overtime_cap", "job_id": route["job_ids"][-1] if route["job_ids"] else None, "detail": f"{route['overtime_minutes']} min overtime"})
    return out


def plan_totals(routes: list[dict]) -> dict:
    keys = ["labour", "travel", "overtime", "penalties", "total"]
    totals = {k: sum(r["cost"][k] for r in routes) for k in keys}
    totals["travel_minutes"] = sum(r["travel_minutes"] for r in routes)
    totals["overtime_minutes"] = sum(r["overtime_minutes"] for r in routes)
    totals["late_count"] = sum(r["late_count"] for r in routes)
    totals["routes"] = len([r for r in routes if r["job_ids"]])
    return totals
