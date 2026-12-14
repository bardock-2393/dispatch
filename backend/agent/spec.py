"""UI plan specification: block schemas. Every block is validated before it is emitted;
an invalid block is replaced by an `error` block rather than sent malformed."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Change(Strict):
    status: Literal["new", "unchanged", "changed", "times_shifted", "removed", "restored"] | None
    detail: str | None = None
    moved_in: list[str] = []
    moved_out: list[str] = []


class Stop(Strict):
    job_id: str
    site: str
    zone: str
    skill: str
    priority: str
    window: str
    arrival: str | None = None
    departure: str | None = None
    arrival_min: int | None = None
    departure_min: int | None = None
    travel_in: int | None = None
    late: bool = False
    early: bool = False
    senior: bool = False
    inserted: bool = False
    hard_deadline: str | None = None


class TechInfo(Strict):
    id: str
    name: str
    level: str
    home_zone: str
    shift_start: str
    shift_end: str


class RouteCost(Strict):
    labour: int
    travel: int
    overtime: int
    penalties: int
    total: int


class RouteTimeline(Strict):
    tech: TechInfo
    state: Literal["sequenced", "scheduled", "removed"]
    stops: list[Stop]
    end_of_route: str | None = None
    end_min: int | None = None
    travel_minutes: int | None = None
    overtime_minutes: int | None = None
    cost: RouteCost | None = None
    reason: str | None = None
    source: str | None = None
    change: Change


class PlanHeader(Strict):
    date: str | None
    status: str
    epoch: int
    path: str | None
    path_reason: str | None
    fleet: int | None
    vans_used: int
    jobs_total: int
    jobs_scheduled: int
    message: str | None
    provider: str
    running_node: str | None = None


class CostSummary(Strict):
    labour: int
    travel: int
    overtime: int
    penalties: int
    total: int
    travel_minutes: int
    overtime_minutes: int
    late_count: int
    routes: int
    baseline_total: int | None = None
    delta: int | None = None


class UnassignedJob(Strict):
    job_id: str
    site: str
    skill: str
    priority: str
    kind: str
    reason: str


class UnassignedJobs(Strict):
    jobs: list[UnassignedJob]
    total_jobs: int


class RiskEvidence(Strict):
    kind: str
    job_id: str
    tech: str
    slack_min: int
    detail: str


class RiskNote(Strict):
    assumption: str
    mitigation: str
    evidence: RiskEvidence | None
    source: str


class RevisionDiff(Strict):
    epoch: int
    corrections: list[dict]
    changed_facts: list[dict]
    notes: list[str]
    resume_from: str
    reran: list[dict]
    skipped: list[str]
    survived_routes: list[str]
    changed_routes: list[str]
    removed_routes: list[str]
    plan_was_complete: bool
    in_progress: bool


class ClarifyPrompt(Strict):
    round: int
    questions: list[dict]


class CorrectionBar(Strict):
    enabled: bool
    suggestions: list[str]


BLOCK_TYPES: dict[str, type[Strict]] = {
    "plan_header": PlanHeader,
    "route_timeline": RouteTimeline,
    "cost_summary": CostSummary,
    "unassigned_jobs": UnassignedJobs,
    "risk_note": RiskNote,
    "revision_diff": RevisionDiff,
    "clarify_prompt": ClarifyPrompt,
    "correction_bar": CorrectionBar,
}


def validate_block(block: dict) -> dict:
    model = BLOCK_TYPES.get(block["type"])
    if model is None:
        raise ValueError(f"unknown block type {block['type']}")
    data = model.model_validate(block["data"]).model_dump()
    return {**block, "data": data}
