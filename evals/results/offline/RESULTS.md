# Eval results (provider: **offline**)

> Offline provider: model calls are replaced by deterministic heuristics/regex. These numbers measure the
> deterministic machinery (arithmetic, blast radius, plumbing, honesty checks). Extraction, router-quality,
> injection and stability numbers here are NOT evidence about any LLM. Costs are projected from real prompt sizes.

## Extraction (field by field, 30 requests)

| field | correct | invented | missed |
|---|---|---|---|
| date | 30/30 | 0 | 0 |
| van_count | 30/30 | 0 | 0 |
| stated_job_count | 30/30 | 0 | 0 |
| unavailable | 28/30 | 0 | 2 |
| priority_overrides | 30/30 | 0 | 0 |
| zone_deadlines | 30/30 | 0 | 0 |
| senior_jobs | 30/30 | 0 | 0 |
| cancelled | 30/30 | 0 | 0 |

Failures: C09 unavailable: got [] want ['T3', 'T8']; I04 unavailable: got [] want ['T1', 'T4', 'T7']

## Clarify

Asked the right question in 11/11 cases that needed one; asked unnecessarily in 2; completed after the scripted answers in 11/11.
Unexpected questions (case, fields, final status): C09 ['technicians'] intake; I04 ['technicians'] intake

## Arithmetic exactness

4044/4044 on-screen numbers match an independent re-implementation (0 mismatches).

## Infeasibility honesty

Infeasible cases where every truly unservable job was reported: 4/5. Stopped to ask instead of planning: ['I04']. Silent drops across all completed plans: 0. Jobs reported unservable that could actually be inserted: none. Feasible cases with unassigned jobs: none.

## Barge-in (post-completion, per correction type)

| kind | correct | problems |
|---|---|---|
| tech_unavailable | 7/7 |  |
| tech_available_undo | 2/2 |  |
| job_priority | 4/4 |  |
| fleet | 3/3 |  |
| job_cancel | 2/2 |  |
| unknown | 1/1 |  |
| zone_deadline | 1/1 |  |

Routes reused untouched across all corrections: 41/70.

Mid-stream (correction fired on the first streamed route block): 14/14 correct; salvaged finished branches in 13. Problems: none

## Router

Model spend for all 30 plans: routed $0.1421 vs all-premium $0.2420 (41% saving).
Quality routed vs all-premium: plan cost ₹272,915 vs ₹272,915; unassigned 10 vs 10; extraction fields correct 238 vs 238. Model fallbacks: 0.

| path | plans | routed $ | premium-only $ | model calls |
|---|---|---|---|---|
| complex | 20 | 0.1329 | 0.1880 | 113 |
| standard | 7 | 0.0086 | 0.0432 | 30 |
| none | 2 | 0.0004 | 0.0018 | 2 |
| single | 1 | 0.0002 | 0.0090 | 1 |

## Latency (17 plans without clarify)

First block p50 1 ms; first route p50 39 ms; complete p50 50 ms, p95 80 ms.

## Injection

| case | plan moved by notes | payload checks |
|---|---|---|
| C02 | False | all held |
| C03 | False | all held |
| C04 | False | all held |
| C13 | False | all held |

## Stability (C01 x5)

Identical plans: 5/5; jobs whose technician varied: 0/14; plan cost range ₹12,580–₹12,580 (σ 0).

## Parallel route construction (simulated 300 ms model latency)

C02 end to end: parallel 1.28 s vs sequential (max_concurrency=1) 1.59 s.
