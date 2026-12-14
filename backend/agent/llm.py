"""Model access with two tiers and a deterministic offline provider.

Every model call goes through `complete()`. A node supplies:
  * the real prompt (system + user) and a Pydantic output schema (OpenAI structured outputs);
  * `offline`: a deterministic function producing the same schema without a model.

DISPATCH_LLM_PROVIDER=openai  -> real calls, tier -> model from env.
DISPATCH_LLM_PROVIDER=offline -> the deterministic function runs; the prompt is still
                                 built and its size recorded, so routing cost can be
                                 *projected* (labelled as projected everywhere).

If a real call fails or its output fails validation, the node's deterministic function
is used and the fallback is logged. A model can never block a plan, and it can never put a
number on screen (see sanitize_text).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass
from typing import Callable, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

PROVIDER = lambda: os.environ.get("DISPATCH_LLM_PROVIDER", "offline")  # offline | openai | gemini  # noqa: E731

# Model strings per provider and tier. The brief leaves OpenAI premium as
# [MODEL_STRING_TO_BE_CONFIRMED_BY_VENXR]; every default is overridable by env.
_MODEL_DEFAULTS = {
    "openai": {"premium": ("DISPATCH_PREMIUM_MODEL", "gpt-4.1"), "cheap": ("DISPATCH_CHEAP_MODEL", "gpt-4.1-mini")},
    "gemini": {"premium": ("DISPATCH_GEMINI_PREMIUM_MODEL", "gemini-3.8-flash"), "cheap": ("DISPATCH_GEMINI_CHEAP_MODEL", "gemini-3.5-flash-lite")},
}
# USD per 1M tokens (input, output). ASSUMED list prices for the default models; override by env.
_PRICE_DEFAULTS = {
    "openai": {"premium": (2.00, 8.00), "cheap": (0.40, 1.60)},
    "gemini": {"premium": (1.25, 10.00), "cheap": (0.30, 2.50)},
}


def _provider_family() -> str:
    p = PROVIDER()
    return p if p in _MODEL_DEFAULTS else "openai"  # offline projects against the OpenAI defaults


def model_for(tier: str) -> str:
    env, default = _MODEL_DEFAULTS[_provider_family()][tier]
    return os.environ.get(env, default)


def price_for(tier: str) -> tuple[float, float]:
    fam = _provider_family()
    pi, po = _PRICE_DEFAULTS[fam][tier]
    pre = f"DISPATCH_{fam.upper()}_{tier.upper()}"
    return float(os.environ.get(pre + "_IN", pi)), float(os.environ.get(pre + "_OUT", po))


def offline_latency() -> float:
    """Simulated per-call latency for the offline provider (demo only; 0 in evals)."""
    return float(os.environ.get("DISPATCH_OFFLINE_LATENCY_MS", "0")) / 1000.0


def est_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def cost_usd(tier: str, tin: int, tout: int) -> float:
    pi, po = price_for(tier)
    return tin / 1e6 * pi + tout / 1e6 * po


# Job ids (J07), tech ids (T1) are references, not quantities; everything else numeric is redacted.
_NUM = re.compile(r"(?:₹\s?|\b(?:rs\.?|inr)\s*)?(?<!\w)\d+(?:[:.,]\d+)*(?:\s*(?:am|pm|mins?|minutes?|hours?|hrs?|rupees?)\b)?", re.I)


def sanitize_text(text: str) -> tuple[str, int]:
    """Strip model-generated numbers (times, money, minutes) from free text before it can
    reach the screen. Returns (clean_text, n_redactions). The count is an eval metric."""
    if not text:
        return text, 0
    n = 0

    def sub(m):
        nonlocal n
        n += 1
        return "…"

    return _NUM.sub(sub, text), n


@dataclass
class CallResult:
    value: BaseModel
    usage: dict
    fallback: str | None = None


_client = None         # OpenAI client (tests monkeypatch this)
_gemini_client = None  # google-genai client (tests monkeypatch this)


def _openai():
    global _client
    if _client is None:
        from openai import AsyncOpenAI

        _client = AsyncOpenAI()
    return _client


def _gemini():
    global _gemini_client
    if _gemini_client is None:
        from google import genai

        _gemini_client = genai.Client()  # reads GEMINI_API_KEY (or GOOGLE_API_KEY)
    return _gemini_client


async def _call_openai(tier, system, user, schema):
    resp = await _openai().chat.completions.parse(
        model=model_for(tier),
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        response_format=schema, temperature=0, seed=7,
    )
    value = resp.choices[0].message.parsed
    if value is None:
        raise ValueError(resp.choices[0].message.refusal or "no parsed output")
    return value, resp.usage.prompt_tokens, resp.usage.completion_tokens


def _inline_refs(schema: dict) -> dict:
    """Pydantic emits $defs/$ref for nested models; inline them so the schema stays within
    the JSON-schema subset Gemini's structured output accepts."""
    defs = schema.get("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].split("/")[-1]])
            return {k: walk(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)


async def _call_gemini(tier, system, user, schema):
    """Gemini structured output: JSON mode constrained by the same Pydantic schema, then
    validated by Pydantic again (the API constrains shape; validation is still ours)."""
    from google.genai import types

    resp = await _gemini().aio.models.generate_content(
        model=model_for(tier),
        contents=user,
        config=types.GenerateContentConfig(
            system_instruction=system, response_mime_type="application/json",
            response_json_schema=_inline_refs(schema.model_json_schema()), temperature=0, seed=7,
        ),
    )
    if not resp.text:
        raise ValueError("empty Gemini response (blocked or no candidates)")
    value = schema.model_validate_json(resp.text)
    um = resp.usage_metadata
    return value, (um.prompt_token_count or 0) if um else 0, (um.candidates_token_count or 0) if um else 0


TRANSIENT = {429, 500, 502, 503, 504}


def call_timeout() -> float:
    return float(os.environ.get("DISPATCH_MODEL_TIMEOUT_S", "45"))


def _with_timeout(call):
    """A hung provider call must not freeze a plan (found live: the Gemini eval sat idle on
    a call with no deadline). On timeout the node falls back to its deterministic path."""
    async def run(*args):
        return await asyncio.wait_for(call(*args), timeout=call_timeout())
    return run


def _status(e: Exception):
    return getattr(e, "code", None) or getattr(e, "status_code", None)


async def _with_retry(call, *args, attempts: int = 3):
    """Retry transient provider errors (found live: Gemini returned 503 'high demand' on 3 of 6
    calls). Backoff 1s, 2s. Anything else, or the last failure, goes to the caller's fallback."""
    for i in range(attempts):
        try:
            return await call(*args)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if _status(e) not in TRANSIENT or i == attempts - 1:
                raise
            await asyncio.sleep(2 ** i)


def model_answered(usage: dict | None) -> bool:
    """True only if a real model produced the value (not offline, not a fallback)."""
    return bool(usage) and not usage["projected"] and not usage["fallback"]


async def complete(
    *,
    node: str,
    tier: str,
    system: str,
    user: str,
    schema: type[T],
    offline: Callable[[], T],
    validate: Callable[[T], str | None] | None = None,
) -> CallResult:
    """One structured model call with validation and deterministic fallback."""
    tin = est_tokens(system) + est_tokens(user)
    t0 = time.perf_counter()
    provider = PROVIDER()
    fallback = None
    if provider in ("openai", "gemini"):
        try:
            call = _call_openai if provider == "openai" else _call_gemini
            value, tin, tout = await _with_retry(_with_timeout(call), tier, system, user, schema)
            err = validate(value) if validate else None
            if err:
                fallback = f"model output rejected: {err}"
                value = offline()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # network, schema, refusal, safety block...
            fallback = f"model call failed: {type(e).__name__}: {e}"[:300]
            value = offline()
            tout = est_tokens(value.model_dump_json())
    else:
        lat = offline_latency()
        if lat:
            await asyncio.sleep(lat)
        value = offline()
        tout = est_tokens(value.model_dump_json())
    usage = {
        "node": node,
        "tier": tier,
        "model": model_for(tier) if provider != "offline" else f"offline({model_for(tier)})",
        "provider": provider,
        "in_tok": tin,
        "out_tok": tout,
        "cost_usd": round(cost_usd(tier, tin, tout), 6),
        "all_premium_cost_usd": round(cost_usd("premium", tin, tout), 6),
        "projected": provider == "offline",
        "latency_ms": round((time.perf_counter() - t0) * 1000),
        "fallback": fallback,
    }
    return CallResult(value, usage, fallback)


def as_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
