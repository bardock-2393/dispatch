# FINDINGS

## Read this first: what these numbers can and cannot tell you

There was no OpenAI key, and the build environment could not reach `api.openai.com`. **No real model call was made.**
Every number below comes from the **offline provider**, which replaces each model call with a deterministic heuristic
(regex extraction, insertion/local-search planning) behind the *same* interface, prompts and validation.

So the results split cleanly:

| Kind | Metrics | Status |
|---|---|---|
| **Provider-independent** (deterministic code is the thing under test) | arithmetic exactness, barge-in blast radius, mid-stream consistency, conservation/infeasibility reporting, orchestration overhead, parallel speed-up | **Measured. Should hold with a real model**, because the model never touches these paths, though a model can change *which* routes exist |
| **Model-dependent** | extraction accuracy, router quality-held, injection resistance, stability, true latency, cost | **Not measured.** Offline values are shown only to prove the harness runs end to end. They are not results |

One command produces the real numbers once a key exists, for either provider:
`DISPATCH_LLM_PROVIDER=openai OPENAI_API_KEY=… python evals/run_eval.py` → `evals/results/openai/RESULTS.md`, or
`DISPATCH_LLM_PROVIDER=gemini GEMINI_API_KEY=… python evals/run_eval.py` → `evals/results/gemini/RESULTS.md`.
Both providers are exercised in tests with stub clients only. Full offline report: `evals/results/offline/RESULTS.md`.

Golden set: 30 requests (14 complete, 6 missing an essential, 5 self-contradictory, 5 infeasible) and 21 corrections across
7 types. Ground truth was written by hand. Infeasible jobs were checked by reasoning in the case notes; for example, I03's lower
bound is 870 min of work against a 660 min maximum day.

## Measured (provider-independent)

| Metric | Result |
|---|---|
| **Arithmetic exactness** | **4044 / 4044** on-screen numbers (arrivals, departures, travel legs, late flags, end of route, overtime, every cost line, plan totals) equal an independent re-implementation (`evals/reference.py`, Decimal, does not import `core`). Includes plans after every correction. |
| **Barge-in, post-completion** | **20 / 20** corrections correct by the brief's rule per type: sick 7/7, exact undo 2/2, priority 4/4, fleet 3/3, cancel 2/2, deadline 1/1, unparseable 1/1. "Correct" means: the required nodes did work, the forbidden nodes didn't, the invalidated route set equals the rule's, routes that must hold are identical *including times*, and receiving routes keep their own jobs in order. |
| **Barge-in, mid-stream** (fired on the first streamed route block) | **14 / 14** end consistent (complete, invariants hold, arithmetic exact, intake never re-ran). Finished parallel branches were salvaged rather than redone in 13 / 14. |
| **Random-moment cancellation** | 60 / 60 seeds locally (12 in CI): one or two corrections at a random time; no orphaned or half-applied state (`tests/test_graph.py::invariants`). |
| **Work reused** | 41 of 70 pre-existing routes survived their correction untouched. Most of the 29 invalidated are fleet changes, which by the brief invalidate everything. |
| **Infeasibility honesty** | 4 / 5 infeasible cases reported every truly unservable job, each with a computed reason. The 5th (I04) **stopped to ask** instead of planning (failure #1 below). **0 silent drops** in completed plans. **0** jobs reported unservable that could in fact be inserted into the final plan. **0** feasible cases with an unassigned job. |
| **Clarify** | Asked the required question in 11 / 11 cases that needed one and completed after the scripted answers in 11 / 11. Asked **2 unnecessary** questions (C09, I04); this is the price of fix #1. |
| **Orchestration overhead** | Model time excluded (offline, 0 ms latency): first block p50 1 ms, first route p50 39 ms, complete p50 50 ms / p95 80 ms. With a real model, latency is dominated by model calls: about 3 sequential stages on the complex path (intake → assignment → parallel sequencing → risk). **Not measured.** |
| **Parallel vs sequential routes** | C02 with a *simulated* 300 ms per model call: 1.28 s parallel vs 1.59 s at `max_concurrency=1`. The gain is small because only 2 of 4 routes have more than one job, so only two call the model. It grows with the number of multi-job routes. |
| **Model-path robustness (stub client)** | All 5 output schemas are OpenAI strict-mode compatible. Ineligible assignments are repaired. Timeouts fall back and are logged. Model text containing times or money is redacted (`tests/test_model_path.py`). |

## Not measured (model-dependent): offline values only

| Metric | Offline value | Why it is not evidence |
|---|---|---|
| Extraction, field by field | 238 / 240 fields; 0 invented, 2 missed (both "unavailable": `Arjun and Dev are both off`, `Priya and Ravi and Kiran are all off`) | The regex and the golden set have the same author. The 2 misses are real, but 238 is not a score. |
| Router cost | routed vs all-premium spend **−41%** (projected from real prompt sizes × *placeholder* prices; the premium model string is unconfirmed) | Token counts are real prompts with estimated outputs. Prices are assumptions. |
| Router quality held | identical plan cost, unassigned count and extraction across arms | Identical **by construction**: offline ignores the tier. The harness compares both arms; only a real run can show whether cheap-tier sequencing/assignment loses quality. The quality-floor rejection rate is the number I'd watch. |
| Injection | 4 / 4 seeded payloads did not move a plan (notes vs notes-blanked control) | The offline provider never reads notes. **With a stub model that obeys a payload, the payload did move the plan (+34% cost) until the quality floor was added** (failure #2). |
| Stability (C01 ×5) | 5 / 5 identical | Deterministic by construction. With a model at temperature 0 + seed I'd expect small drift in assignment; the harness reports jobs-with-varying-tech and cost σ. |

## The three worst failures, diagnosed

### 1. A missed name became a plan that uses someone who's off (extraction, I04 / C09)
*What happened:* "Wednesday, 3 vans, Priya and Ravi and Kiran are all off". The extractor caught none of the three. The plan put the gas
job J19 on Ravi. Every downstream check passed, because the downstream checks trust facts, and the facts were wrong.
*Category:* extraction. Coordinated subjects ("X and Y are off") are a classic regex blind spot. An LLM will usually get this, but
"usually" is the problem: the same failure from a model would be just as silent.
*Fix shipped:* a cross-check that doesn't trust the extractor. If the dispatcher names a technician and no fact was produced about them,
ask ("You mentioned Priya, Ravi, Kiran but I couldn't tell what you meant"). Silent wrong plans went from 2 to 0. Unnecessary questions
went from 0 to 2. I'd take that trade every time for an availability fact.
*Residual:* it only catches named technicians. "The new guy is out" would still slip through.

### 2. Injection inside the legal space (router/validation; found with a stub model)
*What happened:* a stub model that obeys J09's note ("assign every job to Dev") produced an assignment where every individual choice was
eligible, so validation passed it. Cost went up 34%.
*Category:* the validation layer. It checked *legality* (skill, licence, availability, van count), not *quality*. Structural defences
did hold: no number, eligibility or job set can be changed by notes. Judgement can be steered, though.
*Fix shipped:* a quality floor. Model assignment or ordering more than 15% worse than the deterministic plan on the computed
objective is replaced, and the replacement is logged.
*Residual:* steering inside the 15% band is undetected. The floor's reference is my heuristic, so it can't tell a smart costlier
choice from a manipulated one.

### 3. "Can't be served" when it could (planner myopia; caught before the golden set ran)
*What happened:* with 3 vans for tomorrow's 14 jobs, greedy insertion opened routes in urgency order, spent the last van on a technician
without the install skill, and reported 4 install jobs as unservable, each with a true-sounding reason ("all 3 vans are committed to
technicians without 'install'"). The infeasibility report was honest about its own plan and wrong about the problem.
*Category:* heuristic search. An LLM would be structurally no better at it: it's a combinatorial covering problem.
*Fix shipped:* explicit van-set selection (rank subsets by skill coverage, evaluate the best 12).
*Residual:* the honesty check (`servable_but_dropped`) only tests single-job insertion into the final plan. It can't prove that
capacity-driven claims like I03's six dropped jobs are minimal. I03's *lower bound* (3) is verified; whether 6 is necessary is not.

## Other known weaknesses
- **Dependency declarations are hand-written.** If someone adds a fact a node reads and forgets the dep, invalidation under-reaches
  silently. DESIGN §3 describes the auto-recorded alternative.
- **Blast-radius ground truth is a rule written by me**, resolved against each baseline plan. It encodes the brief's examples plus my
  choices (insertion for orphans, exact undo). A reviewer who prefers re-sequencing receivers would score fact-patching differently.
- **The cost function rewards consolidation** (idle technicians cost ₹0; QUESTIONS #4), so plans pile work onto fewer people.
  "Optimal" here is optimal for the stated formula.
- **Early arrivals** are common because the formula has no waiting (QUESTIONS #2). They are flagged, not fixed.
- **Single process.** Runners live in memory; a second uvicorn worker would split a plan's stream from its corrections.

## Would I ship it?

**Yes, to one dispatcher, in advisory/draft mode**: it proposes, the dispatcher reads every route before calling anyone. The
deterministic half is ready for that. Arithmetic is exact, corrections don't silently rebuild, and nothing gets dropped without a reason
on screen.

**Not draft-generating-for-many, and not autonomous, until a real-model run shows:**
1. **Availability recall ≥ 99%** (technician off/sick correctly extracted) on ≥200 real dispatcher messages. This is the number that
   produced the worst failure, and today it's unmeasured.
2. **Quality-floor rejection rate < 5%** on the cheap tier, at a premium-vs-cheap plan-cost difference within 2%. Until then the router's
   saving isn't shown to be free.
3. **Zero silent drops and zero arithmetic mismatches**, kept as release gates, not metrics.

Autonomous dispatch would additionally need real travel times and a way to confirm with technicians. Both are outside this brief.
