"""Deterministic pieces: arithmetic, reducers, invalidation rules."""
from core import arithmetic, data
from agent.invalidation import compute_invalidation, resume_point
from agent.state import merge_dict

T = {t["id"]: t for t in data.technicians()}
J = {j["id"]: j for j in data.jobs()}
M, R = data.travel_matrix(), data.rates()


def test_route_hand_computed():
    # Ravi (KP, 09:00-18:00): J01 (KP, 90) then J11 (KP, 45), intra-zone hops of 5 min.
    r = arithmetic.compute_route(T["T1"], [J["J01"], J["J11"]], M, R)
    assert [s["arrival"] for s in r["stops"]] == [545, 640]       # 09:05, 10:40
    assert r["end_of_route"] == 690 and r["travel_minutes"] == 15
    assert r["stops"][1]["early"] and not r["stops"][1]["late"]   # window opens 14:00, no waiting
    assert r["cost"] == {"labour": 1500, "travel": 120, "overtime": 0, "penalties": 0, "total": 1620}


def test_overtime_and_penalty():
    # Sanjay (HAD) does J05 (KOT, 120, window to 16:00) after a long day built from big jobs.
    jobs = [J["J05"], J["J09"], J["J20"], J["J13"], J["J15"]]
    r = arithmetic.compute_route(T["T5"], jobs, M, R)
    assert r["overtime_minutes"] == r["end_of_route"] - 1080 > 0
    assert r["cost"]["overtime"] == round(r["overtime_minutes"] * 10 * 1.5)
    assert r["cost"]["labour"] == 540 * 10                        # on-clock capped at shift end: overtime billed once
    assert r["cost"]["penalties"] == 1500 * r["late_count"]


def test_empty_route_costs_nothing():
    r = arithmetic.compute_route(T["T1"], [], M, R)
    assert r["cost"]["total"] == 0 and r["end_of_route"] == 540


def test_hard_deadline_flag():
    r = arithmetic.compute_route(T["T7"], [J["J06"]], M, R, {"HIN": "09:30"})
    assert arithmetic.hard_violations(r)[0]["kind"] == "hard_deadline"


def test_merge_dict_tombstones():
    assert merge_dict({"a": 1, "b": 2}, {"a": None, "c": 3}) == {"b": 2, "c": 3}
    assert merge_dict({"a": 1}, {"__reset__": True, "z": 9}) == {"z": 9}
    assert merge_dict(None, None) == {}


def _state():
    return {
        "eligibility": {"J01": {"deps": ["job:J01:included", "tech:T1:available", "tech:T4:available"]},
                        "J02": {"deps": ["job:J02:included", "tech:T2:available"]}},
        "assignments": {"J01": {"tech": "T1", "deps": ["job:J01:included", "tech:T1:available", "fleet:size"]},
                        "J07": {"tech": "T1", "deps": ["job:J07:included", "tech:T1:available", "fleet:size"]},
                        "J02": {"tech": "T2", "deps": ["job:J02:included", "tech:T2:available", "fleet:size"]}},
        "routes": {"T1": {"job_ids": ["J01", "J07"], "deps": ["tech:T1:available", "job:J01:priority", "job:J07:priority", "zone:KP:deadline"]},
                   "T2": {"job_ids": ["J02"], "deps": ["tech:T2:available", "job:J02:priority", "zone:BAN:deadline"]}},
        "unassigned": {}, "route_plan": {"deps": ["fleet:size"]},
    }


def test_sick_invalidates_only_that_route():
    inv = compute_invalidation(_state(), {"tech:T1:available"})
    assert inv["routes_resequence"] == ["T1"] and inv["assignments"] == ["J01", "J07"]
    assert inv["eligibility"] == ["J01"] and not inv["route_plan"] and "T2" not in inv["routes_patched"]


def test_priority_invalidates_sequencing_not_eligibility_or_assignment():
    inv = compute_invalidation(_state(), {"job:J07:priority"})
    assert inv["routes_resequence"] == ["T1"] and inv["eligibility"] == [] and inv["assignments"] == []


def test_fleet_invalidates_assignment_and_downstream_not_eligibility():
    inv = compute_invalidation(_state(), {"fleet:size"})
    assert inv["assignments"] == ["J01", "J02", "J07"] and inv["eligibility"] == [] and inv["route_plan"]


def test_cancel_patches_route_keeps_order():
    inv = compute_invalidation(_state(), {"job:J01:included"})
    assert inv["routes_patched"] == {"T1": ["J01"]} and inv["routes_resequence"] == []


def test_deadline_hits_routes_in_zone():
    inv = compute_invalidation(_state(), {"zone:BAN:deadline"})
    assert inv["routes_resequence"] == ["T2"]


def test_resume_point_is_earliest_missing_work():
    assert resume_point({}) == "intake"
