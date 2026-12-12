"""Failure injection - lets an evaluator simulate outages live from the dashboard.

Switches (stored in the kv table so they survive restarts and apply to every worker):
  llm          : off | primary | all   - primary model down (fallback model takes over) / every model down (degraded mode)
  booking_api  : off | on              - site-survey calendar API returns 503
  payment_api  : off | on              - payment-link gateway times out
  crm_sync     : off | on              - external CRM webhook fails (we queue and retry)
  llm_latency_ms : extra artificial latency added to every LLM call
"""
from __future__ import annotations

from . import db

SWITCHES = {"llm": "off", "booking_api": "off", "payment_api": "off", "crm_sync": "off", "llm_latency_ms": "0"}


class ExternalAPIError(Exception):
    """Raised by a simulated external integration."""


def get(name: str) -> str:
    return db.kv_get(f"fail.{name}", SWITCHES.get(name, "off")) or "off"


def set_(name: str, value: str) -> None:
    if name not in SWITCHES:
        raise KeyError(name)
    db.kv_set(f"fail.{name}", value)
    db.log_event(None, "failure_injection", {"switch": name, "value": value})


def all_() -> dict:
    return {k: get(k) for k in SWITCHES}


def check(name: str, message: str) -> None:
    if get(name) == "on":
        raise ExternalAPIError(message)
