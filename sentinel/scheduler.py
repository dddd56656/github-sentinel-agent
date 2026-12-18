"""Simple interval / daily-UTC scheduler and one-shot execution runner."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable


def parse_hhmm(value: str) -> tuple[int, int]:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid UTC time format {value!r}; expected HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"UTC time out of range: {value!r}")
    return hour, minute


def next_daily_utc_delay(daily_utc: str, now: datetime | None = None) -> float:
    """Seconds until the next occurrence of HH:MM UTC."""
    hour, minute = parse_hhmm(daily_utc)
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    target = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= current:
        target += timedelta(days=1)
    return max(0.0, (target - current).total_seconds())


def run_scheduled(
    job: Callable[[int], Any],
    *,
    mode: str = "once",
    interval_seconds: int = 3600,
    daily_utc: str = "01:00",
    max_runs: int | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    now_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    on_tick: Callable[[str], None] | None = None,
) -> list[Any]:
    """Execute job once, on a fixed interval, or daily at HH:MM UTC."""
    results: list[Any] = []
    mode_lc = mode.lower().strip()
    if mode_lc not in {"once", "interval", "daily_utc"}:
        raise ValueError(f"Unsupported schedule mode: {mode!r}")

    effective_max = 1 if mode_lc == "once" else max_runs
    run_idx = 0

    try:
        while True:
            run_idx += 1
            results.append(job(run_idx))
            if effective_max is not None and run_idx >= effective_max:
                break

            if mode_lc == "interval":
                delay = max(0.0, float(interval_seconds))
                if on_tick:
                    on_tick(f"Sleeping {int(delay)}s before next interval run...")
                sleep_fn(delay)
            elif mode_lc == "daily_utc":
                delay = next_daily_utc_delay(daily_utc, now=now_fn())
                if on_tick:
                    on_tick(f"Sleeping {int(delay)}s until next daily UTC slot ({daily_utc} UTC)...")
                sleep_fn(delay)
    except KeyboardInterrupt:
        if on_tick:
            on_tick("Scheduler interrupted by user; exiting cleanly.")

    return results
