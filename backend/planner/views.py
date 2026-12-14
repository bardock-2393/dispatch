"""HTTP layer. Async views throughout: the SSE stream is a long-lived connection and must not
pin a worker thread, which is what a sync StreamingHttpResponse would do under WSGI.
Run under ASGI (uvicorn); `runserver` (WSGI) would buffer/serialize the stream.

Endpoints:
  POST /api/plans                      {request, today?} -> {thread_id}
  GET  /api/plans/<id>/stream          text/event-stream: snapshot first, then live events
  POST /api/plans/<id>/corrections     {text}  barge-in
  POST /api/plans/<id>/clarify         {text}  answer a clarify interrupt
  GET  /api/plans/<id>                 current blocks as JSON (refresh / debugging)
"""
from __future__ import annotations

import asyncio
import json
import mimetypes
import uuid
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, HttpResponse, HttpResponseNotFound, JsonResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_exempt

from planner.registry import get_runner

KEEPALIVE_S = 15


def _body(request) -> dict:
    try:
        return json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return {}


@csrf_exempt
async def create_plan(request):
    if request.method != "POST":
        return HttpResponse(status=405)
    body = _body(request)
    text = (body.get("request") or "").strip()
    if not text:
        return JsonResponse({"error": "request text required"}, status=400)
    if len(text) > 4000:
        return JsonResponse({"error": "request too long"}, status=400)
    thread_id = uuid.uuid4().hex[:12]
    runner = await get_runner(thread_id, resume=False)
    await runner.start(text, body.get("today") or settings.DISPATCH_TODAY)
    return JsonResponse({"thread_id": thread_id})


@csrf_exempt
async def correct(request, thread_id):
    if request.method != "POST":
        return HttpResponse(status=405)
    text = (_body(request).get("text") or "").strip()
    if not text:
        return JsonResponse({"error": "text required"}, status=400)
    runner = await get_runner(thread_id)
    c = await runner.correct(text[:1000])
    return JsonResponse({"correction": c})


@csrf_exempt
async def clarify(request, thread_id):
    if request.method != "POST":
        return HttpResponse(status=405)
    text = (_body(request).get("text") or "").strip()
    runner = await get_runner(thread_id)
    await runner.answer(text[:1000])
    return JsonResponse({"ok": True})


async def plan_snapshot(request, thread_id):
    runner = await get_runner(thread_id)
    return JsonResponse({"blocks": await runner.snapshot_blocks(), "running": bool(runner.task and not runner.task.done()), "error": runner.error})


async def debug_state(request, thread_id):
    runner = await get_runner(thread_id)
    snap = await runner.graph.aget_state(runner.cfg)
    v = dict(snap.values or {})
    v.pop("data", None)
    return JsonResponse({"next": list(snap.next), "values": v}, json_dumps_params={"default": str, "indent": 1})


def _sse(event: str, data) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


async def stream(request, thread_id):
    runner = await get_runner(thread_id)

    async def gen():
        q = runner.subscribe()
        try:
            # 1. full snapshot from the checkpoint: this is what makes refresh work
            blocks = await runner.snapshot_blocks()
            yield _sse("snapshot", {"blocks": blocks, "running": bool(runner.task and not runner.task.done())})
            # 2. live deltas
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=KEEPALIVE_S)
                except asyncio.TimeoutError:
                    yield b": keepalive\n\n"
                    continue
                yield _sse(ev["event"], ev["data"])
        finally:  # client went away (Django cancels the generator)
            runner.unsubscribe(q)

    resp = StreamingHttpResponse(gen(), content_type="text/event-stream")
    resp["Cache-Control"] = "no-cache"
    resp["X-Accel-Buffering"] = "no"
    return resp


def index(request):
    p = Path(settings.FRONTEND_INDEX)
    if not p.exists():
        return HttpResponse("Frontend not built. Run `npm run build` in frontend/, or use the Vite dev server on :5173.", content_type="text/plain")
    return HttpResponse(p.read_text(), content_type="text/html")


def asset(request, path):
    root = Path(settings.FRONTEND_INDEX).parent / "assets"
    f = (root / path).resolve()
    if not str(f).startswith(str(root.resolve())) or not f.exists():
        return HttpResponseNotFound()
    return FileResponse(open(f, "rb"), content_type=mimetypes.guess_type(str(f))[0])
