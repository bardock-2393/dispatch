"""PlanRunner: owns one plan thread's live execution. Shared by Django views and the evals.

Barge-in protocol:
  1. A correction is recorded in `submitted` (in memory) the moment it arrives.
  2. The running graph task is cancelled. LangGraph commits state only at superstep
     boundaries, so the checkpoint is either before or after the interrupted superstep:
     never half of a node. Completed parallel branches of an interrupted superstep are not
     applied either (they were never committed as a superstep).
  3. Pending = submitted - state.applied_correction_ids (read back from the checkpoint).
     A correction whose Revise was cancelled before commit is simply still pending.
  4. A new run starts with {"pending_corrections": pending}; START routes it to Revise.
     Two corrections in quick succession therefore collapse into one Revise batch.
"""
from __future__ import annotations

import asyncio
import time
import uuid

from langgraph.types import Command

from agent.blocks import build_blocks


class PlanRunner:
    def __init__(self, graph, thread_id: str):
        self.graph = graph
        self.thread_id = thread_id
        self.cfg = {"configurable": {"thread_id": thread_id}}
        self.task: asyncio.Task | None = None
        self.lock = asyncio.Lock()
        self.subscribers: set[asyncio.Queue] = set()
        self.sent: dict[str, str] = {}      # block id -> json of last emitted version
        self.provisional: dict[str, list[str]] = {}
        self.running_node: str | None = None
        self.submitted: list[dict] = []
        self.salvage: list[dict] = []
        self.timeline: list[dict] = []      # (t, event) for latency metrics
        self.t0 = time.perf_counter()
        self.error: str | None = None

    # ------------------------------------------------------------------ public API
    async def start(self, request: str, today: str) -> None:
        async with self.lock:
            self.t0 = time.perf_counter()
            await self._launch({"request": request, "today": today, "epoch": 0, "status": "intake"})

    async def correct(self, text: str) -> dict:
        async with self.lock:
            c = {"id": uuid.uuid4().hex[:8], "text": text, "received_at": time.time()}
            self.submitted.append(c)
            await self._stop()
            snap = await self.graph.aget_state(self.cfg)
            applied = set((snap.values or {}).get("applied_correction_ids") or [])
            pending = [x for x in self.submitted if x["id"] not in applied]
            # Finished parallel branches of the cancelled superstep are kept as pending writes
            # in the checkpoint; hand them to Revise instead of throwing the work away.
            # Salvage must survive a second barge-in that lands before Revise committed the
            # first one (found in the UI test: the second correction dropped it).
            if not [x for x in pending if x["id"] != c["id"]]:
                self.salvage = []  # everything earlier was applied, so its salvage was consumed
            self.salvage += [tk.result for tk in snap.tasks or () if tk.name == "sequencing" and tk.result]
            self.provisional.clear()
            await self._launch({"pending_corrections": pending, "salvage": list(self.salvage)})
            return c

    async def answer(self, text: str) -> None:
        async with self.lock:
            await self._stop()
            await self._launch(Command(resume=text))

    async def resume_if_needed(self) -> None:
        """After a server restart: a thread whose checkpoint has pending nodes (and is not
        waiting on a clarify interrupt) is continued from where it stopped."""
        async with self.lock:
            if self.task and not self.task.done():
                return
            snap = await self.graph.aget_state(self.cfg)
            if snap.next and not _interrupt_of(snap):
                await self._launch(None)

    async def wait(self) -> None:
        while self.task and not self.task.done():
            await asyncio.wait({self.task})

    async def snapshot_blocks(self) -> list[dict]:
        snap = await self.graph.aget_state(self.cfg)
        return build_blocks(snap.values or {}, self.provisional, self.running_node, _interrupt_of(snap))

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q) -> None:
        self.subscribers.discard(q)

    # ------------------------------------------------------------------ internals
    async def _stop(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self._broadcast({"event": "stopped", "data": {"reason": "barge-in"}})
        self.running_node = None

    async def _launch(self, inp) -> None:
        self.task = asyncio.create_task(self._run(inp), name=f"plan-{self.thread_id}")
        await asyncio.sleep(0)

    async def _run(self, inp) -> None:
        self.error = None
        try:
            async for mode, chunk in self.graph.astream(inp, self.cfg, stream_mode=["values", "custom"]):
                if mode == "custom":
                    if chunk.get("type") == "node":
                        self.running_node = chunk["node"]
                        self._broadcast({"event": "node", "data": chunk})
                    elif chunk.get("type") == "route_sequenced":
                        self.provisional[chunk["tech"]] = chunk["job_ids"]
                        snap = await self.graph.aget_state(self.cfg)
                        self._emit_blocks(snap.values or {})
                else:
                    self._emit_blocks(chunk)
            snap = await self.graph.aget_state(self.cfg)
            self.running_node = None
            self.provisional.clear()
            self._emit_blocks(snap.values or {}, _interrupt_of(snap))
            self._broadcast({"event": "idle", "data": {"waiting_for": "clarify" if _interrupt_of(snap) else None}})
        except asyncio.CancelledError:
            raise
        except Exception as e:  # surface, don't die silently
            self.error = f"{type(e).__name__}: {e}"
            self._broadcast({"event": "error", "data": {"message": self.error}})
            raise

    def _emit_blocks(self, state: dict, interrupt: dict | None = None) -> None:
        import json

        blocks = build_blocks(state, self.provisional, self.running_node, interrupt)
        ids = set()
        for b in blocks:
            ids.add(b["id"])
            js = json.dumps(b, sort_keys=True)
            if self.sent.get(b["id"]) != js:
                self.sent[b["id"]] = js
                self._broadcast({"event": "block", "data": b})
        for gone in set(self.sent) - ids:
            del self.sent[gone]
            self._broadcast({"event": "remove", "data": {"id": gone}})
        self._broadcast({"event": "order", "data": {"ids": [b["id"] for b in blocks]}})

    def _broadcast(self, ev: dict) -> None:
        self.timeline.append({"t": time.perf_counter() - self.t0, "event": ev["event"], "id": ev["data"].get("id") if isinstance(ev["data"], dict) else None})
        for q in list(self.subscribers):
            q.put_nowait(ev)


def _interrupt_of(snap) -> dict | None:
    for t in snap.tasks or ():
        for it in getattr(t, "interrupts", ()) or ():
            return it.value
    return None
