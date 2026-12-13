"""Groq provider adapter (free tier), used when LLM_PROVIDER=groq.

Groq serves open-weight models through an OpenAI-compatible Chat Completions API. The rest of the app speaks
the Anthropic Messages shape (system blocks, content blocks, tool_use / tool_result), so this module translates
in both directions and nothing else changes:

  request  : system blocks + messages (incl. tool_use / tool_result blocks) + tools  ->  chat-completions body
  response : choices[0].message (+ tool_calls)  ->  an object with .content blocks, .stop_reason, .usage, .model

Claude-only features have no equivalent here and are dropped or approximated: prompt caching (cache_control is
ignored), effort (mapped to reasoning_effort on gpt-oss models), structured outputs (JSON mode plus the schema in
the system prompt) and server-side refusal fallbacks (the app's own model chain still applies).
"""
from __future__ import annotations

import json
import re
import time
from types import SimpleNamespace as NS
from typing import Any

import httpx

from .config import settings

_http: httpx.Client | None = None
MAX_COMPLETION_TOKENS = 8192
_THINK = re.compile(r"<think>.*?</think>\s*", re.S)


class GroqError(Exception):
    """A failed request; the caller moves on to the next model in the chain."""


class GroqAuthError(GroqError):
    """Missing or invalid GROQ_API_KEY: no model will work, so the caller stops trying."""


class GroqRateLimited(GroqError):
    """HTTP 429. retry_after is how long Groq says to wait (seconds); the caller decides whether to wait."""

    def __init__(self, message: str, retry_after: float = 0.0):
        super().__init__(message)
        self.retry_after = retry_after


def client() -> httpx.Client:
    global _http
    if _http is None:
        _http = httpx.Client(base_url=settings.groq_base_url, timeout=settings.llm_timeout_seconds,
                             headers={"Authorization": f"Bearer {settings.groq_api_key}"})
    return _http


def _get(block: Any, key: str, default: Any = None) -> Any:
    """Blocks are dicts when the app builds them and objects when they come back from a response."""
    return block.get(key, default) if isinstance(block, dict) else getattr(block, key, default)


def _system_text(system: Any) -> str:
    if isinstance(system, str):
        return system
    return "\n\n".join(_get(b, "text", "") for b in (system or []) if _get(b, "text"))


def to_openai_messages(system: Any, messages: list[dict]) -> list[dict]:
    out: list[dict] = []
    sys_text = _system_text(system)
    if sys_text:
        out.append({"role": "system", "content": sys_text})
    for m in messages:
        role, content = m["role"], m["content"]
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        if role == "assistant":
            texts, calls = [], []
            for b in content:
                kind = _get(b, "type")
                if kind == "text":
                    texts.append(_get(b, "text", ""))
                elif kind == "tool_use":
                    calls.append({"id": _get(b, "id"), "type": "function",
                                  "function": {"name": _get(b, "name"),
                                               "arguments": json.dumps(_get(b, "input") or {})}})
                # thinking blocks and anything else Claude-specific are dropped
            msg: dict[str, Any] = {"role": "assistant", "content": "".join(texts)}
            if calls:
                msg["tool_calls"] = calls
            out.append(msg)
            continue
        texts = []
        for b in content:
            kind = _get(b, "type")
            if kind == "tool_result":
                body = _get(b, "content", "")
                if not isinstance(body, str):
                    body = "".join(_get(x, "text", "") for x in body)
                if _get(b, "is_error"):
                    body = "ERROR: " + body
                out.append({"role": "tool", "tool_call_id": _get(b, "tool_use_id"), "content": body})
            elif kind == "text":
                texts.append(_get(b, "text", ""))
        if texts:
            out.append({"role": role, "content": "".join(texts)})
    return out


def to_openai_tools(tools: list[dict]) -> list[dict]:
    return [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                              "parameters": t["input_schema"]}} for t in tools]


def build_body(model: str, system: Any, messages: list[dict], tools: list[dict] | None, max_tokens: int,
               effort: str | None, output_schema: dict | None) -> dict:
    if output_schema:
        # JSON mode + the schema in the system prompt (portable across Groq models; json_schema is not).
        system = _system_text(system) + ("\n\nRespond with only a JSON object - no prose, no code fences - that "
                                          "conforms to this JSON schema:\n" + json.dumps(output_schema))
    body: dict[str, Any] = {"model": model, "messages": to_openai_messages(system, messages),
                            "max_completion_tokens": min(max_tokens, MAX_COMPLETION_TOKENS)}
    if tools:
        body["tools"] = to_openai_tools(tools)
        body["tool_choice"] = "auto"
    if output_schema:
        body["response_format"] = {"type": "json_object"}
    if model.startswith("openai/gpt-oss") and effort:
        body["reasoning_effort"] = {"xhigh": "high", "max": "high"}.get(effort, effort)
    elif model.startswith("qwen/"):
        body["reasoning_format"] = "hidden"     # keep chain-of-thought out of the customer-facing text
    return body


def to_anthropic_shape(data: dict, model: str) -> Any:
    choice = data["choices"][0]
    msg, finish = choice.get("message") or {}, choice.get("finish_reason")
    blocks: list[Any] = []
    text = _THINK.sub("", msg.get("content") or "").strip()
    if text:
        blocks.append(NS(type="text", text=text))
    for tc in msg.get("tool_calls") or []:
        args = tc.get("function", {}).get("arguments") or "{}"
        try:
            parsed = json.loads(args) if isinstance(args, str) else args
        except json.JSONDecodeError:
            parsed = {}
        blocks.append(NS(type="tool_use", id=tc.get("id"), name=tc["function"]["name"],
                         input=parsed if isinstance(parsed, dict) else {}))
    if any(b.type == "tool_use" for b in blocks):
        stop = "tool_use"
    else:
        stop = {"length": "max_tokens", "content_filter": "refusal"}.get(finish, "end_turn")
    u = data.get("usage") or {}
    usage = NS(input_tokens=u.get("prompt_tokens", 0), output_tokens=u.get("completion_tokens", 0),
               cache_read_input_tokens=0, cache_creation_input_tokens=0)
    return NS(content=blocks, stop_reason=stop, usage=usage, model=data.get("model") or model)


def _retry_after(r: httpx.Response) -> float:
    try:
        return float(r.headers.get("retry-after") or 0)
    except ValueError:
        return 0.0


def create(*, model: str, system: Any, messages: list[dict], tools: list[dict] | None = None,
           max_tokens: int = 4096, effort: str | None = None, output_schema: dict | None = None) -> Any:
    """One chat-completions request, returned in the Anthropic response shape the agent loop expects."""
    if not settings.groq_api_key:
        raise GroqAuthError("GROQ_API_KEY is not set.")
    body = build_body(model, system, messages, tools, max_tokens, effort, output_schema)
    for attempt in (1, 2):
        try:
            r = client().post("/chat/completions", json=body)
        except httpx.TimeoutException as e:
            raise GroqError(f"timeout after {settings.llm_timeout_seconds}s") from e
        except httpx.HTTPError as e:
            raise GroqError(f"connection error: {e}") from e
        if attempt == 1 and r.status_code == 429:
            # Free-tier per-minute limits: wait out a short Retry-After once rather than failing the turn.
            wait = _retry_after(r)
            if 0 < wait <= 8:
                time.sleep(wait)
                continue
        if attempt == 1 and r.status_code == 400 and "tool_use_failed" in r.text:
            # The model emitted a malformed tool call (e.g. a garbled tool name). Sampling again usually fixes it.
            continue
        break
    if r.status_code in (401, 403):
        raise GroqAuthError(f"HTTP {r.status_code}: {r.text[:200]}")
    if r.status_code >= 400:
        try:
            err = r.json().get("error", {})
            detail = f"{err.get('code') or err.get('type') or ''} {err.get('message') or ''}".strip()
        except ValueError:
            detail = r.text[:200]
        if r.status_code == 429:
            raise GroqRateLimited(f"HTTP 429: {detail[:300]}", _retry_after(r))
        raise GroqError(f"HTTP {r.status_code}: {detail[:300]}")
    return to_anthropic_shape(r.json(), model)


def list_models() -> list[str]:
    r = client().get("/models")
    r.raise_for_status()
    return sorted(m["id"] for m in r.json().get("data", []))
