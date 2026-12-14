"""Graph state schema. Every field's reducer is a deliberate choice; see DESIGN.md.

Three kinds of field:
  * replace  (no reducer): single-writer, whole-value fields. Only one node writes each, and
    never from a parallel branch, so last-write-wins is safe.
  * merge_dict: keyed artifacts (eligibility per job, assignment per job, route per tech...).
    Parallel `sequencing` branches each write a *different* key into `routes`; a replace
    reducer would make concurrent branch writes an error (or lose all but one). A value of
    None is a tombstone: it deletes the key. That is how Revise invalidates an artifact
    atomically, in the same superstep as everything else it does.
  * append: logs (node_log, usage, revisions, corrections). Append-only so that parallel
    branches and repeated runs never overwrite history; the barge-in eval reads these.
"""
from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


def merge_dict(left: dict | None, right: dict | None) -> dict:
    """Keyed merge with tombstones. {"__reset__": True} clears everything first."""
    out = dict(left or {})
    if not right:
        return out
    if right.get("__reset__"):
        out = {}
    for k, v in right.items():
        if k == "__reset__":
            continue
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out


class PlanState(TypedDict, total=False):
    # ---- inputs
    request: str                     # the dispatcher's original text
    today: str                       # YYYY-MM-DD, to resolve "tomorrow"
    pending_corrections: list[dict]  # input channel for barge-in: [{id, text, received_at}]
    salvage: list[dict]              # writes of sequencing branches that finished inside the
                                     # superstep a barge-in cancelled (see runner.correct)

    # ---- intake
    intake: dict | None              # raw structured extraction (what the text said)
    data: dict | None                # day's jobs/techs/matrix/rates, fetched via MCP
    facts: Annotated[dict, merge_dict]  # key -> {"v": value, "src": "intake|roster|clarify:n|correction:id"}
    clarifications: Annotated[list, operator.add]  # [{round, questions, answer, patches}]

    # ---- planning artifacts (each record carries its own `deps`)
    route_plan: dict | None          # Router decision: path + model tier per node
    eligibility: Annotated[dict, merge_dict]   # job_id -> {techs, deps}
    assignments: Annotated[dict, merge_dict]   # job_id -> {tech, reason, source, epoch, deps}
    routes: Annotated[dict, merge_dict]        # tech_id -> {job_ids, reason, source, epoch, deps, inserted}
    schedules: Annotated[dict, merge_dict]     # tech_id -> compute_schedule output (+ route_sig)
    unassigned: Annotated[dict, merge_dict]    # job_id -> {reason, kind, deps}
    cost: dict | None
    risk: dict | None

    # ---- barge-in bookkeeping
    epoch: int                       # 0 for the first plan, +1 per Revise
    corrections: Annotated[list, operator.add]          # every correction received
    applied_correction_ids: Annotated[list, operator.add]
    revisions: Annotated[list, operator.add]            # one record per Revise run
    composed_epoch: int              # last epoch Compose finished (plan complete for it)
    results: Annotated[dict, merge_dict]  # epoch -> route snapshot after Compose (for undo checks)

    # ---- observability
    node_log: Annotated[list, operator.add]  # [{epoch, node, ran, recomputed, reused, note}]
    usage: Annotated[list, operator.add]     # [{node, tier, model, in_tok, out_tok, cost_usd, provider}]
    status: str                      # intake|clarifying|planning|complete|revising|blocked
    message: str | None


def fact(state: dict, key: str, default: Any = None) -> Any:
    f = (state.get("facts") or {}).get(key)
    return default if f is None else f["v"]


def fact_src(state: dict, key: str) -> str | None:
    f = (state.get("facts") or {}).get(key)
    return None if f is None else f["src"]
