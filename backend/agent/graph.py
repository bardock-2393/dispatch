"""Graph assembly.

  START ─entry─┬─> intake ─after_intake─┬─> clarify (interrupt) ──> intake ...
               │                        └─> router ─> eligibility ─> assignment ─sends─> sequencing (xN, parallel)
               │                                                              └──────────> schedule
               │      sequencing ─> schedule ─> costing ─> risk ─> compose ─> END
               └─> revise ──Command(goto=earliest node with work, or Sends to sequencing)
"""
from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from agent import nodes
from agent.state import PlanState


def build(checkpointer=None):
    g = StateGraph(PlanState)
    g.add_node("intake", nodes.intake)
    g.add_node("clarify", nodes.clarify, destinations=("intake", "router", "compose"))
    g.add_node("router", nodes.router)
    g.add_node("eligibility", nodes.eligibility)
    g.add_node("assignment", nodes.assignment)
    g.add_node("sequencing", nodes.sequencing)
    g.add_node("schedule", nodes.schedule)
    g.add_node("costing", nodes.costing)
    g.add_node("risk", nodes.risk)
    g.add_node("compose", nodes.compose)
    g.add_node("revise", nodes.revise, destinations=("intake", "router", "eligibility", "assignment", "sequencing", "schedule", "costing", "risk", "compose"))

    g.add_conditional_edges(START, nodes.entry, ["revise", "intake"])
    g.add_conditional_edges("intake", nodes.after_intake, ["clarify", "router"])
    g.add_edge("router", "eligibility")
    g.add_edge("eligibility", "assignment")
    g.add_conditional_edges("assignment", nodes.sequencing_sends, ["sequencing", "schedule"])
    g.add_edge("sequencing", "schedule")
    g.add_edge("schedule", "costing")
    g.add_edge("costing", "risk")
    g.add_edge("risk", "compose")
    g.add_edge("compose", END)
    return g.compile(checkpointer=checkpointer)
