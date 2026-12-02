"""Tests for outdoor weather integration, exact-address geocoding, caching, and security."""
import asyncio
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import weather as weather_mod
from app.config import settings
from app.db import Base, Location, WeatherSnapshot, get_db
from app.main import app
from app.routers import weather as weather_router_mod
from app.routers.frontend_locations import find_location
from app.telemetry import handle_message


@pytest.fixture()
def env(tmp_path):
    weather_mod._GEOCODE_CACHE.clear()
    weather_router_mod._RATE_LIMIT_BUCKETS.clear()
    engine = create_engine(f"sqlite:///{(tmp_path / 'weather.db').as_posix()}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app), factory
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _hdr(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _register(client: TestClient, username: str, email: str) -> dict:
    r = client.post("/api/auth/register", json={"username": username, "email": email, "password": "secret1"})
    assert r.status_code == 201, r.text
    return r.json()["data"]


def _send_reading(factory, device_id: str, temp: float, hum: float, gas_raw: int = 3000, light_raw: int = 350, sound_raw: int = 1000):
    payload = {
        "timestamp": 1765978387,
        "sensors": {
            "temperature": {"value": temp, "units": "C"},
            "humidity": {"value": hum, "units": "%"},
            "gas": {"value": gas_raw, "units": "ppm"},
            "light": {"value": light_raw, "units": "lx"},
            "sound": {"value": sound_raw, "units": "dB"},
        },
    }
    asyncio.run(handle_message(f"iot/device/{device_id}/telemetry", json.dumps(payload).encode(), factory))


def _raw_open_meteo(temp: float = 12.5, hum: float = 65.0, code: int = 2, rain: float = 0.0, clouds: float = 40.0) -> dict:
    return {
        "temperature": temp,
        "apparent_temperature": temp - 1.0,
        "humidity": hum,
        "precipitation": rain,
        "rain": rain,
        "cloud_cover": clouds,
        "wind_speed": 10.0,
        "weather_code": code,
        "condition": weather_mod.describe_wmo_code(code),
        "is_day": True,
        "timezone": "Europe/Bratislava",
    }


# ==================== UNIT TESTS: SERIALIZATION, TRUNCATION & CACHE ====================

def test_snowfall_does_not_mark_is_raining():
    snap = WeatherSnapshot(
        location_id=1,
        temperature=-2.5,
        apparent_temperature=-6.0,
        humidity=82.0,
        precipitation=1.8,  # snow water equivalent > 0, rain == 0
        rain=0.0,
        cloud_cover=100.0,
        wind_speed=12.0,
        weather_code=73,  # Snow
        condition="Snow",
        is_day=True,
        fetched_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    data = weather_mod.serialize_snapshot(snap)
    assert data["isSnowing"] is True
    assert data["isRaining"] is False


def test_long_address_is_truncated_to_max_length():
    very_long = "Technická univerzita v Košiciach " + ("Fakulta elektrotechniky a informatiky " * 8)
    assert len(very_long) > weather_mod.MAX_ADDRESS_LENGTH
    truncated = weather_mod.truncate_address(very_long)
    assert truncated is not None
    assert len(truncated) <= weather_mod.MAX_ADDRESS_LENGTH
    assert truncated.endswith("…")


def test_geocode_cache_is_bounded(monkeypatch):
    weather_mod._GEOCODE_CACHE.clear()
    monkeypatch.setattr(weather_mod, "_GEOCODE_CACHE_MAX_SIZE", 3)
    for i in range(5):
        weather_mod._cache_set((f"query-{i}", 5, True), [{"label": f"Place {i}"}])
    assert len(weather_mod._GEOCODE_CACHE) == 3
    assert weather_mod._cache_get(("query-0", 5, True)) is None
    assert weather_mod._cache_get(("query-1", 5, True)) is None
    assert weather_mod._cache_get(("query-4", 5, True)) == [{"label": "Place 4"}]


# ==================== API, SECURITY & CACHING TESTS ====================

def test_weather_search_and_reverse_require_auth_and_rate_limit(env, monkeypatch):
    client, _ = env
    assert client.get("/api/weather/search", params={"q": "Kosice"}).status_code == 401
    assert client.get("/api/weather/reverse", params={"lat": 48.73, "lon": 21.24}).status_code == 401

    user = _register(client, "rl_user", "rl@tuke.sk")
    headers = _hdr(user["token"])
    monkeypatch.setattr("app.routers.weather.geocode_places", lambda q, limit=5, autocomplete=True: [])
    monkeypatch.setattr(settings, "WEATHER_SEARCH_RATE_LIMIT_PER_MINUTE", 2)

    assert client.get("/api/weather/search", params={"q": "Kosice"}, headers=headers).status_code == 200
    assert client.get("/api/weather/search", params={"q": "Presov"}, headers=headers).status_code == 200
    blocked = client.get("/api/weather/search", params={"q": "Poprad"}, headers=headers)
    assert blocked.status_code == 429
    assert blocked.json()["success"] is False


def test_weather_search_and_location_geo_flow(env, monkeypatch):
    client, factory = env
    admin = _register(client, "admin_w", "admin_w@tuke.sk")
    headers = _hdr(admin["token"])

    kosice_place = {
        "name": "Košice",
        "admin1": "Košice Region",
        "country": "Slovakia",
        "countryCode": "SK",
        "label": "Košice, Košice Region, Slovakia",
        "latitude": 48.7144,
        "longitude": 21.2580,
        "timezone": "Europe/Bratislava",
    }
    bratislava_place = {
        "name": "Bratislava",
        "admin1": "Bratislava Region",
        "country": "Slovakia",
        "countryCode": "SK",
        "label": "Bratislava, Bratislava Region, Slovakia",
        "latitude": 48.1486,
        "longitude": 17.1077,
        "timezone": "Europe/Bratislava",
    }

    fetch_calls = []

    def fake_geocode(query: str, limit: int = 5, autocomplete: bool = True):
        if "kosice" in query.lower():
            return [kosice_place][:limit]
        if "bratislava" in query.lower():
            return [bratislava_place][:limit]
        return []

    def fake_fetch(lat: float, lon: float):
        fetch_calls.append((lat, lon))
        if abs(lat - 48.7144) < 0.1:
            return _raw_open_meteo(temp=32.0, hum=40.0, code=0, clouds=10.0)
        return _raw_open_meteo(temp=11.0, hum=80.0, code=63, rain=2.4, clouds=95.0)

    monkeypatch.setattr(weather_mod, "geocode_places", fake_geocode)
    monkeypatch.setattr("app.routers.weather.geocode_places", fake_geocode)
    monkeypatch.setattr(weather_mod, "fetch_current_weather", fake_fetch)

    # 1. Authenticated geocoding autocomplete endpoint
    res = client.get("/api/weather/search", params={"q": "Kosice"}, headers=headers)
    assert res.status_code == 200
    assert res.json()["data"]["results"][0]["label"] == kosice_place["label"]

    # 2. Creating a location with address only auto-geocodes and fetches weather immediately
    create_res = client.post("/api/locations", json={"name": "TUKE Main", "address": "Kosice"}, headers=headers)
    assert create_res.status_code == 201
    created = create_res.json()["data"]
    lid = created["id"]
    assert created["address"] == kosice_place["label"]
    assert created["latitude"] == pytest.approx(48.7144)
    assert created["weather"]["temperature"] == 32.0
    assert len(fetch_calls) == 1

    # 3. Cached read does NOT hit Open-Meteo again (and access code is case-insensitive)
    w_cached = client.get(f"/api/locations/{lid.lower()}/weather")
    assert w_cached.status_code == 200
    assert w_cached.json()["data"]["locationId"] == lid
    assert w_cached.json()["data"]["weather"]["temperature"] == 32.0
    assert len(fetch_calls) == 1

    # 4. Immediate ?refresh=true is protected by cooldown (does NOT hit Open-Meteo)
    w_cooldown = client.get(f"/api/locations/{lid}/weather", params={"refresh": "true"})
    assert w_cooldown.status_code == 200
    assert len(fetch_calls) == 1

    # After cooldown elapses (> 60s), ?refresh=true hits Open-Meteo
    db = factory()
    try:
        loc_pk = find_location(db, lid).id
        snap = db.query(WeatherSnapshot).filter(WeatherSnapshot.location_id == loc_pk).first()
        snap.fetched_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=120)
        db.commit()
    finally:
        db.close()

    w_refreshed = client.get(f"/api/locations/{lid}/weather", params={"refresh": "true"})
    assert w_refreshed.status_code == 200
    assert len(fetch_calls) == 2

    # 5. Name-only PATCH preserves coordinates & weather
    patch_name = client.patch(f"/api/locations/{lid}", json={"name": "TUKE Building A"}, headers=headers)
    assert patch_name.status_code == 200
    assert patch_name.json()["data"]["name"] == "TUKE Building A"
    assert patch_name.json()["data"]["address"] == kosice_place["label"]
    assert patch_name.json()["data"]["latitude"] == pytest.approx(48.7144)

    # 6. Attach a room device -> recommendations endpoint includes outdoor weather & address for AI/UI
    _send_reading(factory, "dev-hot", temp=27.0, hum=45.0)
    assert client.post(f"/api/locations/{lid}/devices", json={"deviceId": "dev-hot", "name": "Room 201"}, headers=headers).status_code == 201

    rec_res = client.get("/api/comfort/dev-hot/recommendations")
    assert rec_res.status_code == 200
    rec_data = rec_res.json()["data"]
    assert rec_data["locationAddress"] == kosice_place["label"]
    assert rec_data["weather"]["temperature"] == 32.0
    assert rec_data["recommendations"]

    # 7. Switch location to Bratislava -> old snapshots cleared, new weather fetched
    patch_city = client.patch(
        f"/api/locations/{lid}",
        json={
            "address": bratislava_place["label"],
            "latitude": bratislava_place["latitude"],
            "longitude": bratislava_place["longitude"],
            "timezone": bratislava_place["timezone"],
        },
        headers=headers,
    )
    assert patch_city.status_code == 200
    assert patch_city.json()["data"]["weather"]["temperature"] == 11.0
    assert patch_city.json()["data"]["weather"]["isRaining"] is True

    rec_res2 = client.get("/api/comfort/dev-hot/recommendations")
    assert rec_res2.json()["data"]["weather"]["temperature"] == 11.0
    assert rec_res2.json()["data"]["locationAddress"] == bratislava_place["label"]

    # 8. Clear geographic location -> weather removed
    patch_clear = client.patch(f"/api/locations/{lid}", json={"address": ""}, headers=headers)
    assert patch_clear.status_code == 200
    assert patch_clear.json()["data"]["address"] is None
    assert patch_clear.json()["data"]["latitude"] is None
    assert patch_clear.json()["data"]["weather"] is None

    rec_res3 = client.get("/api/comfort/dev-hot/recommendations")
    assert rec_res3.json()["data"]["weather"] is None


def test_stale_weather_fallback_when_provider_fails(env, monkeypatch):
    client, factory = env
    admin = _register(client, "admin_stale", "stale@tuke.sk")
    headers = _hdr(admin["token"])

    monkeypatch.setattr(weather_mod, "fetch_current_weather", lambda lat, lon: _raw_open_meteo(temp=14.0, hum=55.0))
    lid = client.post(
        "/api/locations",
        json={"name": "Fallback School", "address": "Košice, Slovakia", "latitude": 48.71, "longitude": 21.26},
        headers=headers,
    ).json()["data"]["id"]

    # Expire cached snapshot in DB
    db = factory()
    try:
        loc_pk = find_location(db, lid).id
        snap = db.query(WeatherSnapshot).filter(WeatherSnapshot.location_id == loc_pk).first()
        assert snap is not None
        snap.fetched_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)
        db.commit()
    finally:
        db.close()

    # Simulate Open-Meteo network outage
    def boom(lat, lon):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(weather_mod, "fetch_current_weather", boom)

    res = client.get(f"/api/locations/{lid}/weather")
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["weather"]["temperature"] == 14.0
    assert data["weather"]["stale"] is True


def test_background_refresh_all_locations(env, monkeypatch):
    client, factory = env
    admin = _register(client, "admin_bg", "bg@tuke.sk")
    headers = _hdr(admin["token"])

    monkeypatch.setattr(weather_mod, "fetch_current_weather", lambda lat, lon: _raw_open_meteo(temp=9.5, hum=70.0))
    client.post(
        "/api/locations",
        json={"name": "School A", "address": "Košice", "latitude": 48.71, "longitude": 21.26},
        headers=headers,
    )
    client.post("/api/locations", json={"name": "School No Geo"}, headers=headers)

    # Expire snapshot so refresh_all_locations refreshes School A
    db = factory()
    try:
        for snap in db.query(WeatherSnapshot).all():
            snap.fetched_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
        db.commit()
    finally:
        db.close()

    monkeypatch.setattr(weather_mod, "fetch_current_weather", lambda lat, lon: _raw_open_meteo(temp=10.2, hum=68.0))
    refreshed_count = weather_mod.refresh_all_locations(session_factory=factory)
    assert refreshed_count == 1


def test_autocomplete_uses_photon_first_and_nominatim_fallback(env, monkeypatch):
    client, _ = env
    user = _register(client, "geo_user", "geo@tuke.sk")
    headers = _hdr(user["token"])
    weather_mod._GEOCODE_CACHE.clear()

    nominatim_calls = []

    photon_features = [
        {
            "geometry": {"coordinates": [21.2443923, 48.7300329]},
            "properties": {
                "name": "Ekonomická fakulta TUKE",
                "street": "Němcovej",
                "district": "Sever",
                "city": "Košice",
                "country": "Slovensko",
                "countrycode": "SK",
                "osm_value": "university",
            },
        }
    ]
    nominatim_items = [
        {
            "lat": "48.7331148",
            "lon": "21.2439925",
            "name": "Technická univerzita v Košiciach",
            "category": "amenity",
            "type": "university",
            "address": {
                "amenity": "Technická univerzita v Košiciach",
                "road": "Letná",
                "house_number": "9",
                "suburb": "Košice-Sever",
                "city": "Košice",
                "country": "Slovensko",
                "country_code": "sk",
            },
        }
    ]

    def fake_photon(q, limit):
        if "tuke" in q.lower():
            return [p for p in (weather_mod._format_photon_place(f) for f in photon_features) if p]
        return []

    def fake_nominatim(q, limit):
        nominatim_calls.append(q)
        return [p for p in (weather_mod._format_nominatim_place(i) for i in nominatim_items) if p]

    monkeypatch.setattr(weather_mod, "_query_photon", fake_photon)
    monkeypatch.setattr(weather_mod, "_query_nominatim", fake_nominatim)

    # 1. Live autocomplete hits Photon ONLY when Photon has matches (respects Nominatim Usage Policy)
    r1 = client.get("/api/weather/search", params={"q": "TUKE Kosice"}, headers=headers)
    assert r1.status_code == 200
    assert r1.json()["data"]["results"][0]["name"] == "Ekonomická fakulta TUKE"
    assert nominatim_calls == []

    # 2. When Photon finds nothing, autocomplete falls back to Nominatim
    r2 = client.get("/api/weather/search", params={"q": "Letna 9 Kosice"}, headers=headers)
    assert r2.status_code == 200
    assert r2.json()["data"]["results"][0]["name"] == "Technická univerzita v Košiciach"
    assert nominatim_calls == ["Letna 9 Kosice"]

    # 3. Authenticated reverse lookup endpoint
    monkeypatch.setattr(
        "app.routers.weather.reverse_geocode",
        lambda lat, lon: {
            "name": "Gymnázium Poštová",
            "label": "Gymnázium Poštová, Poštová 9, Košice-Staré Mesto, Košice, Slovensko",
            "latitude": lat,
            "longitude": lon,
            "timezone": None,
        },
    )
    rev_res = client.get("/api/weather/reverse", params={"lat": 48.723, "lon": 21.254}, headers=headers)
    assert rev_res.status_code == 200
    assert rev_res.json()["data"]["name"] == "Gymnázium Poštová"


def test_v1_delete_location_cleans_up_weather_snapshots(env, monkeypatch):
    client, factory = env
    user = _register(client, "v1_del", "v1_del@tuke.sk")
    headers = _hdr(user["token"])
    monkeypatch.setattr(weather_mod, "fetch_current_weather", lambda lat, lon: _raw_open_meteo(temp=15.0, hum=50.0))

    lid = client.post(
        "/api/locations",
        json={"name": "V1 Delete Test", "address": "Košice", "latitude": 48.71, "longitude": 21.26},
        headers=headers,
    ).json()["data"]["id"]

    db = factory()
    try:
        loc_pk = find_location(db, lid).id
    finally:
        db.close()

    # Delete via classic /api/v1/locations/{int_id}
    del_res = client.delete(f"/api/v1/locations/{loc_pk}", headers=headers)
    assert del_res.status_code == 204

    db = factory()
    try:
        assert db.query(WeatherSnapshot).filter(WeatherSnapshot.location_id == loc_pk).count() == 0
    finally:
        db.close()


def test_recommendations_weather_for_multi_location_device(env, monkeypatch):
    client, factory = env
    admin = _register(client, "multi_loc", "multi@tuke.sk")
    headers = _hdr(admin["token"])

    def fake_fetch(lat: float, lon: float):
        return _raw_open_meteo(temp=25.0, hum=45.0) if lat > 48.5 else _raw_open_meteo(temp=9.0, hum=80.0)

    monkeypatch.setattr(weather_mod, "fetch_current_weather", fake_fetch)

    lid1 = client.post(
        "/api/locations",
        json={"name": "North Campus", "address": "Košice", "latitude": 48.73, "longitude": 21.24},
        headers=headers,
    ).json()["data"]["id"]
    lid2 = client.post(
        "/api/locations",
        json={"name": "South Campus", "address": "Bratislava", "latitude": 48.15, "longitude": 17.11},
        headers=headers,
    ).json()["data"]["id"]

    _send_reading(factory, "shared-dev", temp=26.0, hum=45.0)
    assert client.post(f"/api/locations/{lid1}/devices", json={"deviceId": "shared-dev"}, headers=headers).status_code == 201
    assert client.post(f"/api/locations/{lid2}/devices", json={"deviceId": "shared-dev"}, headers=headers).status_code == 201

    # Without locationId, device is in 2 locations -> ambiguous, weather omitted
    r_none = client.get("/api/comfort/shared-dev/recommendations")
    assert r_none.status_code == 200 and r_none.json()["data"]["weather"] is None

    # With ?locationId=..., returns exact location's weather
    r1 = client.get("/api/comfort/shared-dev/recommendations", params={"locationId": lid1})
    assert r1.status_code == 200 and r1.json()["data"]["weather"]["temperature"] == 25.0
    assert r1.json()["data"]["locationAddress"] == "Košice"

    r2 = client.get("/api/comfort/shared-dev/recommendations", params={"locationId": lid2})
    assert r2.status_code == 200 and r2.json()["data"]["weather"]["temperature"] == 9.0
    assert r2.json()["data"]["locationAddress"] == "Bratislava"


def test_concurrent_weather_fetch_deduplicates_external_call(env, monkeypatch):
    _, factory = env
    db_init = factory()
    try:
        loc = Location(name="Concurrent School", address="Košice", latitude=48.7331, longitude=21.2440)
        db_init.add(loc)
        db_init.commit()
        db_init.refresh(loc)
        loc_id = loc.id
    finally:
        db_init.close()

    call_count = 0
    call_lock = threading.Lock()

    def slow_fetch(lat: float, lon: float):
        nonlocal call_count
        time.sleep(0.15)
        with call_lock:
            call_count += 1
        return _raw_open_meteo(temp=13.3, hum=62.0)

    monkeypatch.setattr(weather_mod, "fetch_current_weather", slow_fetch)

    results = []
    barrier = threading.Barrier(2)

    def worker():
        db = factory()
        try:
            loc_obj = db.query(Location).filter(Location.id == loc_id).first()
            barrier.wait()
            results.append(weather_mod.get_weather_for_location(db, loc_obj))
        finally:
            db.close()

    threads = [threading.Thread(target=worker), threading.Thread(target=worker)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(results) == 2
    assert all(r["temperature"] == 13.3 for r in results)
    assert call_count == 1
