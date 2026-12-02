"""Outdoor weather integration (exact-address/school geocoding + Open-Meteo forecast + DB cache).

No API keys are required:
  - Autocomplete geocoding: Photon first (built for typeahead), with rate-limited OpenStreetMap
    Nominatim fallback and Open-Meteo city fallback to respect OSM Nominatim Usage Policy.
  - Reverse geocoding: rate-limited OpenStreetMap Nominatim.
  - Weather forecast: Open-Meteo Forecast API using exact building coordinates, with per-location
    concurrency locking and manual refresh cooldown protection.
All network calls fail gracefully so sensor/comfort endpoints keep working offline.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Optional

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.db import Location, SessionLocal, WeatherSnapshot
from app.errors import iso

log = logging.getLogger("weather")

PHOTON_URL = "https://photon.komoot.io/api/"
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"
OPEN_METEO_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

MAX_ADDRESS_LENGTH = 200
_GEOCODE_CACHE_MAX_SIZE = 500
_GEOCODE_CACHE_TTL_SECONDS = 300.0
_GEOCODE_CACHE: OrderedDict[tuple[str, int, bool], tuple[float, list[dict]]] = OrderedDict()
_GEOCODE_CACHE_LOCK = threading.Lock()

_NOMINATIM_MIN_INTERVAL_SECONDS = 1.05  # OSM Nominatim policy: max 1 req/s
_NOMINATIM_LOCK = threading.Lock()
_NOMINATIM_LAST_CALL = 0.0

_LOCATION_LOCKS_GUARD = threading.Lock()
_LOCATION_LOCKS: dict[int, threading.Lock] = {}

WEATHER_UNITS = {
    "temperature": "°C",
    "humidity": "%",
    "windSpeed": "km/h",
    "precipitation": "mm",
    "cloudCover": "%",
}

_WMO_CONDITIONS: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Rime fog",
    51: "Light drizzle",
    53: "Drizzle",
    55: "Heavy drizzle",
    56: "Freezing drizzle",
    57: "Heavy freezing drizzle",
    61: "Light rain",
    63: "Rain",
    65: "Heavy rain",
    66: "Freezing rain",
    67: "Heavy freezing rain",
    71: "Light snow",
    73: "Snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Light rain showers",
    81: "Rain showers",
    82: "Heavy rain showers",
    85: "Snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with hail",
    99: "Severe thunderstorm with hail",
}

_RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
_SNOW_CODES = {71, 73, 75, 77, 85, 86}
_STORM_CODES = {95, 96, 99}


def describe_wmo_code(code: int) -> str:
    return _WMO_CONDITIONS.get(int(code), "Unknown")


def truncate_address(value: Optional[str], max_len: int = MAX_ADDRESS_LENGTH) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip(" ,") + "…"


def _join_unique(parts: list[Optional[str]]) -> str:
    seen: list[str] = []
    for raw in parts:
        part = (raw or "").strip()
        if not part:
            continue
        if any(part.lower() == existing.lower() for existing in seen):
            continue
        seen.append(part)
    return ", ".join(seen)


def _get_location_lock(location_id: int) -> threading.Lock:
    with _LOCATION_LOCKS_GUARD:
        lock = _LOCATION_LOCKS.get(location_id)
        if lock is None:
            lock = threading.Lock()
            _LOCATION_LOCKS[location_id] = lock
        return lock


def _nominatim_throttle() -> None:
    """Enforce OSM Nominatim's 1 request/second policy across concurrent requests."""
    global _NOMINATIM_LAST_CALL
    with _NOMINATIM_LOCK:
        now = time.monotonic()
        wait = _NOMINATIM_MIN_INTERVAL_SECONDS - (now - _NOMINATIM_LAST_CALL)
        if wait > 0:
            time.sleep(wait)
        _NOMINATIM_LAST_CALL = time.monotonic()


def _cache_get(key: tuple[str, int, bool]) -> Optional[list[dict]]:
    now_mono = time.monotonic()
    with _GEOCODE_CACHE_LOCK:
        entry = _GEOCODE_CACHE.get(key)
        if entry is None:
            return None
        ts, places = entry
        if (now_mono - ts) >= _GEOCODE_CACHE_TTL_SECONDS:
            _GEOCODE_CACHE.pop(key, None)
            return None
        _GEOCODE_CACHE.move_to_end(key)
        return places


def _cache_set(key: tuple[str, int, bool], places: list[dict]) -> None:
    now_mono = time.monotonic()
    with _GEOCODE_CACHE_LOCK:
        # Evict expired entries from the oldest end first
        while _GEOCODE_CACHE:
            oldest_key, (oldest_ts, _) = next(iter(_GEOCODE_CACHE.items()))
            if (now_mono - oldest_ts) >= _GEOCODE_CACHE_TTL_SECONDS:
                _GEOCODE_CACHE.pop(oldest_key, None)
            else:
                break
        _GEOCODE_CACHE[key] = (now_mono, places)
        _GEOCODE_CACHE.move_to_end(key)
        while len(_GEOCODE_CACHE) > _GEOCODE_CACHE_MAX_SIZE:
            _GEOCODE_CACHE.popitem(last=False)


def _format_open_meteo_place(item: dict) -> dict:
    name = (item.get("name") or "").strip()
    admin1 = (item.get("admin1") or "").strip() or None
    country = (item.get("country") or "").strip() or None
    label = truncate_address(_join_unique([name, admin1, country])) or name
    return {
        "name": name,
        "street": None,
        "district": None,
        "city": name,
        "admin1": admin1,
        "country": country,
        "countryCode": item.get("country_code"),
        "category": "city",
        "label": label,
        "latitude": round(float(item["latitude"]), 6),
        "longitude": round(float(item["longitude"]), 6),
        "timezone": item.get("timezone"),
    }


def _format_photon_place(feature: dict) -> Optional[dict]:
    props = feature.get("properties") or {}
    coords = (feature.get("geometry") or {}).get("coordinates") or []
    if len(coords) < 2:
        return None
    lon, lat = float(coords[0]), float(coords[1])

    street = (props.get("street") or "").strip()
    house = (props.get("housenumber") or "").strip()
    street_line = f"{street} {house}".strip() if street else house
    name = (props.get("name") or "").strip()
    district = (props.get("district") or props.get("suburb") or "").strip() or None
    city = (props.get("city") or props.get("town") or props.get("village") or "").strip() or None
    state = (props.get("state") or "").strip() or None
    country = (props.get("country") or "").strip() or None

    primary = name or street_line or district or city or "Unknown location"
    raw_label = _join_unique([
        name,
        street_line if street_line and street_line.lower() != primary.lower() else None,
        district,
        city,
        country,
    ]) or primary
    osm_val = (props.get("osm_value") or props.get("type") or "").replace("_", " ").strip()
    return {
        "name": primary,
        "street": street_line or None,
        "district": district,
        "city": city,
        "admin1": state,
        "country": country,
        "countryCode": (props.get("countrycode") or "").upper() or None,
        "category": osm_val or None,
        "label": truncate_address(raw_label) or primary[:MAX_ADDRESS_LENGTH],
        "latitude": round(lat, 6),
        "longitude": round(lon, 6),
        "timezone": None,
    }


def _format_nominatim_place(item: dict) -> Optional[dict]:
    if "lat" not in item or "lon" not in item:
        return None
    addr = item.get("address") or {}
    road = (addr.get("road") or addr.get("pedestrian") or addr.get("footway") or "").strip()
    house = (addr.get("house_number") or "").strip()
    street_line = f"{road} {house}".strip() if road else house

    name = (
        item.get("name")
        or addr.get("amenity")
        or addr.get("university")
        or addr.get("school")
        or addr.get("college")
        or addr.get("building")
        or ""
    ).strip()
    district = (addr.get("suburb") or addr.get("city_district") or addr.get("quarter") or "").strip() or None
    city = (addr.get("city") or addr.get("town") or addr.get("village") or addr.get("municipality") or "").strip() or None
    state = (addr.get("state") or addr.get("region") or "").strip() or None
    country = (addr.get("country") or "").strip() or None

    primary = name or street_line or district or city or (item.get("display_name") or "").split(",")[0].strip()
    raw_label = _join_unique([
        name,
        street_line if street_line and street_line.lower() != primary.lower() else None,
        district,
        city,
        country,
    ]) or item.get("display_name") or primary
    category = (item.get("type") or item.get("category") or "").replace("_", " ").strip()
    if category == "yes":
        category = (item.get("category") or "building").replace("_", " ").strip()

    return {
        "name": primary,
        "street": street_line or None,
        "district": district,
        "city": city,
        "admin1": state,
        "country": country,
        "countryCode": (addr.get("country_code") or "").upper() or None,
        "category": category or None,
        "label": truncate_address(raw_label) or primary[:MAX_ADDRESS_LENGTH],
        "latitude": round(float(item["lat"]), 6),
        "longitude": round(float(item["lon"]), 6),
        "timezone": None,
    }


def _query_photon(query: str, limit: int) -> list[dict]:
    resp = httpx.get(
        PHOTON_URL,
        params={"q": query, "limit": limit},
        headers={"User-Agent": settings.GEOCODING_USER_AGENT},
        timeout=settings.WEATHER_HTTP_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    features = resp.json().get("features") or []
    places = []
    for feat in features:
        formatted = _format_photon_place(feat)
        if formatted:
            places.append(formatted)
    return places


def _query_nominatim(query: str, limit: int) -> list[dict]:
    _nominatim_throttle()
    resp = httpx.get(
        NOMINATIM_SEARCH_URL,
        params={"q": query, "format": "jsonv2", "addressdetails": 1, "limit": limit},
        headers={"User-Agent": settings.GEOCODING_USER_AGENT},
        timeout=settings.WEATHER_HTTP_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    items = resp.json()
    if not isinstance(items, list):
        return []
    places = []
    for item in items:
        formatted = _format_nominatim_place(item)
        if formatted:
            places.append(formatted)
    return places


def _query_open_meteo_geocoding(query: str, limit: int) -> list[dict]:
    resp = httpx.get(
        OPEN_METEO_GEOCODING_URL,
        params={"name": query, "count": limit, "language": "en", "format": "json"},
        timeout=settings.WEATHER_HTTP_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    results = resp.json().get("results") or []
    return [_format_open_meteo_place(item) for item in results if "latitude" in item and "longitude" in item]


def _merge_unique_places(batches: list[list[dict]], limit: int) -> list[dict]:
    """Deduplicate places across geocoding providers when they represent the same spot/label."""
    merged: list[dict] = []
    for batch in batches:
        for place in batch:
            is_dup = False
            for existing in merged:
                same_label = existing["label"].lower() == place["label"].lower()
                near = (
                    abs(existing["latitude"] - place["latitude"]) < 0.0005
                    and abs(existing["longitude"] - place["longitude"]) < 0.0005
                    and existing["name"].lower() == place["name"].lower()
                )
                if same_label or near:
                    is_dup = True
                    break
            if not is_dup:
                merged.append(place)
                if len(merged) >= limit:
                    return merged
    return merged


def geocode_places(query: str, limit: int = 5, autocomplete: bool = True) -> list[dict]:
    """Search schools, universities, street addresses, districts, and cities.

    In `autocomplete=True` mode (typeahead search), Photon is queried first and Nominatim is only
    consulted as a rate-limited fallback when Photon returns no matches — complying with OSM
    Nominatim Usage Policy. In `autocomplete=False` mode (explicit form submit), Nominatim + Photon
    are combined for maximum accuracy.
    """
    q = (query or "").strip()
    if len(q) < 2 or not settings.WEATHER_ENABLED:
        return []
    limit = max(1, min(int(limit), 10))
    cache_key = (q.lower(), limit, bool(autocomplete))
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    batches: list[list[dict]] = []

    if autocomplete:
        # Photon is purpose-built for fast live typeahead search.
        try:
            batches.append(_query_photon(q, limit))
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("Photon geocoding failed for %r: %s", q, exc)

        # Fallback to rate-limited Nominatim only when Photon found nothing.
        if not any(batches):
            try:
                batches.append(_query_nominatim(q, limit))
            except (httpx.HTTPError, ValueError, KeyError) as exc:
                log.warning("Nominatim geocoding failed for %r: %s", q, exc)
    else:
        # Explicit user submission: prioritize Nominatim exact institution/street match, then Photon.
        try:
            batches.append(_query_nominatim(q, limit))
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("Nominatim geocoding failed for %r: %s", q, exc)
        try:
            batches.append(_query_photon(q, limit))
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("Photon geocoding failed for %r: %s", q, exc)

    places = _merge_unique_places(batches, limit)

    # Final fallback to Open-Meteo city geocoding (and comma-separated city tail if needed).
    if not places:
        try:
            places = _query_open_meteo_geocoding(q, limit)
            if not places and "," in q:
                for part in reversed([p.strip() for p in q.split(",") if len(p.strip()) >= 2]):
                    places = _query_open_meteo_geocoding(part, limit)
                    if places:
                        break
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("Open-Meteo geocoding failed for %r: %s", q, exc)

    if places:
        _cache_set(cache_key, places)
    return places


def reverse_geocode(latitude: float, longitude: float) -> dict:
    """Resolve coordinates into a human-readable school/street/city label via rate-limited Nominatim."""
    lat = round(float(latitude), 6)
    lon = round(float(longitude), 6)
    fallback_label = f"{lat:.4f}, {lon:.4f}"
    if not settings.WEATHER_ENABLED:
        return {"label": fallback_label, "latitude": lat, "longitude": lon, "timezone": None}
    try:
        _nominatim_throttle()
        resp = httpx.get(
            NOMINATIM_REVERSE_URL,
            params={"lat": lat, "lon": lon, "format": "jsonv2", "addressdetails": 1},
            headers={"User-Agent": settings.GEOCODING_USER_AGENT},
            timeout=settings.WEATHER_HTTP_TIMEOUT_SECONDS,
        )
        resp.raise_for_status()
        formatted = _format_nominatim_place(resp.json())
        if formatted:
            return formatted
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        log.warning("Reverse geocoding failed for (%s, %s): %s", lat, lon, exc)
    return {"label": fallback_label, "latitude": lat, "longitude": lon, "timezone": None}


def resolve_location_coordinates(address: str) -> Optional[dict]:
    """Resolve the best matching place for an explicitly submitted school/street/city string."""
    places = geocode_places(address, limit=1, autocomplete=False)
    return places[0] if places else None


def fetch_current_weather(latitude: float, longitude: float) -> dict:
    """Fetch current outdoor weather conditions from Open-Meteo Forecast API."""
    resp = httpx.get(
        FORECAST_URL,
        params={
            "latitude": latitude,
            "longitude": longitude,
            "current": (
                "temperature_2m,relative_humidity_2m,apparent_temperature,"
                "is_day,precipitation,rain,weather_code,cloud_cover,wind_speed_10m"
            ),
            "timezone": "auto",
        },
        timeout=settings.WEATHER_HTTP_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    payload = resp.json()
    current = payload.get("current") or {}
    if "temperature_2m" not in current or "relative_humidity_2m" not in current:
        raise ValueError("Open-Meteo response missing temperature_2m or relative_humidity_2m")

    code = int(current.get("weather_code", 0) or 0)
    apparent = current.get("apparent_temperature")
    return {
        "temperature": round(float(current["temperature_2m"]), 1),
        "apparent_temperature": round(float(apparent), 1) if apparent is not None else None,
        "humidity": round(float(current["relative_humidity_2m"]), 1),
        "precipitation": round(float(current.get("precipitation", 0.0) or 0.0), 2),
        "rain": round(float(current.get("rain", 0.0) or 0.0), 2),
        "cloud_cover": round(float(current.get("cloud_cover", 0.0) or 0.0), 1),
        "wind_speed": round(float(current.get("wind_speed_10m", 0.0) or 0.0), 1),
        "weather_code": code,
        "condition": describe_wmo_code(code),
        "is_day": bool(current.get("is_day", 1)),
        "timezone": payload.get("timezone"),
    }


def serialize_snapshot(snap: WeatherSnapshot, stale: bool = False) -> dict:
    code = int(snap.weather_code or 0)
    rain = float(snap.rain or 0.0)
    precip = float(snap.precipitation or 0.0)
    is_snowing = code in _SNOW_CODES
    is_raining = rain > 0.0 or (precip > 0.0 and not is_snowing) or code in _RAIN_CODES
    return {
        "temperature": round(float(snap.temperature), 1),
        "apparentTemperature": round(float(snap.apparent_temperature), 1)
        if snap.apparent_temperature is not None else None,
        "humidity": round(float(snap.humidity), 1),
        "precipitation": round(precip, 2),
        "rain": round(rain, 2),
        "cloudCover": round(float(snap.cloud_cover or 0.0), 1),
        "windSpeed": round(float(snap.wind_speed or 0.0), 1),
        "weatherCode": code,
        "condition": snap.condition or describe_wmo_code(code),
        "isDay": bool(snap.is_day),
        "isRaining": is_raining,
        "isSnowing": is_snowing,
        "isStorm": code in _STORM_CODES,
        "fetchedAt": iso(snap.fetched_at),
        "stale": stale,
        "units": WEATHER_UNITS,
    }


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_latest_snapshot(db: Session, location_id: int) -> Optional[WeatherSnapshot]:
    return (
        db.query(WeatherSnapshot)
        .filter(WeatherSnapshot.location_id == location_id)
        .order_by(WeatherSnapshot.fetched_at.desc(), WeatherSnapshot.id.desc())
        .first()
    )


def get_latest_cached_weather(db: Session, location_id: int) -> Optional[dict]:
    """Read-only DB lookup (no outbound HTTP). Used by list endpoints."""
    snap = get_latest_snapshot(db, location_id)
    if not snap:
        return None
    age = (_utc_now_naive() - snap.fetched_at).total_seconds()
    return serialize_snapshot(snap, stale=age > settings.WEATHER_CACHE_TTL_SECONDS)


def _prune_snapshots(db: Session, location_id: int, keep: int = 200) -> None:
    cutoff = (
        db.query(WeatherSnapshot.id)
        .filter(WeatherSnapshot.location_id == location_id)
        .order_by(WeatherSnapshot.id.desc())
        .offset(keep)
        .limit(1)
        .first()
    )
    if cutoff:
        db.query(WeatherSnapshot).filter(
            WeatherSnapshot.location_id == location_id,
            WeatherSnapshot.id <= cutoff[0],
        ).delete(synchronize_session=False)


def get_weather_for_location(
    db: Session,
    loc: Location,
    force_refresh: bool = False,
    respect_cooldown: bool = False,
) -> Optional[dict]:
    """Return current outdoor weather for `loc`, using DB cache and per-location single-flight locking.

    When `force_refresh=True` and `respect_cooldown=True`, snapshots newer than
    `WEATHER_REFRESH_COOLDOWN_SECONDS` are reused to prevent outbound API abuse.
    """
    if loc.latitude is None or loc.longitude is None:
        return None

    def _check_cache(snap: Optional[WeatherSnapshot], now_dt: datetime) -> Optional[dict]:
        if not snap:
            return None
        age = (now_dt - snap.fetched_at).total_seconds()
        if not force_refresh and age < settings.WEATHER_CACHE_TTL_SECONDS:
            return serialize_snapshot(snap, stale=False)
        if force_refresh and respect_cooldown and age < settings.WEATHER_REFRESH_COOLDOWN_SECONDS:
            return serialize_snapshot(snap, stale=False)
        return None

    # Fast lock-free path when cache already satisfies the request
    snap = get_latest_snapshot(db, loc.id)
    now = _utc_now_naive()
    hit = _check_cache(snap, now)
    if hit is not None:
        return hit

    if not settings.WEATHER_ENABLED:
        return serialize_snapshot(snap, stale=True) if snap else None

    # Per-location lock prevents duplicate Open-Meteo calls from parallel page requests
    with _get_location_lock(loc.id):
        db.expire_all()
        snap = get_latest_snapshot(db, loc.id)
        now = _utc_now_naive()
        hit = _check_cache(snap, now)
        if hit is not None:
            return hit

        try:
            fresh = fetch_current_weather(loc.latitude, loc.longitude)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            log.warning("Weather fetch failed for location %s (%s): %s", loc.id, loc.address, exc)
            return serialize_snapshot(snap, stale=True) if snap else None

        new_snap = WeatherSnapshot(
            location_id=loc.id,
            temperature=fresh["temperature"],
            apparent_temperature=fresh["apparent_temperature"],
            humidity=fresh["humidity"],
            precipitation=fresh["precipitation"],
            rain=fresh["rain"],
            cloud_cover=fresh["cloud_cover"],
            wind_speed=fresh["wind_speed"],
            weather_code=fresh["weather_code"],
            condition=fresh["condition"],
            is_day=fresh["is_day"],
            fetched_at=now,
        )
        db.add(new_snap)
        if not loc.timezone and fresh.get("timezone"):
            loc.timezone = fresh["timezone"]
        db.flush()
        _prune_snapshots(db, loc.id)
        db.commit()
        db.refresh(new_snap)
        return serialize_snapshot(new_snap, stale=False)


def refresh_all_locations(session_factory=SessionLocal) -> int:
    """Refresh weather snapshots for all locations with coordinates. Returns count refreshed."""
    if not settings.WEATHER_ENABLED:
        return 0
    refreshed = 0
    db = session_factory()
    try:
        locations = (
            db.query(Location)
            .filter(Location.latitude.isnot(None), Location.longitude.isnot(None))
            .all()
        )
        for loc in locations:
            result = get_weather_for_location(db, loc, force_refresh=False)
            if result and not result.get("stale"):
                refreshed += 1
    finally:
        db.close()
    return refreshed


class WeatherScheduler:
    """Periodically collects outdoor weather for all configured school locations."""

    def __init__(self, session_factory=SessionLocal):
        self._session_factory = session_factory
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._loop(), name="weather-scheduler")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def _loop(self) -> None:
        interval = max(60, int(settings.WEATHER_REFRESH_INTERVAL_SECONDS))
        while True:
            try:
                await asyncio.to_thread(refresh_all_locations, self._session_factory)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive guard
                log.warning("Weather background refresh error: %s", exc)
            await asyncio.sleep(interval)


weather_scheduler = WeatherScheduler()
