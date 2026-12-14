"""Fixture loading. The single source of truth for base data.

Only the MCP server (mcp_server/server.py) and tests import this directly.
The graph reaches data exclusively through MCP tools.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


@lru_cache(maxsize=None)
def _load(name: str):
    return json.loads((FIXTURES / name).read_text())


def technicians() -> list[dict]:
    return _load("technicians.json")


def jobs() -> list[dict]:
    return _load("jobs.json")


def zones() -> dict:
    return _load("zones.json")


def rates() -> dict:
    return _load("rates.json")


def travel_matrix() -> dict[str, dict[str, int]]:
    return zones()["travel_minutes"]


def jobs_for_date(date: str) -> list[dict]:
    return [j for j in jobs() if j["date"] == date]


def technicians_for_date(date: str) -> list[dict]:
    """All technicians, each annotated with whether the roster has them on that date."""
    out = []
    for t in technicians():
        out.append({**t, "rostered": date not in t["days_off"]})
    return out
