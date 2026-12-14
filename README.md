# Dispatch: a scheduler you can interrupt mid-thought

A LangGraph planner for a small plumbing fleet. It streams a schedule into a React UI and absorbs a correction
mid-stream ("Ravi's out sick") by re-running only what that correction invalidates. Every number on screen
comes from deterministic code behind an MCP server. Models only choose who does what, in what order, and why.

- **FINDINGS.md**: the numbers, what they do and don't prove, the three worst failures.
- **DESIGN.md**: graph, state, how a correction's blast radius is computed, routing, tools, forks, what was cut.
- **QUESTIONS.md**: contradictions and ambiguities in the brief, and the answer assumed for each.
- `evals/results/<provider>/RESULTS.md`: generated eval report.

## Layout

```
backend/
  fixtures/        8 zones, 8 technicians, 30 jobs over 3 days, rates
  core/            arithmetic.py: the brief's formulas (deterministic)
  mcp_server/      MCP stdio server: get_technicians, get_jobs, travel_time, get_travel_matrix,
                   get_rates, compute_schedule, check_feasibility
  agent/           state.py (schema + reducers), graph.py, nodes.py, invalidation.py (blast radius),
                   planning.py (heuristics/validation), llm.py (tiers, offline provider, redaction),
                   runner.py (streaming, cancellation, salvage, resume), blocks.py + spec.py (UI spec)
  planner/         Django async views (SSE) + runner registry
  tests/           pytest: arithmetic, invalidation, random-moment barge-in, restart/resume, model path
frontend/          React (Vite): block renderer with client-side schema validation
evals/             golden.json (30 requests, 21 corrections), run_eval.py, reference.py (independent arithmetic)
```

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
cd frontend && npm install && npm run build && cd ..
```

Offline (no key; deterministic stand-in for the model, with simulated latency so the stream is visible):

```bash
cd backend && DISPATCH_OFFLINE_LATENCY_MS=900 ../.venv/bin/uvicorn dispatch_site.asgi:application --port 8000
```

With OpenAI (set the model strings once VenXR confirms the premium one):

```bash
cd backend && DISPATCH_LLM_PROVIDER=openai OPENAI_API_KEY=sk-... DISPATCH_PREMIUM_MODEL=... DISPATCH_CHEAP_MODEL=... ../.venv/bin/uvicorn dispatch_site.asgi:application --port 8000
```

With Gemini (native `google-genai` SDK, JSON-schema structured output; defaults gemini-3.8-flash / gemini-3.5-flash-lite, the models the API recommends to new keys; gemini-2.5-* returns 404 for new users):

```bash
cd backend && DISPATCH_LLM_PROVIDER=gemini GEMINI_API_KEY=... ../.venv/bin/uvicorn dispatch_site.asgi:application --port 8000
```

Override models with `DISPATCH_GEMINI_PREMIUM_MODEL` / `DISPATCH_GEMINI_CHEAP_MODEL`. Both providers go through the same
validation, repair, quality floor and number redaction (`agent/llm.py`); the header shows which one is live.

Open http://127.0.0.1:8000, press **Plan it**, then click a correction chip while routes are still appearing.
The URL carries the plan id (`#/plan/<id>`), so a refresh, or a server restart, rebuilds the plan from the SQLite checkpoint.

Must run under ASGI (uvicorn). `manage.py runserver` is WSGI and would buffer the stream.

## Tests and evals

```bash
cd backend && ../.venv/bin/python -m pytest -q
```

```bash
.venv/bin/python evals/run_eval.py
```

```bash
DISPATCH_LLM_PROVIDER=openai OPENAI_API_KEY=sk-... .venv/bin/python evals/run_eval.py
```

```bash
DISPATCH_LLM_PROVIDER=gemini GEMINI_API_KEY=... .venv/bin/python evals/run_eval.py
```

```bash
cd frontend && npm test
```

Each provider writes its own report to `evals/results/<provider>/`, so OpenAI and Gemini can be compared side by side.

Environment knobs: `DISPATCH_ROUTING=all_premium` (routing baseline), `DISPATCH_QUALITY_FLOOR` (default 0.15),
`DISPATCH_OFFLINE_LATENCY_MS`, `DISPATCH_TODAY` (default 2026-12-14; fixtures are 15–17 Dec).
