# Questions for VenXR

The brief invites questions that surface contradictions. These are the ones I'd send on day one, each with the
assumption I built on so the work wasn't blocked. Every assumption is one switch in code.

1. **The arrival formula contradicts its own travel rule.** `arrival(job_n) = shift_start + Σ(travel + duration) for all prior jobs`
   gives the first job zero travel, but the next line says travel for the first job comes from the home zone.
   *Assumed:* the travel leg into job_n is included (`core/arithmetic.py`). Read literally, every first arrival is 5–55 min earlier.

2. **No waiting term.** Jobs have windows they "must land inside", but the formula never waits for `window_start`.
   *Assumed:* formula wins. Early arrivals are flagged in the UI, never silently shifted. Several plans show an "early" tag
   because of this, and the planner has no reason to avoid them.

3. **`on_clock_minutes` is undefined.** If it runs to end of route, overtime minutes are billed at 1× and again at 1.5× (2.5× total).
   *Assumed:* `min(end_of_route, shift_end) − shift_start`, so overtime is billed once, at 1.5×.

4. **Idle technicians cost nothing.** A technician with no jobs contributes ₹0, so the cost function rewards cramming work onto
   fewer people and adding overtime over opening another van. Is an undispatched technician on the payroll for the day?
   *Assumed:* no (cost 0). This shapes every plan.

5. **"Job 7 just became an emergency, *today*"** while planning *tomorrow*. Does the job move to today's plan or leave tomorrow's?
   *Assumed:* priority change within the plan's date. A date move would be a different correction (`job_cancel` from this day).

6. **"Only three vans, one's in the shop"** doesn't say which van, and vans aren't modelled separately from technicians.
   *Assumed:* van count caps how many technicians get routes. The brief says a fleet change invalidates assignment and downstream; I follow that.

7. **Are window misses soft or hard?** The cost model prices them (penalty), so they're soft. A stated deadline ("building shuts at 2")
   can't be priced away. *Assumed:* windows soft, dispatcher-stated deadlines hard (job finished by then), plus a
   120-minute overtime cap I added so "infeasible" has a meaning.

8. **Rounding level.** *Assumed:* each route line item rounded half-up to the rupee; totals are sums of the displayed numbers, so the screen adds up.

9. **Premium model string** is `[MODEL_STRING_TO_BE_CONFIRMED_BY_VENXR]`. Prices in `agent/llm.py` are placeholders until it is confirmed,
   so every dollar figure in FINDINGS is relative (routed vs all-premium), not absolute.

10. **"No external services beyond the LLM" vs LangSmith/Langfuse for P2 tracing**: both are external services. Is a hosted tracer allowed?
    *Assumed:* no. I didn't add tracing (see DESIGN "What I cut").
