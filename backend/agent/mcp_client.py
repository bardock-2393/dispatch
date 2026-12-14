"""MCP client used by the graph. One long-lived stdio session per event loop.

Why a bridge task: an MCP `Client` is an async context manager bound to the task that
entered it (anyio cancel scopes). Graph nodes run in many different tasks, and may be
cancelled mid-call by a barge-in. So one owner task holds the session open and serves
requests from a queue; a cancelled caller just stops waiting for its future. Every tool is
read-only, so an abandoned call has no side effect to undo.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

SERVER = Path(__file__).resolve().parent.parent / "mcp_server" / "server.py"


class MCPError(RuntimeError):
    pass


class McpBridge:
    def __init__(self) -> None:
        self._queue: asyncio.Queue | None = None
        self._task: asyncio.Task | None = None
        self._ready: asyncio.Event | None = None
        self.calls: int = 0

    async def _serve(self) -> None:
        params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env={**os.environ})
        async with Client(params, read_timeout_seconds=30) as client:
            self._ready.set()
            while True:
                name, args, fut = await self._queue.get()
                try:
                    res = await client.call_tool(name, args)
                    if res.is_error:
                        raise MCPError(f"{name}: {res.content[0].text if res.content else 'error'}")
                    payload = json.loads(res.content[0].text) if res.content else None
                    if isinstance(res.structured_content, dict) and set(res.structured_content) == {"result"}:
                        payload = res.structured_content["result"]
                    if not fut.done():
                        fut.set_result(payload)
                except Exception as e:  # deliver the error to the caller, keep serving
                    if not fut.done():
                        fut.set_exception(e)

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._queue = asyncio.Queue()
        self._ready = asyncio.Event()
        self._task = asyncio.create_task(self._serve(), name="mcp-bridge")
        await asyncio.wait_for(self._ready.wait(), timeout=30)

    async def call(self, name: str, **args):
        await self.start()
        fut = asyncio.get_running_loop().create_future()
        self.calls += 1
        await self._queue.put((name, args, fut))
        return await fut

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except BaseException:
                pass
            self._task = None


_bridges: dict[int, McpBridge] = {}


def bridge() -> McpBridge:
    """One bridge per running event loop."""
    loop = asyncio.get_running_loop()
    b = _bridges.get(id(loop))
    if b is None:
        b = _bridges[id(loop)] = McpBridge()
    return b


async def call_tool(name: str, **args):
    return await bridge().call(name, **args)


async def reset_bridge() -> None:
    """Restart the MCP server subprocess (evals flip server env such as DISPATCH_BLANK_NOTES)."""
    loop = asyncio.get_running_loop()
    b = _bridges.pop(id(loop), None)
    if b:
        await b.close()
