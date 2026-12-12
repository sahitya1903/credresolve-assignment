"""Background scheduler (no external cron needed).

Every SCHEDULER_INTERVAL_SECONDS:
  * execute due follow-ups / callbacks / reminders and plan first touches for new leads;
  * at DAILY_REPORT_HOUR local time (once per day) generate and deliver the management report.
In a multi-instance deployment this moves to a single worker (or a cron job hitting
POST /api/admin/run_followups and /api/reports/generate) - the functions are idempotent per row.
"""
from __future__ import annotations

import threading
import time

from . import clock, db, followup, reporting
from .config import settings

_state = {"running": False, "last_tick": None, "last_result": None, "ticks": 0}


def tick() -> dict:
    result = {"followups": followup.run_due()}
    local = clock.local_now()
    today = f"{local:%Y-%m-%d}"
    if local.hour >= settings.daily_report_hour and db.kv_get("last_daily_report") != today:
        result["report"] = reporting.generate_daily_report(24)
        db.kv_set("last_daily_report", today)
    _state.update(last_tick=clock.now_iso(), last_result={k: (len(v) if isinstance(v, list) else v)
                                                          for k, v in result.items()})
    _state["ticks"] += 1
    return result


def _loop() -> None:
    while _state["running"]:
        try:
            tick()
        except Exception as e:  # keep the loop alive
            db.log_event(None, "scheduler_error", {"error": f"{type(e).__name__}: {e}"})
        time.sleep(settings.scheduler_interval_seconds)


def start() -> None:
    if _state["running"] or not settings.scheduler_enabled:
        return
    _state["running"] = True
    threading.Thread(target=_loop, daemon=True, name="scheduler").start()


def status() -> dict:
    return {**_state, "interval_seconds": settings.scheduler_interval_seconds, "enabled": settings.scheduler_enabled,
            "daily_report_hour_local": settings.daily_report_hour}
