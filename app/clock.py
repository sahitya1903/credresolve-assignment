"""Application clock.

All business logic reads time from here instead of datetime.now(). This gives us:
  * one place that knows the business timezone (IST by default) for quiet hours / reports;
  * a demo-only "time travel" offset, so an evaluator can fast-forward 2 days and watch the
    autonomous follow-up engine act without waiting in real time.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .config import settings

_offset = timedelta(0)
LOCAL_TZ = timezone(timedelta(minutes=settings.tz_offset_minutes))


def now() -> datetime:
    """Current UTC time (+ demo offset)."""
    return datetime.now(timezone.utc) + _offset


def now_iso() -> str:
    return now().isoformat(timespec="seconds")


def local_now() -> datetime:
    return now().astimezone(LOCAL_TZ)


def to_local(ts: str | datetime) -> datetime:
    dt = parse(ts) if isinstance(ts, str) else ts
    return dt.astimezone(LOCAL_TZ)


def parse(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def advance(hours: float) -> timedelta:
    global _offset
    _offset += timedelta(hours=hours)
    return _offset


def reset() -> None:
    global _offset
    _offset = timedelta(0)


def offset_hours() -> float:
    return _offset.total_seconds() / 3600
