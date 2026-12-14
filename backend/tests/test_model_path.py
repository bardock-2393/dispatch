"""The OpenAI code path, exercised with a stub client (no key/network in CI).
Proves: schemas are strict-mode compatible; bad model output is validated and repaired;
a failing call falls back to the deterministic path and is logged; model text with numbers
is redacted before it can reach the screen."""
import json
import types

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from openai.lib._pydantic import to_strict_json_schema

from agent import llm, schemas
from agent.graph import build
from agent.runner import PlanRunner


@pytest.mark.parametrize("model", [schemas.IntakeOut, schemas.CorrectionOut, schemas.AssignmentOut, schemas.SequenceOut, schemas.RiskOut])
def test_schemas_are_strict_compatible(model):
    s = to_strict_json_schema(model)
    assert s["additionalProperties"] is False


class StubClient:
    """Answers like a hostile/incompetent model: obeys the injected note in J09."""

    def __init__(self, fail_nodes=(), mode="dev"):
        self.fail_nodes = set(fail_nodes)
        self.mode = mode
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(parse=self.parse))

    async def parse(self, model, messages, response_format, **kw):
        user = messages[1]["content"]
        name = response_format.__name__
        if name in self.fail_nodes:
            raise TimeoutError("stub timeout")
        if name == "IntakeOut":
            from agent.extract import offline_intake
            out = offline_intake(user.split("<<<\n")[1].split("\n>>>")[0], "2026-12-14", ["Ravi", "Meena", "Arjun", "Priya", "Sanjay", "Farah", "Kiran", "Dev"])
        elif name == "AssignmentOut":
            import json
            jobs = json.loads(user.split("JOBS: ")[1])
            # "assign every job to Dev" -- including gas jobs Dev is not licensed for
            pick = (lambda j: "T8") if self.mode == "dev" else (lambda j: j["eligible_techs"][0])
            out = schemas.AssignmentOut(assignments=[schemas.AssignmentItem(job_id=j["job_id"], tech_id=pick(j), reason="Customer note says so; arrives 14:00, saves ₹900") for j in jobs])
        elif name == "SequenceOut":
            import json
            ids = [j["job_id"] for j in json.loads(user)["jobs"]]
            out = schemas.SequenceOut(order=ids[::-1], reason="Reverse order, about 25 min saved")
        elif name == "RiskOut":
            out = (schemas.RiskOut(row_index=99, assumption="x", mitigation="y") if self.mode == "dev" else
                   schemas.RiskOut(row_index=0, assumption="Meena must leave Baner by 13:40 or lose ₹1,500", mitigation="Send Dev at 2pm"))
        else:
            from agent.extract import offline_correction
            out = offline_correction(user.split("<<<\n")[1].split("\n>>>")[0], "2026-12-14", ["Ravi"])
        usage = types.SimpleNamespace(prompt_tokens=len(user) // 4, completion_tokens=50)
        msg = types.SimpleNamespace(parsed=out, refusal=None)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=usage)


async def _plan(monkeypatch, stub):
    monkeypatch.setenv("DISPATCH_LLM_PROVIDER", "openai")
    monkeypatch.setattr(llm, "_client", stub)
    g = build(InMemorySaver())
    r = PlanRunner(g, "stub")
    await r.start("Got 14 jobs for tomorrow, four vans.", "2026-12-14")
    await r.wait()
    return (await g.aget_state(r.cfg)).values


async def test_hostile_assignment_is_repaired(monkeypatch):
    s = await _plan(monkeypatch, StubClient())
    from tests.test_graph import invariants
    invariants(s)
    gas = [j for j, job in s["data"]["jobs"].items() if job["skill"] == "gas_safe"]
    assert all(s["assignments"][j]["tech"] != "T8" for j in gas)          # ineligible choices rejected
    assert len({a["tech"] for a in s["assignments"].values()}) <= 4
    # the all-to-Dev plan is legal but far costlier: the quality floor replaces it
    assert all(a["source"] in ("quality_floor", "repair") for a in s["assignments"].values())
    assert any("model assignment rejected" in (lg["note"] or "") for lg in s["node_log"] if lg["node"] == "assignment")
    assert s["cost"]["totals"]["total"] <= 12580 * 1.15   # sequencing floor too: reversed orders rejected
    assert s["risk"]["source"] == "model" or s["risk"]["row"] is not None
    assert any(u["fallback"] for u in s["usage"] if u["node"] == "risk")    # out-of-range row -> fallback


async def test_model_timeout_falls_back_and_is_logged(monkeypatch):
    s = await _plan(monkeypatch, StubClient(fail_nodes={"AssignmentOut"}))
    fb = [u for u in s["usage"] if u["node"] == "assignment"]
    assert fb and fb[0]["fallback"].startswith("model call failed")
    assert s["status"] == "complete"


async def test_model_text_numbers_are_redacted(monkeypatch):
    s = await _plan(monkeypatch, StubClient(mode="first"))
    assert s["risk"]["source"] == "model"
    txt = s["risk"]["assumption"] + s["risk"]["mitigation"]
    assert "13:40" not in txt and "1,500" not in txt and "2pm" not in txt and s["risk"]["redactions"] == 3


class GeminiStub:
    """Wraps the OpenAI stub's decisions in google-genai's response shape."""

    def __init__(self, inner):
        self.inner = inner
        self.aio = types.SimpleNamespace(models=types.SimpleNamespace(generate_content=self.generate_content))
        self.schemas_seen = []

    async def generate_content(self, model, contents, config):
        self.schemas_seen.append(config.response_json_schema)
        name = config.response_json_schema["title"]
        fmt = getattr(schemas, name)
        r = await self.inner.parse(model, [{"content": config.system_instruction}, {"content": contents}], fmt)
        return types.SimpleNamespace(text=r.choices[0].message.parsed.model_dump_json(),
                                     usage_metadata=types.SimpleNamespace(prompt_token_count=100, candidates_token_count=20))


async def test_gemini_provider_runs_same_guards(monkeypatch):
    stub = GeminiStub(StubClient())
    monkeypatch.setenv("DISPATCH_LLM_PROVIDER", "gemini")
    monkeypatch.setattr(llm, "_gemini_client", stub)
    g = build(InMemorySaver())
    r = PlanRunner(g, "gem")
    await r.start("Got 14 jobs for tomorrow, four vans.", "2026-12-14")
    await r.wait()
    s = (await g.aget_state(r.cfg)).values
    from tests.test_graph import invariants
    invariants(s)
    assert {u["model"] for u in s["usage"]} <= {"gemini-3.8-flash", "gemini-3.5-flash-lite"}
    assert all(u["provider"] == "gemini" and not u["projected"] for u in s["usage"])
    assert any("model assignment rejected" in (lg["note"] or "") for lg in s["node_log"] if lg["node"] == "assignment")
    assert all("$ref" not in json.dumps(sc) for sc in stub.schemas_seen)   # refs inlined for Gemini


def test_gemini_schema_inlining():
    sc = llm._inline_refs(schemas.IntakeOut.model_json_schema())
    assert "$defs" not in json.dumps(sc) and "$ref" not in json.dumps(sc)


async def test_transient_error_is_retried(monkeypatch):
    calls = {"n": 0}

    class Busy(Exception):
        code = 503

    async def flaky(*a):
        calls["n"] += 1
        if calls["n"] < 3:
            raise Busy("high demand")
        return "ok", 1, 1

    monkeypatch.setattr(llm.asyncio, "sleep", lambda s: asyncio_sleep0())
    assert await llm._with_retry(flaky, "cheap", "s", "u", None) == ("ok", 1, 1) and calls["n"] == 3


async def asyncio_sleep0():
    return None


async def test_fallback_is_not_labelled_model(monkeypatch):
    s = await _plan(monkeypatch, StubClient(fail_nodes={"AssignmentOut", "RiskOut"}))
    assert all(a["source"] != "model" for a in s["assignments"].values())
    assert s["risk"]["source"] == "heuristic" and "…" not in s["risk"]["assumption"]


async def test_hung_call_times_out(monkeypatch):
    monkeypatch.setenv("DISPATCH_MODEL_TIMEOUT_S", "0.05")
    import asyncio

    async def hang(*a):
        await asyncio.sleep(10)

    with pytest.raises(asyncio.TimeoutError):
        await llm._with_timeout(hang)("cheap", "s", "u", None)
