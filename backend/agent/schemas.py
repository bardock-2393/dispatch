"""Structured outputs requested from the model (OpenAI structured outputs, strict).
All fields required-but-nullable: strict mode does not allow optional properties."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Priority = Literal["normal", "high", "emergency"]


class JobRef(BaseModel):
    job_number: int | None = Field(description="Job number if the text names one (job 7 -> 7)")
    zone: str | None = Field(description="Area name exactly as written, e.g. 'Koregaon Park'")
    skill: Literal["boiler", "drains", "install", "gas_safe"] | None


class PriorityOverride(BaseModel):
    job_number: int
    priority: Priority


class ZoneDeadline(BaseModel):
    zone: str = Field(description="Area name as written")
    latest_finish: str | None = Field(description="24h HH:MM by which work there must be FINISHED; null if the text is vague (e.g. 'before lunch')")
    phrase: str = Field(description="The words that stated it")


class Issue(BaseModel):
    field: Literal["date", "van_count", "job_count", "technicians", "deadline", "jobs", "other"]
    kind: Literal["missing", "contradiction", "ambiguous"]
    detail: str


class IntakeOut(BaseModel):
    date: str | None = Field(description="YYYY-MM-DD, resolved against today's date; null if not stated")
    stated_job_count: int | None
    van_count: int | None = Field(description="Number of vans/crews available; null if not stated. Never assume.")
    unavailable_technicians: list[str] = Field(description="First names stated as off/sick/unavailable")
    priority_overrides: list[PriorityOverride]
    zone_deadlines: list[ZoneDeadline]
    senior_required: list[JobRef] = Field(description="Jobs the dispatcher wants a strong/senior/experienced technician on")
    cancelled_jobs: list[int]
    issues: list[Issue] = Field(description="Only problems in the dispatcher's text itself: missing essentials, self-contradictions, vague constraints")


class Patch(BaseModel):
    kind: Literal[
        "tech_unavailable", "tech_available", "fleet_size", "fleet_delta", "job_priority",
        "job_cancel", "job_restore", "zone_deadline", "date_change", "unknown",
    ]
    technician: str | None
    number: int | None = Field(description="fleet_size: new van count; fleet_delta: change, e.g. -1")
    job_number: int | None
    priority: Priority | None
    zone: str | None
    time: str | None = Field(description="HH:MM 24h for zone_deadline")
    date: str | None = Field(description="YYYY-MM-DD for date_change")


class CorrectionOut(BaseModel):
    patches: list[Patch]


class AssignmentItem(BaseModel):
    job_id: str
    tech_id: str | None = Field(description="null to leave unassigned")
    reason: str = Field(description="Why this technician, in words. Do not quote times, minutes or money.")


class AssignmentOut(BaseModel):
    assignments: list[AssignmentItem]


class SequenceOut(BaseModel):
    order: list[str] = Field(description="Every job id of this route exactly once, in visiting order")
    reason: str = Field(description="Why this order, in words. Do not quote times, minutes or money.")


class RiskOut(BaseModel):
    row_index: int = Field(description="Index into the fragility table of the single most fragile assumption")
    assumption: str = Field(description="The assumption the plan silently depends on, in words, no numbers")
    mitigation: str = Field(description="One concrete dispatcher action, no numbers")
