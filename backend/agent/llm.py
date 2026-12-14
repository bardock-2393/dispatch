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

PROVIDER = lambda: os.environ.get("DISPATCH_LLM_PROVIDER", "offline")  # noqa: E731

# Model strings: the brief leaves premium as [MODEL_STRING_TO_BE_CONFIRMED_BY_VENXR].
MODELS = {
    "premium": lambda: os.environ.get("DISPATCH_PREMIUM_MODEL", "gpt-4.1"),
    "cheap": lambda: os.environ.get("DISPATCH_CHEAP_MODEL", "gpt-4.1-mini"),
}
# USD per 1M tokens (input, output). ASSUMED list prices for the default models above;
# override with env when VenXR confirms the premium model. Used for cost reporting only.
PRICES = {
    "premium": (float(os.environ.get("DISPATCH_PREMIUM_IN", 2.00)), float(os.environ.get("DISPATCH_PREMIUM_OUT", 8.00))),
    "cheap": (float(os.environ.get("DISPATCH_CHEAP_IN", 0.40)), float(os.environ.get("DISPATCH_CHEAP_OUT", 1.60))),
}


def offline_latency() -> float:
    """Simulated per-call latency for the offline provider (demo only; 0 in evals)."""
    return float(os.environ.get("DISPATCH_OFFLINE_LATENCY_MS", "0")) / 1000.0


def est_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def cost_usd(tier: str, tin: int, tout: int) -> float:
    pi, po = PRICES[tier]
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


_client = None


def _openai():
    global _client
    if _client is None:
        from openai import AsyncOpenAI

        _client = AsyncOpenAI()
    return _client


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
    if provider == "openai":
        try:
            resp = await _openai().chat.completions.parse(
                model=MODELS[tier](),
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format=schema,
                temperature=0,
                seed=7,
            )
            value = resp.choices[0].message.parsed
            if value is None:
                raise ValueError(resp.choices[0].message.refusal or "no parsed output")
            tin = resp.usage.prompt_tokens
            tout = resp.usage.completion_tokens
            err = validate(value) if validate else None
            if err:
                fallback = f"model output rejected: {err}"
                value = offline()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # network, schema, refusal...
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
        "model": MODELS[tier]() if provider == "openai" else f"offline({MODELS[tier]()})",
        "provider": provider,
        "in_tok": tin,
        "out_tok": tout,
        "cost_usd": round(cost_usd(tier, tin, tout), 6),
        "all_premium_cost_usd": round(cost_usd("premium", tin, tout), 6),
        "projected": provider != "openai",
        "latency_ms": round((time.perf_counter() - t0) * 1000),
        "fallback": fallback,
    }
    return CallResult(value, usage, fallback)


def as_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
