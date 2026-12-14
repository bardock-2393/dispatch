"""Process-wide graph + checkpointer + one PlanRunner per thread.

Single-process by design (one uvicorn worker): runners hold live asyncio tasks. Scaling out
would need the runner moved behind a queue (e.g. one worker owns a thread id) -- see DESIGN.md.
"""
from __future__ import annotations

import asyncio

import aiosqlite
from django.conf import settings
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from agent.graph import build
from agent.runner import PlanRunner

_graph = None
_lock: asyncio.Lock | None = None
_runners: dict[str, PlanRunner] = {}


async def get_graph():
    global _graph, _lock
    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        if _graph is None:
            conn = await aiosqlite.connect(settings.CHECKPOINT_DB)
            saver = AsyncSqliteSaver(conn)
            await saver.setup()
            _graph = build(saver)
    return _graph


async def get_runner(thread_id: str, resume: bool = True) -> PlanRunner:
    g = await get_graph()
    r = _runners.get(thread_id)
    if r is None:
        r = _runners[thread_id] = PlanRunner(g, thread_id)
        if resume:  # server restarted mid-plan: continue from the checkpoint
            await r.resume_if_needed()
    return r
