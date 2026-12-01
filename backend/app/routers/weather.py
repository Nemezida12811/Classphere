"""Weather search (exact address/school geocoding, reverse geocoding) and per-location outdoor weather endpoints."""
import threading
import time
from collections import deque

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.config import settings
from app.db import User, get_db
from app.errors import EntityNotFoundException, ok
from app.routers.frontend_locations import find_location
from app.security import get_current_user
from app.weather import geocode_places, get_weather_for_location, reverse_geocode

router = APIRouter(tags=["Weather"])

_RATE_LIMIT_WINDOW_SECONDS = 60.0
_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_BUCKETS: dict[int, deque[float]] = {}


def _enforce_geocode_rate_limit(user: User = Depends(get_current_user)) -> User:
    """Require authentication and limit per-user geocoding calls to protect external OSM APIs."""
    limit = max(1, int(settings.WEATHER_SEARCH_RATE_LIMIT_PER_MINUTE))
    now = time.monotonic()
    with _RATE_LIMIT_LOCK:
        bucket = _RATE_LIMIT_BUCKETS.get(user.id)
        if bucket is None:
            bucket = deque()
            _RATE_LIMIT_BUCKETS[user.id] = bucket
        while bucket and (now - bucket[0]) >= _RATE_LIMIT_WINDOW_SECONDS:
            bucket.popleft()
        if len(bucket) >= limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many location search requests. Please wait a moment and try again.",
            )
        bucket.append(now)
    return user


@router.get("/api/weather/search")
def search_places(
    q: str = Query(..., min_length=2, max_length=150, description="School name, street address, district, or city"),
    limit: int = Query(5, ge=1, le=10),
    _user: User = Depends(_enforce_geocode_rate_limit),
):
    """Search schools, buildings, street addresses, districts, and cities for binding outdoor weather."""
    return ok({"results": geocode_places(q, limit=limit, autocomplete=True)})


@router.get("/api/weather/reverse")
def reverse_lookup(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    _user: User = Depends(_enforce_geocode_rate_limit),
):
    """Resolve exact GPS/map coordinates into a readable school/street address."""
    return ok(reverse_geocode(lat, lon))


@router.get("/api/locations/{location_id}/weather")
def get_location_weather(
    location_id: str,
    refresh: bool = Query(False, description="Force a fresh weather fetch (subject to cooldown)"),
    db: Session = Depends(get_db),
):
    """Return current outdoor weather for a location (public, matching GET /api/locations/{id})."""
    loc = find_location(db, location_id)
    if not loc:
        raise EntityNotFoundException("Location not found")
    weather = get_weather_for_location(db, loc, force_refresh=refresh, respect_cooldown=refresh)
    return ok({
        "locationId": loc.public_id,
        "address": loc.address,
        "latitude": loc.latitude,
        "longitude": loc.longitude,
        "timezone": loc.timezone,
        "configured": loc.latitude is not None and loc.longitude is not None,
        "weather": weather,
    })
