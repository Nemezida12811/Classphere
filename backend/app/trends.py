"""Trend analysis of measurement history: turns days of readings into a compact, numeric summary.

The summary is what the local LLM sees (a small model cannot reason over thousands of raw points, and a
long prompt is slow on CPU). It is also returned as-is by GET /api/comfort/{id}/insights.

Everything here is deterministic: the LLM only explains and prioritises facts computed in this module."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from .comfort import IDEAL_RANGES
from .db import SensorReading
from .history import FIELDS, get_history

try:  # IANA time zones (on Windows needs the `tzdata` package; falls back to UTC without it)
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore

# below this change per hour a metric is reported as "stable"
_STABLE_PER_HOUR = {"temperature": 0.3, "humidity": 1.5, "gas": 40, "light": 50, "sound": 2}
_MIN_TREND_MINUTES = 15  # shorter series -> trend "insufficient_data" (don't extrapolate noise to an hour)
_DIGITS = {"temperature": 1, "humidity": 1, "gas": 0, "light": 0, "sound": 0}


def _r(field: str, v: float | None) -> float | int | None:
    if v is None:
        return None
    d = _DIGITS.get(field, 1)
    return round(v, d) if d else int(math.floor(v + 0.5))


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _slope_per_hour(points: list[dict], field: str) -> float | None:
    """Least-squares slope (units per hour) of `field` over `points`."""
    if len(points) < 3:
        return None
    t0 = _parse(points[0]["timestamp"])
    xs = [(_parse(p["timestamp"]) - t0).total_seconds() / 3600 for p in points]
    ys = [float(p[field]) for p in points]
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx


def _direction(field: str, slope: float | None) -> str:
    if slope is None:
        return "insufficient_data"
    if abs(slope) < _STABLE_PER_HOUR[field]:
        return "stable"
    return "rising" if slope > 0 else "falling"


def _share_outside(points: list[dict], field: str) -> tuple[float, float]:
    """Share of time (0..1) below and above the ideal range."""
    if not points:
        return 0.0, 0.0
    lo, hi = IDEAL_RANGES[field]
    low = sum(1 for p in points if p[field] < lo)
    high = sum(1 for p in points if p[field] > hi)
    return low / len(points), high / len(points)


def _tz(name: str | None):
    if name and ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    return timezone.utc


def _hourly_profile(points: list[dict], field: str, tz) -> dict[int, float]:
    """Average value per local hour of day (only hours that have data)."""
    sums: dict[int, list[float]] = {}
    for p in points:
        h = _parse(p["timestamp"]).astimezone(tz).hour
        sums.setdefault(h, []).append(float(p[field]))
    return {h: sum(v) / len(v) for h, v in sums.items()}


def _hours_outside(profile: dict[int, float], field: str) -> list[int]:
    lo, hi = IDEAL_RANGES[field]
    return sorted(h for h, v in profile.items() if v < lo or v > hi)


def _ranges(hours: list[int]) -> list[str]:
    """[8, 9, 10, 14] -> ["08:00-11:00", "14:00-15:00"]"""
    out, start, prev = [], None, None
    for h in hours + [None]:
        if start is None:
            start = prev = h
        elif h is not None and h == prev + 1:
            prev = h
        else:
            out.append(f"{start:02d}:00-{(prev + 1) % 24:02d}:00")
            start = prev = h
    return [r for r in out if "None" not in r]


def _recent_points(db: Session, device_id: str, now: datetime, hours: float = 3) -> list[dict]:
    """Last `hours` of readings in ~5 min buckets, starting at the first actual reading (so a freshly started
    device is not squashed into one bucket). Empty when the data covers less than _MIN_TREND_MINUTES."""
    window_start = (now - timedelta(hours=hours)).replace(tzinfo=None)
    first = db.query(func.min(SensorReading.timestamp)).filter(
        SensorReading.device_id == device_id, SensorReading.timestamp >= window_start).scalar()
    if first is None:
        return []
    start = first.replace(tzinfo=timezone.utc)
    if (now - start) < timedelta(minutes=_MIN_TREND_MINUTES):
        return []
    return get_history(db, device_id, start, now, max_points=int(hours * 12))["points"]


def analyze(db: Session, device_id: str, now: datetime | None = None, tz_name: str | None = None) -> dict | None:
    """Trend summary for a device, or None when there is no data at all.

    - `recent`: last 3 h — direction and rate of change per metric
    - `day`:    last 24 h — avg/min/max, share of time outside the comfortable range, comfort index
    - `week`:   last 7 days — average and the local hours of day when a metric is usually out of range
    """
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    day = get_history(db, device_id, now - timedelta(hours=24), now, max_points=96)  # ~15 min buckets
    if not day["count"]:
        return None
    week = get_history(db, device_id, now - timedelta(days=7), now, max_points=168)  # ~1 h buckets
    tz = _tz(tz_name)

    pts = day["points"]
    last = pts[-1]
    recent_pts = _recent_points(db, device_id, now)

    metrics: dict[str, dict] = {}
    for f in FIELDS:
        slope = _slope_per_hour(recent_pts, f)
        low, high = _share_outside(pts, f)
        prof = _hourly_profile(week["points"], f, tz)
        metric = {
            "current": _r(f, last[f]),
            "unit": day["units"].get(f),
            "idealRange": list(IDEAL_RANGES[f]),
            "trend3h": _direction(f, slope),
            "changePerHour": _r(f, slope) if slope is not None else None,
            "day": {**day["stats"][f], "timeBelowRangePct": round(low * 100), "timeAboveRangePct": round(high * 100)},
            "weekAvg": week["stats"].get(f, {}).get("avg"),
            "usuallyOutOfRangeAt": _ranges(_hours_outside(prof, f)) if len(prof) >= 6 else [],
        }
        if prof and len(prof) >= 6:
            peak = max(prof, key=prof.get)
            metric["weekPeakHour"] = f"{peak:02d}:00"
        metrics[f] = metric

    comfort_vals = [p["comfortIndex"] for p in pts]
    comfort_slope = _slope_per_hour(recent_pts, "comfortIndex") if recent_pts else None
    week_comfort = [p["comfortIndex"] for p in week["points"]]
    return {
        "deviceId": device_id,
        "generatedAt": now.isoformat().replace("+00:00", "Z"),
        "timezone": getattr(tz, "key", "UTC"),
        "localTime": now.astimezone(tz).strftime("%A %H:%M"),
        "lastReadingAt": last["timestamp"],
        "readings24h": day["count"],
        "comfort": {
            "current": last["comfortIndex"],
            "avg24h": round(sum(comfort_vals) / len(comfort_vals)),
            "min24h": min(comfort_vals),
            "avg7d": round(sum(week_comfort) / len(week_comfort)) if week_comfort else None,
            "trend3h": "insufficient_data" if comfort_slope is None else
            "stable" if abs(comfort_slope) < 2 else "improving" if comfort_slope > 0 else "worsening",
        },
        "metrics": metrics,
    }
