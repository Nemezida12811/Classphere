"""Measurement history: time-range queries with downsampling for charts, and retention cleanup.

Downsampling is done in SQL (GROUP BY time bucket), so even months of readings at a few-second
interval are reduced to at most `max_points` rows before they reach Python. Works on SQLite and PostgreSQL."""
import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import Integer, cast, func
from sqlalchemy.orm import Session

from .comfort import calculate_manual_comfort
from .config import settings
from .db import SensorReading, SessionLocal
from .errors import iso
from .repositories import UNIT_DEFAULTS, SensorReadings

log = logging.getLogger("history")

FIELDS = ("temperature", "humidity", "gas", "light", "sound")
_DIGITS = {"temperature": 1, "humidity": 1, "gas": 0, "light": 1, "sound": 0}
_COLS = [getattr(SensorReading, f) for f in FIELDS]


def _round(field: str, value: float) -> float | int:
    digits = _DIGITS[field]
    return round(value, digits) if digits else int(math.floor(value + 0.5))


def _naive_utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def _point(ts: datetime, values: dict) -> dict:
    return {
        "timestamp": iso(ts),
        **{f: _round(f, values[f]) for f in FIELDS},
        "comfortIndex": calculate_manual_comfort(values),
    }


def _bucket_expr(db: Session, start: datetime, bucket: int):
    """Integer index of the `bucket`-second interval a reading falls into (0 = first interval)."""
    start_epoch = int(start.replace(tzinfo=timezone.utc).timestamp())
    if db.get_bind().dialect.name == "sqlite":
        epoch = cast(func.strftime("%s", SensorReading.timestamp), Integer)  # whole seconds
    else:  # PostgreSQL
        epoch = cast(func.floor(func.extract("epoch", SensorReading.timestamp)), Integer)
    return (epoch - start_epoch) // bucket  # floor division (SQLAlchemy 2.0 `/` is true division)


def get_history(db: Session, device_id: str, start: datetime, end: datetime, max_points: int) -> dict:
    start, end = _naive_utc(start), _naive_utc(end)
    in_range = (
        SensorReading.device_id == device_id,
        SensorReading.timestamp >= start,
        SensorReading.timestamp <= end,
    )

    agg = db.query(
        func.count(SensorReading.id),
        *[func.min(c) for c in _COLS], *[func.max(c) for c in _COLS], *[func.avg(c) for c in _COLS],
    ).filter(*in_range).one()
    count = agg[0] or 0
    n = len(FIELDS)
    stats = {} if not count else {
        f: {"min": _round(f, agg[1 + i]), "max": _round(f, agg[1 + n + i]), "avg": _round(f, agg[1 + 2 * n + i])}
        for i, f in enumerate(FIELDS)
    }

    bucket = 0
    if count == 0:
        points = []
    elif count <= max_points:
        rows = db.query(SensorReading.timestamp, *_COLS).filter(*in_range) \
            .order_by(SensorReading.timestamp, SensorReading.id).all()
        points = [_point(r[0], dict(zip(FIELDS, r[1:]))) for r in rows]
    else:
        bucket = max(1, math.ceil((end - start).total_seconds() / max_points))
        b = _bucket_expr(db, start, bucket).label("b")
        rows = db.query(b, *[func.avg(c) for c in _COLS]).filter(*in_range).group_by(b).order_by(b).all()
        # timestamp of an averaged point = middle of its interval
        points = [_point(start + timedelta(seconds=int(r[0]) * bucket + bucket / 2), dict(zip(FIELDS, r[1:])))
                  for r in rows]

    latest = SensorReadings.find_latest(db, device_id)
    return {
        "deviceId": device_id,
        "from": iso(start),
        "to": iso(end),
        "count": count,              # raw readings in the period
        "bucketSeconds": bucket,     # 0 = points are raw readings, otherwise averaged per interval
        "units": latest["units"] if latest else dict(UNIT_DEFAULTS),
        "stats": stats,
        "points": points,
    }


def purge_expired(session_factory=SessionLocal) -> int:
    days = settings.HISTORY_RETENTION_DAYS
    if days <= 0:
        return 0
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    with session_factory() as db:
        deleted = SensorReadings.purge_older_than(db, cutoff)
    if deleted:
        log.info("🧹 Deleted %s readings older than %s days", deleted, days)
    return deleted


async def retention_loop(interval_seconds: float = 3600) -> None:
    """Background task: apply HISTORY_RETENTION_DAYS at startup and then every hour."""
    while True:
        try:
            await asyncio.to_thread(purge_expired)
        except Exception:
            log.exception("history cleanup failed")
        await asyncio.sleep(interval_seconds)
