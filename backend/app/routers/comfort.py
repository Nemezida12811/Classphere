from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from .. import comfort, history
from ..db import get_db
from ..errors import EntityNotFoundException, iso, ok
from ..repositories import SensorReadings

# Public (the frontend may call it without a token). `{device_id}` is the device/room id.
router = APIRouter(prefix="/api/comfort", tags=["Comfort (frontend API)"])


@router.get("/{device_id}")
def get_comfort_level(device_id: str, db: Session = Depends(get_db)):
    latest = SensorReadings.find_latest(db, device_id)
    if not latest:
        raise EntityNotFoundException("No sensor data found")
    return ok({
        "audienceId": device_id,
        "comfortPercentage": comfort.calculate_manual_comfort(latest),
        "timestamp": iso(latest["timestamp"]),
    })


@router.get("/{device_id}/recommendations")
def get_recommendations(device_id: str, db: Session = Depends(get_db)):
    latest = SensorReadings.find_latest(db, device_id)
    if not latest:
        raise EntityNotFoundException("No recommendations found")
    return ok({
        "audienceId": device_id,
        "recommendations": comfort.generate_tips(latest),
        "generatedAt": iso(datetime.now(timezone.utc)),
    })


@router.get("/{device_id}/sensors")
def get_sensor_data(
    device_id: str,
    location_id: str | None = Query(None, alias="locationId",
                                    description="Location id (access code) whose name/hidden flag to return"),
    db: Session = Depends(get_db),
):
    loc_pk = None
    if location_id:
        from .frontend_locations import find_location
        loc = find_location(db, location_id)
        if not loc:
            raise EntityNotFoundException("Location not found")
        loc_pk = loc.id
    latest = SensorReadings.find_latest(db, device_id, loc_pk)
    if not latest:
        raise EntityNotFoundException("No sensor data found for this device")
    return ok({
        "deviceId": device_id,
        "name": latest["name"],
        "hidden": latest["hidden"],
        "latestReading": {k: latest[k] for k in ("temperature", "humidity", "gas", "light", "sound", "units")},
        "timestamp": iso(latest["timestamp"]),
    })


def _parse_dt(value: str | None, name: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, f"Invalid '{name}' date, expected ISO-8601")
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@router.get("/{device_id}/history")
def get_sensor_history(
    device_id: str,
    hours: float = Query(24, gt=0, le=24 * 90, description="Last N hours (ignored if `start` is given)"),
    points: int = Query(200, ge=10, le=1000, description="Max points; longer series are averaged per interval"),
    start: str | None = Query(None, description="ISO-8601 period start"),
    end: str | None = Query(None, description="ISO-8601 period end (default: now)"),
    db: Session = Depends(get_db),
):
    """Measurement history of a device for charts: points (with comfortIndex) + min/max/avg per metric."""
    end_dt = _parse_dt(end, "end") or datetime.now(timezone.utc)
    start_dt = _parse_dt(start, "start") or end_dt - timedelta(hours=hours)
    if start_dt >= end_dt:
        raise HTTPException(400, "'start' must be before 'end'")
    return ok(history.get_history(db, device_id, start_dt, end_dt, points))
