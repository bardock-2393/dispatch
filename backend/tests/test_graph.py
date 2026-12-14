"""Graph-level behaviour: barge-in at random moments, checkpoint resumption, MCP parity."""
import asyncio
import os
import random

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent import planning
from agent.graph import build
from agent.runner import PlanRunner, _interrupt_of

REQ = ("Got 14 jobs for tomorrow, four vans. The Koregaon Park boiler is a repeat complaint so get someone good on it, "
       "and the Baner lot all needs doing before 2pm because the building shuts.")


def invariants(s):
    """No orphaned or half-applied state."""
    ctx = planning.Ctx.from_state(s)
    routes, assigns, un = s.get("routes") or {}, s.get("assignments") or {}, s.get("unassigned") or {}
    on_routes = [j for r in routes.values() for j in r["job_ids"]]
    assert len(on_routes) == len(set(on_routes)), "job on two routes"
    for t, r in routes.items():
        for j in r["job_ids"]:
            assert assigns[j]["tech"] == t, f"{j} on {t}'s route but assigned to {assigns[j]['tech']}"
        assert t in ctx.available, f"route for unavailable {t}"
        assert s["schedules"][t]["job_ids"] == r["job_ids"], "stale schedule"
    assert set(assigns) == set(on_routes), "assignment without route position"
    assert not (set(on_routes) & set(un))
    assert ctx.included == set(on_routes) | set(un), "job silently dropped"
    assert len([r for r in routes.values() if r["job_ids"]]) <= ctx.fleet


@pytest.mark.parametrize("seed", range(12))
async def test_barge_in_at_random_moment_leaves_consistent_state(seed, monkeypatch):
    monkeypatch.setenv("DISPATCH_OFFLINE_LATENCY_MS", "40")
    rnd = random.Random(seed)
    g = build(InMemorySaver())
    r = PlanRunner(g, f"rand{seed}")
    await r.start(REQ, "2026-12-14")
    await asyncio.sleep(rnd.uniform(0.0, 0.35))
    await r.correct(rnd.choice(["Ravi's out sick", "Job 7 just became an emergency", "Only three vans, one's in the shop"]))
    if rnd.random() < 0.5:  # sometimes a second correction right behind it
        await asyncio.sleep(rnd.uniform(0.0, 0.05))
        await r.correct(rnd.choice(["Meena's off", "Job 12 is cancelled"]))
    await r.wait()
    s = (await g.aget_state(r.cfg)).values
    assert s["status"] == "complete"
    assert len(s["applied_correction_ids"]) == len(r.submitted)
    invariants(s)


async def test_refresh_and_restart_resume_from_sqlite_checkpoint(tmp_path, monkeypatch):
    """Kill the 'server' mid-plan; a new process (new graph, new runner) resumes from SQLite."""
    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    monkeypatch.setenv("DISPATCH_OFFLINE_LATENCY_MS", "60")
    db = tmp_path / "ck.sqlite3"
    conn = await aiosqlite.connect(db)
    g1 = build(AsyncSqliteSaver(conn))
    r1 = PlanRunner(g1, "same-thread")
    await r1.start(REQ, "2026-12-14")
    await asyncio.sleep(0.15)
    r1.task.cancel()  # process dies
    with pytest.raises(asyncio.CancelledError):
        await r1.task
    mid = await g1.aget_state(r1.cfg)
    assert mid.next, "should have died mid-plan"
    await conn.close()

    conn2 = await aiosqlite.connect(db)
    g2 = build(AsyncSqliteSaver(conn2))
    r2 = PlanRunner(g2, "same-thread")
    blocks_before = await r2.snapshot_blocks()   # what a refreshed page shows immediately
    assert any(b["type"] == "plan_header" for b in blocks_before)
    await r2.resume_if_needed()
    await r2.wait()
    s = (await g2.aget_state(r2.cfg)).values
    assert s["status"] == "complete"
    invariants(s)
    await conn2.close()


async def test_clarify_interrupt_and_answer():
    g = build(InMemorySaver())
    r = PlanRunner(g, "clar")
    await r.start("Plan tomorrow's jobs please.", "2026-12-14")
    await r.wait()
    snap = await g.aget_state(r.cfg)
    q = _interrupt_of(snap)
    assert q and q["questions"][0]["field"] == "van_count"   # did not invent a fleet size
    await r.answer("four")
    await r.wait()
    s = (await g.aget_state(r.cfg)).values
    assert s["status"] == "complete" and s["facts"]["fleet:size"]["v"] == 4 and s["facts"]["fleet:size"]["src"] == "clarify:1"


async def test_correction_during_clarify_answers_the_question():
    g = build(InMemorySaver())
    r = PlanRunner(g, "clar2")
    await r.start("Plan tomorrow's jobs please.", "2026-12-14")
    await r.wait()
    await r.correct("Only three vans")
    await r.wait()
    s = (await g.aget_state(r.cfg)).values
    assert s["status"] == "complete" and s["facts"]["fleet:size"]["v"] == 3


async def test_mcp_schedule_matches_in_process_arithmetic():
    from agent.mcp_client import call_tool
    from core import arithmetic, data

    res = await call_tool("compute_schedule", routes=[{"tech_id": "T2", "job_ids": ["J02", "J03", "J04"]}], zone_deadlines={"BAN": "14:00"})
    T = {t["id"]: t for t in data.technicians()}
    J = {j["id"]: j for j in data.jobs()}
    local = arithmetic.compute_route(T["T2"], [J["J02"], J["J03"], J["J04"]], data.travel_matrix(), data.rates(), {"BAN": "14:00"})
    assert res["routes"][0] == local
