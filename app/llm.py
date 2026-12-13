"""LLM gateway: every model call in the app goes through call() here.

Provider: Anthropic (Claude) by default; with LLM_PROVIDER=groq, requests are translated for Groq's free tier by
app/groq_adapter.py and come back in the same shape, so the agent loop, tools and guardrails are unchanged.

Responsibilities
  * model fallback chain   - e.g. Opus 5.5 -> Sonnet 5.5; if every model fails the caller gets
                             LLMUnavailable and switches to the rule-based degraded mode;
  * refusal fallback       - server-side `fallbacks="default"` on the models that support it;
  * cost + latency ledger  - every attempt (success or failure) is written to llm_calls, which
                             feeds the AI-performance section of the dashboard and daily report;
  * failure injection      - honours the `llm` / `llm_latency_ms` switches in app/failures.py.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

import anthropic

from . import clock, db, failures, groq_adapter
from .config import MODEL_PRICING, settings

_client: anthropic.Anthropic | None = None
FALLBACK_CAPABLE = ("claude-opus-5-5", "claude-sonnet-5-5")


class LLMUnavailable(Exception):
    """Every model in the chain failed (or no API key is configured)."""


class BudgetExceeded(LLMUnavailable):
    """The daily LLM spend cap (DAILY_LLM_BUDGET_USD) is used up; callers fall back exactly as for an outage."""


class RateLimited(LLMUnavailable):
    """Every model failed only on per-minute rate limits (Groq free tier): a short burst, not an outage."""


class SimulatedOutage(Exception):
    pass


def budget_status() -> dict:
    """Live LLM spend since local midnight (seeded sample calls excluded) against the daily cap."""
    cap = settings.daily_llm_budget_usd
    start = clock.local_now().replace(hour=0, minute=0, second=0, microsecond=0)
    since = start.astimezone(clock.now().tzinfo).isoformat(timespec="seconds")
    spent = db.scalar("SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls WHERE created_at >= ? AND "
                      "COALESCE(prompt_version, '') != 'seed-synthetic'", [since]) or 0.0
    return {"daily_cap_usd": cap or None, "spent_today_usd": round(spent, 4),
            "exhausted": bool(cap) and spent >= cap}


@dataclass
class LLMResult:
    response: Any
    model: str
    latency_ms: int
    cost_usd: float
    fell_back: bool
    errors: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "".join(b.text for b in self.response.content if getattr(b, "type", "") == "text")


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=settings.anthropic_api_key,
                                      timeout=settings.llm_timeout_seconds, max_retries=1)
    return _client


def cost_usd(model: str, usage: Any) -> float:
    p = MODEL_PRICING.get(model)
    if p is None:
        if not model.startswith("claude"):
            return 0.0          # Groq free tier (or any unpriced non-Claude model)
        p = MODEL_PRICING["claude-opus-5-5"]
    get = (lambda k: getattr(usage, k, 0) or 0)
    return (get("input_tokens") * p["input"] + get("output_tokens") * p["output"]
            + get("cache_read_input_tokens") * p["cache_read"]
            + get("cache_creation_input_tokens") * p["cache_write"]) / 1_000_000


def _log(purpose: str, model: str, lead_id: str | None, conversation_id: int | None,
         latency_ms: int, success: bool, usage: Any = None, error: str | None = None,
         cost: float = 0.0) -> None:
    get = (lambda k: (getattr(usage, k, 0) or 0) if usage is not None else 0)
    db.insert("llm_calls", {
        "purpose": purpose, "model": model, "lead_id": lead_id, "conversation_id": conversation_id,
        "input_tokens": get("input_tokens"), "output_tokens": get("output_tokens"),
        "cache_read_tokens": get("cache_read_input_tokens"),
        "cache_write_tokens": get("cache_creation_input_tokens"),
        "latency_ms": latency_ms, "cost_usd": round(cost, 6), "success": int(success),
        "error": (error or "")[:500], "prompt_version": settings.prompt_version,
        "created_at": clock.now_iso(),
    })


def _anthropic_create(model: str, system: Any, messages: list[dict], tools: list[dict] | None, max_tokens: int,
                      effort: str | None, output_schema: dict | None) -> Any:
    kwargs: dict[str, Any] = {"model": model, "max_tokens": max_tokens, "system": system, "messages": messages}
    if tools:
        kwargs["tools"] = tools
    output_config: dict[str, Any] = {}
    if effort:
        output_config["effort"] = effort
    if output_schema:
        output_config["format"] = {"type": "json_schema", "schema": output_schema}
    if output_config:
        kwargs["output_config"] = output_config
    if model in FALLBACK_CAPABLE:
        # Policy refusals are re-run server-side on a suitable model inside the same call.
        return client().beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
    return client().messages.create(**kwargs)


def call(*, purpose: str, models: list[str], system: Any, messages: list[dict],
         tools: list[dict] | None = None, max_tokens: int = 16000, effort: str | None = "low",
         output_schema: dict | None = None, lead_id: str | None = None,
         conversation_id: int | None = None) -> LLMResult:
    if not settings.llm_enabled:
        raise LLMUnavailable(f"No {settings.api_key_name} configured - running in degraded mode.")
    if settings.daily_llm_budget_usd and budget_status()["exhausted"]:
        raise BudgetExceeded(f"Daily LLM budget of ${settings.daily_llm_budget_usd} reached - degraded mode until midnight.")
    mode = failures.get("llm")
    extra_latency = int(failures.get("llm_latency_ms") or 0)
    errors: list[str] = []
    attempts, waits, rate_errors, i = list(models), {}, 0, -1
    while i + 1 < len(attempts):
        i += 1
        model = attempts[i]
        t0 = time.perf_counter()
        try:
            if extra_latency:
                time.sleep(extra_latency / 1000)
            if mode == "all" or (mode == "primary" and i == 0):
                raise SimulatedOutage(f"Injected outage: {model} unavailable (503)")
            if settings.llm_provider == "groq":
                resp = groq_adapter.create(model=model, system=system, messages=messages, tools=tools,
                                           max_tokens=max_tokens, effort=effort, output_schema=output_schema)
            else:
                resp = _anthropic_create(model, system, messages, tools, max_tokens, effort, output_schema)
            latency = int((time.perf_counter() - t0) * 1000)
            served = getattr(resp, "model", model) or model
            cost = cost_usd(served, resp.usage)
            if resp.stop_reason == "refusal":
                _log(purpose, served, lead_id, conversation_id, latency, False, resp.usage, "refusal", cost)
                errors.append(f"{model}: refusal")
                continue
            _log(purpose, served, lead_id, conversation_id, latency, True, resp.usage, cost=cost)
            return LLMResult(resp, served, latency, cost, fell_back=i > 0, errors=errors)
        except (anthropic.AuthenticationError, groq_adapter.GroqAuthError) as e:
            _log(purpose, model, lead_id, conversation_id, int((time.perf_counter() - t0) * 1000), False,
                 error=f"auth: {e}")
            raise LLMUnavailable(f"Invalid {settings.api_key_name}.") from e
        except groq_adapter.GroqRateLimited as e:
            errors.append(f"{model}: {e}")
            waits[model] = e.retry_after
            rate_errors += 1
        except groq_adapter.GroqError as e:
            errors.append(f"{model}: {e}")
        except anthropic.BadRequestError as e:
            # Usually a parameter this model does not support - try the next model in the chain.
            errors.append(f"{model}: bad request: {e.message}")
        except anthropic.RateLimitError as e:
            errors.append(f"{model}: rate limited: {e.message}")
        except anthropic.APIStatusError as e:
            errors.append(f"{model}: HTTP {e.status_code}: {e.message}")
        except anthropic.APITimeoutError:
            errors.append(f"{model}: timeout after {settings.llm_timeout_seconds}s")
        except anthropic.APIConnectionError as e:
            errors.append(f"{model}: connection error: {e}")
        except SimulatedOutage as e:
            errors.append(str(e))
        _log(purpose, model, lead_id, conversation_id, int((time.perf_counter() - t0) * 1000), False,
             error=errors[-1])
        if i == len(attempts) - 1 and len(attempts) == len(models) and waits:
            # Every model failed and some only on per-minute rate limits (Groq free tier): wait for the one that
            # frees up first and try it once more, instead of dropping the customer into degraded mode.
            retry_model, wait = min(waits.items(), key=lambda kv: kv[1])
            if 0 < wait <= settings.groq_max_wait_seconds:
                time.sleep(wait + 0.5)
                attempts.append(retry_model)
    if errors and rate_errors == len(errors):
        raise RateLimited("; ".join(errors))
    raise LLMUnavailable("; ".join(errors))


def call_json(*, purpose: str, models: list[str], system: str, prompt: str, schema: dict,
              max_tokens: int = 8000, lead_id: str | None = None,
              conversation_id: int | None = None, effort: str = "low") -> tuple[dict, LLMResult]:
    """Structured-output call. Returns (parsed_json, result)."""
    res = call(purpose=purpose, models=models, system=system,
               messages=[{"role": "user", "content": prompt}], max_tokens=max_tokens,
               effort=effort, output_schema=schema, lead_id=lead_id, conversation_id=conversation_id)
    return parse_json(res.text), res


def parse_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise
