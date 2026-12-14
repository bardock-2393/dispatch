# DESIGN

## 1. Graph shape

```
START ─entry─┬─> intake ─┬─> clarify ⟲ (interrupt; answer → intake)
             │           └─> router → eligibility → assignment ─Send×N─> sequencing ─┐
             │                                            └─(none dirty)─────────────┴─> schedule → costing → risk → compose → END
             └─> revise ──Command(goto = earliest node with missing work | Send×N to sequencing)
```

| Node | Model? | What it does |
|---|---|---|
| intake | cheap | text → structured fields; loads the day via MCP; writes **facts** |
| clarify | cheap (answer parsing) | `interrupt()` when an essential is missing or contradictory; answers become facts with `src=clarify:n` |
| router | no | complexity → path (`single`/`standard`/`complex`) and a model tier per node |
| eligibility | no | skill, gas licence, availability, senior requests, per job |
| assignment | per path | who does each job, with reasons; validated, repaired, quality-floored |
| sequencing | per path, **one task per route, in parallel** | order within a route |
| schedule | no | `compute_schedule` + `check_feasibility` via MCP; repairs hard violations (move the job, or report it unservable) |
| costing | no | totals |
| risk | per path | picks the most fragile row of a deterministic slack table, states the assumption; it can't write numbers |
| revise | cheap (parsing) | correction → fact patches → blast radius → tombstones → resume |
| compose | no | marks the plan complete; snapshots routes for undo checks |

The UI spec is **not** emitted by a node. `blocks.build_blocks(state)` is a pure function of checkpointed state,
recomputed after every superstep. The runner sends only blocks whose content changed. Compose just stamps "complete".
That makes refresh trivial: same checkpoint, same blocks.

**Rejected:**
- A single "planner" LLM call that emits the whole schedule. It's turn-based by construction, and you can't re-run part of one call.
- Schedule/cost as LLM tools that the model calls. Numbers would pass through tokens.
- A supervisor/multi-agent layout. Nothing here needs agents negotiating; it's a dependency DAG with one judgement node per stage.
- Revise as a set of conditional edges from every node. The resume point is data-dependent, so `Command(goto=…)` is the honest shape.

**Divergence by path is real.** `single` (1 van or ≤3 jobs) makes one model call (intake). `standard` makes about 4. `complex` makes 5–8,
with premium on assignment and risk. See the router table in FINDINGS.

## 2. State schema and reducers (`agent/state.py`)

- **facts** `merge_dict`: `key → {v, src}`. Keys look like `tech:T1:available`, `fleet:size`, `job:J07:priority`,
  `job:J05:included`, `job:J01:senior`, `zone:BAN:deadline`, `plan:date`. `src` is `roster|data|intake|clarify:n|correction:<id>`.
  *Every* node reads facts, never the raw extraction. That's why a clarify answer and a barge-in correction go through the same path.
- **eligibility / assignments / routes / schedules / unassigned** `merge_dict` with tombstones (`None` deletes the key,
  `{"__reset__": True}` clears). Two reasons: (1) parallel `sequencing` branches write different keys of `routes` in one
  superstep; a replace reducer would raise or keep one. (2) Revise invalidates by writing tombstones in the *same* superstep
  as its other updates, so invalidation is atomic.
- **node_log, usage, revisions, corrections, applied_correction_ids, clarifications** `operator.add`: append-only history.
  The barge-in eval reads `node_log` (which node did work in which epoch, on which entities).
- Replace (no reducer): `intake`, `data`, `route_plan`, `cost`, `risk`, `epoch`, `status`. Each has one writer, never in a parallel branch.
- Inputs: `pending_corrections`, `salvage`.

Checkpointer: `AsyncSqliteSaver` (Django), `InMemorySaver` (tests/evals). A test kills a run mid-plan, opens the DB in a fresh graph,
and resumes it to completion (`tests/test_graph.py::test_refresh_and_restart…`).

## 3. How a correction's blast radius is decided (the centre)

### Mechanism: per-artifact read sets over facts. Not a correction-type lookup table.

1. **Parse** the correction into fact patches (`nodes._patch_to_facts`). This is the only place that knows correction types.
2. **Each artifact records the facts it depends on when it is created** (`deps`):

| artifact | deps (fact keys) | artifact deps |
|---|---|---|
| `eligibility[J]` | `job:J:included`, `job:J:senior`, `tech:T:available` for every T with J's skill | – |
| `assignment[J]` | `job:J:included`, `job:J:senior`, `tech:<assignee>:available`, `fleet:size` | – |
| `route[T]` (order) | `tech:T:available`, `job:j:priority` ∀j on route, `zone:z:deadline` ∀ zones on route | membership ← `assignment[j]` |
| `unassigned[J]` | `job:J:*`, `tech:T:available` for skilled T, `fleet:size`, zone deadline, `job:*:included` | – |
| `route_plan` | `fleet:size`, `job:*:included` | – |
| `schedule[T]`, `cost`, `risk` | derived; keyed by a signature of their inputs, recomputed when it no longer matches | |

   Everything implicitly depends on `plan:date`.
3. **Invalidate** (`invalidation.compute_invalidation`): an artifact is dirty if its deps intersect the changed keys.
   Routes have two strengths:
   - an **order** dep changed → drop and re-sequence;
   - only **membership** changed (one of its jobs lost its assignment) → **patch**: remove that job, keep the rest of the order.
4. **Tombstone** the dirty artifacts in one state update. **Resume** at the earliest node in topological order with missing work.
   **Every node is incremental**: it computes only what's missing and logs `recomputed` vs `reused`.

What that yields, checked by tests and the golden set:

| correction | changed fact | invalidated | re-runs | untouched |
|---|---|---|---|---|
| Ravi sick | `tech:T1:available` | eligibility of jobs Ravi could do (cheap, deterministic); Ravi's assignments; Ravi's route | eligibility, assignment (**only the orphans**, by cheapest insertion that keeps every existing route's order), sequencing only if a new van opens, schedule for receiving routes | every other route; receivers keep their own jobs in their original order |
| Job 7 emergency | `job:J07:priority` | the one route containing J07 | sequencing (1 route), schedule | eligibility, assignment, every other route (identical times) |
| 3 vans | `fleet:size` | every assignment → every route; router | router, assignment (full), sequencing (all) | eligibility |
| Job 5 cancelled | `job:J05:included` | J05's eligibility/assignment; its route **patched** | schedule (1 route) | assignment, sequencing, other routes |
| Baner by 3pm | `zone:BAN:deadline` | routes visiting Baner | sequencing for those | everything else |

The brief's three rules fall out of the dependency table. I didn't write them as rules.

**Honest limit:** the deps are *hand-declared* per artifact type (about 10 lines in `nodes.py`: `_assign_deps`, `_route_deps`, …).
If I add a fact that a node reads but forget to declare it, invalidation silently under-reaches. The general solution is to
**record reads automatically**: wrap the fact store so every `fact()` call made while computing an artifact is captured as its
read set (Salsa/Adapton-style incremental computation), with early cutoff when a recomputed artifact is unchanged.
I didn't do that because the model's reads can't be traced that way: a prompt that includes "all jobs" reads everything.
So model-produced artifacts would always need declared deps anyway.

**Why the assignment doesn't depend on eligibility.** If `assignment[J]` depended on `eligibility[J]`, Ravi going sick would dirty
every job Ravi *could* have done, and Meena's route would be rebuilt. The assignment really depends on "my assignee is still available",
which is `tech:<assignee>:available`. Getting this edge right is the difference between "Meena's route survives" and "silent rebuild".

### Stopping cleanly
- The runner `cancel()`s the asyncio task. LangGraph commits state per **superstep**, so the checkpoint is before or after the
  interrupted step, never half a node. MCP tools are read-only, so an abandoned call has nothing to undo. Revise's own writes are one update.
- **Salvage:** parallel `sequencing` branches that *finished* inside the cancelled superstep sit in the checkpoint as pending writes.
  The runner passes them to Revise, which adopts them *before* computing invalidation, so the same rule decides whether they survive.
  Mid-stream eval: salvage used in 13/14 runs.
- Tested at random cancellation moments (60 seeds locally, 12 in CI) against invariants: no job on two routes, assignment ⇔ route position,
  no stale schedule, no route for an unavailable tech, every job scheduled or reported, van cap respected.

### Edge cases (decided)
- **Two corrections in quick succession.** Corrections are recorded on arrival. Pending = submitted − `applied_correction_ids` (read from
  the checkpoint). If Revise for #1 hadn't committed, #1 and #2 become one batch, so one blast radius covers both. Salvage is kept across
  the second barge-in. That was a bug the UI run found; see the commit log.
- **Contradiction ("Ravi's back").** If a batch exactly reverts the facts the *latest* revision changed, Revise restores that revision's
  baseline routes and assignments (**exact undo**; eval checks routes equal the pre-sick plan). If anything else changed since,
  it applies forward and says so in the diff note. The thing I'd defend on the call: blindly undoing over later changes would
  throw away work the dispatcher has since approved.
- **Correction after completion.** Same path. The diff is labelled "after plan was complete", and the baseline is the completed plan.
- **Correction that overrides a clarify answer.** Facts carry `src=clarify:n`; the diff notes "overrides your earlier answer". A correction that
  *answers* an open question ("only three vans" while we're asking how many) resolves the interrupt, because open issues are recomputed from facts.
- **Correction that makes the plan infeasible.** Jobs go to the unassigned panel with a computed reason ("Every technician with gas_safe
  (Ravi, Priya, Kiran) is unavailable"). The eval checks conservation: every job is either on a route or reported.
- **Date change.** Everything depends on `plan:date`, so it's a full re-plan, and the diff says so.
- **Unparseable correction.** No patches, nothing re-runs, and the diff says "not understood". No silent guess.

## 4. Routing policy

| node | single | standard (≤8 jobs, ≤3 vans) | complex |
|---|---|---|---|
| intake, clarify, revise | cheap | cheap | cheap |
| assignment | none (deterministic) | cheap | **premium**: global trade-off across vans, preferences, deadlines |
| sequencing | none | cheap | cheap: a small local problem per route; runs ×N in parallel, so the price multiplies |
| risk | none | cheap | **premium**: adversarial reasoning over the whole plan |

Extraction stays on cheap because it's well-specified structured output with a deterministic cross-check behind it (named-technician check, fact resolution).
Two guards make the cheap tier safe to use: **validation/repair** (ineligible picks, missing jobs, too many vans → cheapest insertion)
and a **quality floor** (model assignment or order more than 15% worse than the deterministic plan on the computed objective → replaced, logged).
The floor is what lets you *measure* a cheap tier: the rejection rate is the quality signal.

**Providers.** `DISPATCH_LLM_PROVIDER=openai|gemini|offline`. Each provider has its own premium/cheap pair (OpenAI defaults
gpt-4.1 / gpt-4.1-mini pending VenXR's model string; Gemini gemini-3.8-flash / gemini-3.5-flash-lite). Gemini uses the native SDK with
`response_json_schema` (Pydantic schema with `$ref`s inlined) and Pydantic re-validation. Everything after the call (repair,
quality floor, redaction, fallback) is provider-agnostic, so the two can be compared on the same golden set.

## 5. Tool granularity (MCP, `mcp_server/server.py`)

Coarse reads keyed by date (`get_jobs(date)`, `get_technicians(date)`): planning always needs the whole day.
`travel_time` exists because the brief asks for it. The graph uses `get_travel_matrix`, since a plan needs about 64 pairs.
`compute_schedule` returns times **and** cost, because splitting them would let a caller pair costs with stale times.
`check_feasibility` is separate because it answers a different question (can this be served at all?).
All tools are pure.

Descriptions are written as prompts: what the tool is for, what it **won't** do ("does not know about same-day sickness; apply those yourself",
"prices exactly what you give it; does not reorder"), units, and an explicit untrusted-data warning on `notes`.
Iteration: honestly, one revision so far. The `notes` warning and "prefer get_travel_matrix" were added after writing the prompts that
consume them. They haven't been tested against a real model choosing tools, because the graph calls tools directly rather than letting a model pick.

Search-time scoring (`planning.py`) calls `core.arithmetic` in-process: thousands of evaluations, one MCP round trip each would be absurd.
Same pure function. A test asserts MCP and in-process results are identical, and the eval checks every on-screen number against an
independent re-implementation.

## 6. Five forks in the road
1. **Insertion vs re-sequencing for orphans.** Re-homing Ravi's jobs by cheapest insertion keeps every receiving route's order. A full
   re-sequence of receivers might be ₹ cheaper, but it changes plans the dispatcher already read. I chose minimum disruption.
   This is the call I most expect to be argued with.
2. **Cancel-and-replay vs cooperative stop.** Hard cancel gives low latency; cooperative cancellation would wait out a model call.
   Hard cancel plus salvage got most of both.
3. **The UI as a function of state vs model-emitted spec.** The brief says "the model emits a structured plan specification". Here the
   model emits *decisions*; code emits the spec. Otherwise a timestamp could reach the screen through tokens. Model free text is also
   passed through a number redactor (a metric: redaction count).
4. **Assignment's dependency on eligibility** (above): fact-level deps instead of artifact-level ones, to avoid over-invalidation.
5. **Quality floor**: it makes the model unable to beat the heuristic by more than "different", and unable to lose by more than 15%.
   It caught a stub model following an injected note. The cost: a model's genuinely better-but-pricier judgement (keep a senior on a repeat
   complaint) can be overruled. Senior requests are enforced as eligibility for that reason.

## 7. What I cut
- Hosted tracing (LangSmith/Langfuse): conflicts with "no external services"; see QUESTIONS #10. `node_log` + `usage` are the trace.
- Risk node that *measurably improves* schedules (P2): it annotates; it doesn't feed back.
- Multi-process deployment: runners live in one uvicorn process. Scaling out means pinning a thread id to a worker.
- Auto-recorded dependency tracking (above).
- Any real model run: no key and no network to OpenAI from where this was built. See FINDINGS.

## 8. Use of AI

> **Candidate: rewrite this section in your own words before submitting.** The facts below are a log of what happened in
> the build session. The judgements ("should it have") are yours to make, and you'll be asked about them.

- **Delegated:** almost all code was written by an AI assistant (Claude) in one long session, driven from this brief, including the docs drafts.
- **Confidently wrong, caught by running it:**
  - It wrote MCP v1 code (`FastMCP`, `isError`) against the installed MCP 2.x, where `FastMCP` is now `MCPServer` and results use `is_error`. The first smoke test hung.
  - Its first greedy planner reported four install jobs "unservable" with three vans when the day was feasible: it spent the last van on someone without the skill. Fixed with explicit van-set selection.
  - Its first number-redaction regex swallowed punctuation ("14:00, costs" → "…costs").
  - Salvaged work was dropped when a second correction landed before the first was committed (found in the Playwright UI run).
  - A commit command failed silently (stderr redirected) and history had to be redone.
- **Changed by evidence, not argument:** the named-technician cross-check and the quality floor both came from eval/test failures (I04, the stub injection), not the initial design.
- **Should be challenged:** the offline regex extractor and the golden set were written by the same author, so offline extraction scores are not evidence. That's stated in FINDINGS.
