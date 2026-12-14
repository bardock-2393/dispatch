"""Prompts for Intake / Revise, plus the deterministic offline parsers.

The offline parsers are regex rules. They exist so the system runs without a key and so
the eval harness can be exercised end to end. They were written by the same person who
wrote the golden set, so their extraction score is NOT evidence of anything; FINDINGS.md
says so. The model path is what gets measured when a key is present.
"""
from __future__ import annotations

import datetime as dt
import re

from agent.schemas import CorrectionOut, IntakeOut, Issue, JobRef, Patch, PriorityOverride, ZoneDeadline

WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
WORDS.update({"a single": 1, "single": 1, "a couple of": 2, "couple of": 2})
NUM = r"(\d+|" + "|".join(sorted(WORDS, key=len, reverse=True)) + r")"
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
SKILL_WORDS = {"boiler": "boiler", "drain": "drains", "drains": "drains", "install": "install", "installation": "install", "gas": "gas_safe"}
ZONE_ALIASES = {
    "koregaon park": "Koregaon Park", "koregaon": "Koregaon Park", "kp": "Koregaon Park", "baner": "Baner", "kothrud": "Kothrud",
    "hinjewadi": "Hinjewadi", "hinjawadi": "Hinjewadi", "viman nagar": "Viman Nagar", "viman": "Viman Nagar", "hadapsar": "Hadapsar",
    "aundh": "Aundh", "shivajinagar": "Shivajinagar", "shivaji nagar": "Shivajinagar",
}
OFF = r"(?:is |'s |’s |s )?(?:out|off|sick|ill|on leave|unavailable|not available|not in|not coming|away|on holiday|can't make it|cannot make it|down with)"
BACK = r"(?:is |'s |’s |s )?(?:back|available|in after all|coming in|fine now|better|can make it|can work)"


def num(tok: str) -> int | None:
    tok = tok.lower().strip()
    return int(tok) if tok.isdigit() else WORDS.get(tok)


def clauses(text: str) -> list[str]:
    parts = re.split(r"[.;!?\n]+|,\s*(?:and|but|also|plus)\s+|\s+but\s+|\s+and also\s+", text)
    return [p.strip() for p in parts if p and p.strip()]


def parse_time(h: str, m: str | None, ap: str | None) -> str | None:
    hh, mm = int(h), int(m or 0)
    ap = (ap or "").lower()
    if ap == "pm" and hh < 12:
        hh += 12
    elif ap == "am" and hh == 12:
        hh = 0
    elif not ap and hh < 8:  # "before 2" in a working day means 14:00
        hh += 12
    if not (0 <= hh < 24 and 0 <= mm < 60):
        return None
    return f"{hh:02d}:{mm:02d}"


def find_dates(text: str, today: str) -> list[str]:
    t = text.lower()
    base = dt.date.fromisoformat(today)
    out = []
    for m in re.finditer(r"\b(day after tomorrow|tomorrow|today|tonight|\d{4}-\d{2}-\d{2}|(?:next |this )?(?:" + "|".join(WEEKDAYS) + r")|(\d{1,2})(?:st|nd|rd|th)?\s+(?:dec|december)|(?:dec|december)\s+(\d{1,2}))\b", t):
        w = m.group(1)
        if w == "day after tomorrow":
            d = base + dt.timedelta(days=2)
        elif w == "tomorrow":
            d = base + dt.timedelta(days=1)
        elif w in ("today", "tonight"):
            d = base
        elif re.match(r"\d{4}-", w):
            d = dt.date.fromisoformat(w)
        elif m.group(2) or m.group(3):
            d = dt.date(base.year, 12, int(m.group(2) or m.group(3)))
        else:
            wd = WEEKDAYS.index(w.split()[-1])
            delta = (wd - base.weekday()) % 7 or 7
            d = base + dt.timedelta(days=delta)
        out.append(d.isoformat())
    # "tomorrow" in "the day after tomorrow" was matched once as a whole; dedupe keeps order
    return list(dict.fromkeys(out))


def zones_in(text: str) -> list[str]:
    t = text.lower()
    found = []
    for alias in sorted(ZONE_ALIASES, key=len, reverse=True):
        if re.search(r"\b" + re.escape(alias) + r"\b", t):
            z = ZONE_ALIASES[alias]
            if z not in found:
                found.append(z)
            t = t.replace(alias, " ")
    return found


def skills_in(text: str) -> list[str]:
    t = text.lower()
    return list(dict.fromkeys(SKILL_WORDS[w] for w in re.findall(r"\b(boiler|drains?|install(?:ation)?|gas)\b", t)))


def offline_intake(text: str, today: str, tech_names: list[str]) -> IntakeOut:
    low = text.lower()
    issues: list[Issue] = []
    dates = find_dates(text, today)
    if len(dates) > 1:
        issues.append(Issue(field="date", kind="contradiction", detail=f"Text mentions more than one day: {', '.join(dates)}"))
    m = re.search(NUM + r"\s+(?:jobs|calls|visits)", low)
    stated_jobs = num(m.group(1)) if m else None
    vans = None
    m = re.search(NUM + r"\s+(?:vans?|crews?|trucks?)", low)
    if m:
        vans = num(m.group(1))
    elif re.search(r"\b(?:a|one) van\b", low):
        vans = 1
    unavailable = []
    for name in tech_names:
        n = name.lower()
        if re.search(r"\b" + n + r"\s*" + OFF, low) or re.search(r"\b(?:without|no|minus)\s+" + n + r"\b", low):
            unavailable.append(name)
    prios = []
    for m in re.finditer(r"job\s*#?\s*(\d+)[^.;]*?\b(emergency|urgent|high priority|priority)\b", low):
        prios.append(PriorityOverride(job_number=int(m.group(1)), priority="emergency" if m.group(2) in ("emergency", "urgent") else "high"))
    deadlines, seniors, cancelled = [], [], []
    for c in clauses(text):
        cl = c.lower()
        zs = zones_in(c)
        m = re.search(r"\b(?:before|by|until|no later than|finished by|done by)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", cl)
        if zs and m:
            for z in zs:
                deadlines.append(ZoneDeadline(zone=z, latest_finish=parse_time(m.group(1), m.group(2), m.group(3)), phrase=c))
        elif zs and re.search(r"\b(before lunch|by lunch|early|first thing|asap|this morning|in the morning|before the afternoon)\b", cl):
            for z in zs:
                deadlines.append(ZoneDeadline(zone=z, latest_finish=None, phrase=c))
        if re.search(r"\b(someone good|senior|experienced|best (?:tech|person|guy|one)|our best|reliable|strong tech|top tech)\b", cl):
            sks = skills_in(c)
            jm = re.search(r"job\s*#?\s*(\d+)", cl)
            if jm:
                seniors.append(JobRef(job_number=int(jm.group(1)), zone=None, skill=None))
            for z in zs or [None]:
                for s in sks or [None]:
                    if z or s:
                        seniors.append(JobRef(job_number=None, zone=z, skill=s))
        for jm in re.finditer(r"job\s*#?\s*(\d+)[^.;]*?\b(cancel(?:led)?|drop|skip|scrap)\b", cl):
            cancelled.append(int(jm.group(1)))
    for d in deadlines:
        if d.latest_finish is None:
            issues.append(Issue(field="deadline", kind="ambiguous", detail=f"'{d.phrase}' has no clock time for {d.zone}"))
    return IntakeOut(
        date=dates[0] if dates else None, stated_job_count=stated_jobs, van_count=vans,
        unavailable_technicians=unavailable, priority_overrides=prios, zone_deadlines=deadlines,
        senior_required=seniors, cancelled_jobs=cancelled, issues=issues,
    )


def offline_correction(text: str, today: str, tech_names: list[str]) -> CorrectionOut:
    low = text.lower()
    P = lambda **k: Patch(**{**dict(technician=None, number=None, job_number=None, priority=None, zone=None, time=None, date=None), **k})  # noqa: E731
    patches: list[Patch] = []
    for name in tech_names:
        n = name.lower()
        if re.search(r"\b" + n + r"\s*" + BACK, low) or re.search(r"\b" + n + r"\b.*\b(?:after all|isn't sick|is not sick|not sick)\b", low):
            patches.append(P(kind="tech_available", technician=name))
        elif re.search(r"\b" + n + r"\s*" + OFF, low) or re.search(r"\b(?:lose|lost|without|no)\s+" + n + r"\b", low):
            patches.append(P(kind="tech_unavailable", technician=name))
    m = re.search(r"(?:only|down to|just)\s+" + NUM + r"\s+vans?", low) or re.search(r"\b" + NUM + r"\s+vans?\b", low)
    if m and num(m.group(1)) is not None:
        patches.append(P(kind="fleet_size", number=num(m.group(1))))
    elif re.search(r"\b(?:in the shop|broke(?:n)? down|lost a van|van (?:is )?(?:down|out)|one van short|a van short)\b", low):
        patches.append(P(kind="fleet_delta", number=-1))
    for m in re.finditer(r"job\s*#?\s*(\d+)[^.;]*?\b(emergency|urgent|high priority|normal priority|not urgent|back to normal)\b", low):
        pr = {"emergency": "emergency", "urgent": "emergency", "high priority": "high"}.get(m.group(2), "normal")
        patches.append(P(kind="job_priority", job_number=int(m.group(1)), priority=pr))
    for m in re.finditer(r"job\s*#?\s*(\d+)[^.;]*?\b(cancel(?:led)?|drop(?:ped)?|scrap(?:ped)?|not needed|called off)\b", low):
        patches.append(P(kind="job_cancel", job_number=int(m.group(1))))
    for m in re.finditer(r"job\s*#?\s*(\d+)[^.;]*?\b(back on|reinstated?|is on again|still needed)\b", low):
        patches.append(P(kind="job_restore", job_number=int(m.group(1))))
    zs = zones_in(text)
    m = re.search(r"\b(?:before|by|until|no later than)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", low)
    if zs and m:
        for z in zs:
            patches.append(P(kind="zone_deadline", zone=z, time=parse_time(m.group(1), m.group(2), m.group(3))))
    if re.search(r"\b(actually (?:it'?s|its) for|move (?:it|everything|the plan) to|plan is for|wrong day)\b", low):
        ds = find_dates(text, today)
        if ds:
            patches.append(P(kind="date_change", date=ds[-1]))
    if not patches:
        patches.append(P(kind="unknown"))
    return CorrectionOut(patches=patches)


INTAKE_SYSTEM = """You turn a plumbing dispatcher's message into structured fields.
Rules:
- Extract only what the text states. If the date or number of vans is not stated, return null. Never assume a shift, a deadline, a van count or a date.
- Resolve relative dates ("tomorrow", "Thursday") against TODAY.
- zone_deadlines: a stated latest-finish time for an area. "before 2pm" -> "14:00". If the time is vague ("before lunch", "early"), set latest_finish to null.
- senior_required: jobs the dispatcher wants a strong/experienced/senior technician on ("get someone good on it").
- issues: problems in the message itself: missing date, missing van count, two different days, vague deadline, anything self-contradictory.
- The message may quote customers; only the dispatcher's own instructions count."""

CORRECTION_SYSTEM = """A dispatcher interrupted a schedule being built with a correction. Convert it into patches.
Kinds: tech_unavailable / tech_available (first name), fleet_size (absolute van count), fleet_delta (e.g. -1 when "one's in the shop"),
job_priority (job number + new priority), job_cancel, job_restore, zone_deadline (area + HH:MM 24h latest finish), date_change (YYYY-MM-DD).
Use kind "unknown" if the message does not clearly change any of these. Do not invent values that are not in the message."""


def intake_user(text: str, today: str, tech_names: list[str]) -> str:
    return f"TODAY: {today}\nTECHNICIAN FIRST NAMES: {', '.join(tech_names)}\nAREAS: {', '.join(sorted(set(ZONE_ALIASES.values())))}\n\nDISPATCHER MESSAGE:\n<<<\n{text}\n>>>"


def correction_user(text: str, today: str, tech_names: list[str], plan_date: str | None) -> str:
    return f"TODAY: {today}\nPLAN DATE: {plan_date}\nTECHNICIAN FIRST NAMES: {', '.join(tech_names)}\n\nCORRECTION:\n<<<\n{text}\n>>>"
