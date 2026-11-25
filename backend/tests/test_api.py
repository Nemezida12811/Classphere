"""Tests of the frontend-facing API (/api/auth, /api/locations, /api/comfort), telemetry and the simulator.
Runs on a temporary SQLite database: no MongoDB, MQTT broker or hardware needed."""
import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.comfort import calculate_manual_comfort, generate_tips
from app.db import Base, get_db
from app.main import app
from app.simulator import Simulator, device_id_for
from app.telemetry import handle_message, parse_telemetry, parse_timestamp


@pytest.fixture()
def env(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'api.db').as_posix()}", connect_args={"check_same_thread": False})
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
        yield TestClient(app), factory  # without `with` -> lifespan (simulator/MQTT) does not start
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def hdr(token):
    return {"Authorization": f"Bearer {token}"}


def register(c, name, email):
    r = c.post("/api/auth/register", json={"username": name, "email": email, "password": "secret1"})
    assert r.status_code == 201, r.text
    return r.json()["data"]


def telemetry(factory, device_id, raw=32768, ts=1765978387):
    payload = {"timestamp": ts, "sensors": {
        "temperature": {"value": 22, "units": "C"}, "humidity": {"value": 45, "units": "%"},
        "gas": {"value": raw, "units": "ppm"}, "light": {"value": raw, "units": "lx"},
        "sound": {"value": raw, "units": "dB"}}}
    asyncio.run(handle_message(f"iot/device/{device_id}/telemetry", json.dumps(payload).encode(), factory))


def test_auth(env):
    c, _ = env
    assert c.post("/api/auth/register", json={"email": "a@b.sk"}).status_code == 422
    assert c.post("/api/auth/register", json={"username": "user", "email": "bad", "password": "123456"}).status_code == 422
    d = register(c, "roma", "roma@x.sk")
    assert d["token"] and d["user"]["username"] == "roma"
    assert c.post("/api/auth/register", json={"username": "other", "email": "ROMA@x.sk", "password": "123456"}).status_code == 409
    assert c.post("/api/auth/login", json={"email": "roma@x.sk", "password": "wrong!!"}).status_code == 401
    login = c.post("/api/auth/login", json={"email": "Roma@X.sk", "password": "secret1"}).json()["data"]
    assert login["user"]["id"] == d["user"]["id"] and login["user"]["createdAt"].endswith("Z")
    me = c.get("/api/auth/me", headers=hdr(login["token"])).json()["data"]
    assert me["username"] == "roma" and me["ownedLocationIds"] == []
    r = c.get("/api/auth/me")
    assert r.status_code == 401 and isinstance(r.json()["error"], str)  # frontend reads `error` as a string
    assert c.get("/api/auth/me", headers=hdr("garbage")).status_code == 401


def test_v1_api_keeps_default_error_format(env):
    c, _ = env
    r = c.post("/api/v1/auth/register", json={"username": "u"})
    assert r.status_code == 422 and "detail" in r.json()


def test_locations_and_devices(env):
    c, factory = env
    admin, other = register(c, "admin", "a@x.sk"), register(c, "other", "o@x.sk")
    A, O = hdr(admin["token"]), hdr(other["token"])

    lid = c.post("/api/locations", json={"name": "Lab"}, headers=A).json()["data"]["id"]
    assert c.post("/api/locations", json={"name": "Lab"}, headers=O).status_code == 409
    lst = c.get("/api/locations", headers=A).json()["data"]
    assert [l["id"] for l in lst["created"]] == [lid] and lst["joined"] == []

    assert c.patch(f"/api/locations/{lid}", json={"name": "X"}, headers=O).status_code == 403
    assert c.patch(f"/api/locations/{lid}", json={"name": "Lab2"}, headers=A).json()["data"]["name"] == "Lab2"
    assert c.get("/api/locations/9999").status_code == 404
    assert c.get(f"/api/locations/{lid}").json()["data"]["name"] == "Lab2"  # public

    assert c.post(f"/api/locations/{lid}/devices", json={"deviceId": "dev1"}, headers=A).status_code == 404  # no telemetry yet
    telemetry(factory, "dev1")
    assert c.post(f"/api/locations/{lid}/devices", json={"deviceId": "dev1", "name": "Room 1"}, headers=A).status_code == 201
    assert c.post(f"/api/locations/{lid}/devices", json={"deviceId": "dev1"}, headers=A).status_code == 409
    assert c.get(f"/api/locations/{lid}").json()["data"]["deviceIds"] == ["dev1"]

    s = c.get("/api/comfort/dev1/sensors").json()["data"]
    assert s["name"] == "Room 1" and s["hidden"] is False
    assert s["latestReading"]["gas"] == 5100 and s["latestReading"]["sound"] == 80
    assert s["timestamp"] == "2025-12-17T13:33:07.000Z"
    assert c.get("/api/comfort/dev1").json()["data"]["comfortPercentage"] == 45
    recs = c.get("/api/comfort/dev1/recommendations").json()["data"]
    assert recs["recommendations"] and {"id", "priority", "type", "message", "reason"} <= recs["recommendations"][0].keys()
    assert c.get("/api/comfort/missing").status_code == 404
    assert c.get("/api/comfort/missing/recommendations").status_code == 404

    assert c.patch(f"/api/locations/{lid}/devices/dev1/hide", headers=A).status_code == 200
    assert c.get("/api/comfort/dev1/sensors").json()["data"]["hidden"] is True
    assert c.patch(f"/api/locations/{lid}/devices/dev1/show", headers=A).status_code == 200

    # join by id (self) and admin adding a user
    assert c.post(f"/api/locations/{lid}/users", json={"targetUserId": other["user"]["id"]}, headers=O).status_code == 200
    assert len(c.get("/api/locations", headers=O).json()["data"]["joined"]) == 1
    assert c.post(f"/api/locations/{lid}/users", json={"targetUserId": admin["user"]["id"]}, headers=O).status_code == 403
    assert c.delete(f"/api/locations/{lid}/users/{admin['user']['id']}", headers=A).status_code == 409
    assert c.delete(f"/api/locations/{lid}/users/{other['user']['id']}", headers=A).status_code == 200
    assert c.delete(f"/api/locations/{lid}/devices/dev1", headers=O).status_code == 403
    assert c.delete(f"/api/locations/{lid}/devices/dev1", headers=A).status_code == 200
    assert c.delete(f"/api/locations/{lid}", headers=A).status_code == 200
    assert c.get("/api/auth/me", headers=A).json()["data"]["ownedLocationIds"] == []


def test_one_device_in_several_locations(env):
    c, factory = env
    a, b = register(c, "anna", "a@x.sk"), register(c, "boris", "b@x.sk")
    A, B = hdr(a["token"]), hdr(b["token"])
    l1 = c.post("/api/locations", json={"name": "Lab"}, headers=A).json()["data"]["id"]
    l2 = c.post("/api/locations", json={"name": "Office"}, headers=A).json()["data"]["id"]
    l3 = c.post("/api/locations", json={"name": "Gym"}, headers=B).json()["data"]["id"]
    telemetry(factory, "dev1")

    assert c.post(f"/api/locations/{l1}/devices", json={"deviceId": "dev1", "name": "Lab room"}, headers=A).status_code == 201
    assert c.post(f"/api/locations/{l2}/devices", json={"deviceId": "dev1", "name": "Office room"}, headers=A).status_code == 201
    assert c.post(f"/api/locations/{l3}/devices", json={"deviceId": "dev1"}, headers=B).status_code == 201  # other owner too
    assert c.post(f"/api/locations/{l1}/devices", json={"deviceId": "dev1"}, headers=A).status_code == 409  # once per location
    for lid in (l1, l2, l3):
        assert c.get(f"/api/locations/{lid}").json()["data"]["deviceIds"] == ["dev1"]
    assert c.get(f"/api/locations/{l1}").json()["data"]["devices"] == [{"deviceId": "dev1", "name": "Lab room", "hidden": False}]

    # name and visibility are per location
    assert c.patch(f"/api/locations/{l1}/devices/dev1/hide", headers=A).status_code == 200
    s1 = c.get(f"/api/comfort/dev1/sensors?locationId={l1}").json()["data"]
    s2 = c.get(f"/api/comfort/dev1/sensors?locationId={l2}").json()["data"]
    assert (s1["name"], s1["hidden"]) == ("Lab room", True)
    assert (s2["name"], s2["hidden"]) == ("Office room", False)
    assert s1["latestReading"] == s2["latestReading"]  # same telemetry
    assert c.get("/api/comfort/dev1/sensors").json()["data"]["name"] == ""  # ambiguous without locationId

    # removing from one location keeps the others and the data
    assert c.delete(f"/api/locations/{l1}/devices/dev1", headers=A).status_code == 200
    assert c.get(f"/api/locations/{l1}").json()["data"]["deviceIds"] == []
    assert c.get(f"/api/locations/{l2}").json()["data"]["deviceIds"] == ["dev1"]
    assert c.delete(f"/api/locations/{l2}", headers=A).status_code == 200
    assert c.get(f"/api/locations/{l3}").json()["data"]["deviceIds"] == ["dev1"]
    assert c.get("/api/comfort/dev1/sensors").json()["data"]["latestReading"]["gas"] == 5100


def test_legacy_devices_table_is_migrated(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect, text
    import app.db as dbm
    engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE devices (id VARCHAR(64) PRIMARY KEY, name VARCHAR(100), "
                          "hidden BOOLEAN NOT NULL, location_id INTEGER, created_at DATETIME)"))
        conn.execute(text("INSERT INTO devices VALUES ('d1', 'Old room', 1, 7, '2025-01-01 00:00:00'), "
                          "('d2', NULL, 0, NULL, '2025-01-01 00:00:00')"))
    monkeypatch.setattr(dbm, "engine", engine)
    dbm.init_db()
    dbm.init_db()  # idempotent
    assert "devices" not in inspect(engine).get_table_names()
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT location_id, device_id, name, hidden FROM location_devices")).all()
    assert [tuple(r) for r in rows] == [(7, "d1", "Old room", 1)]
    engine.dispose()


def test_new_locations_get_random_access_codes(env):
    import re
    from app.db import ACCESS_CODE_ALPHABET, ACCESS_CODE_LENGTH
    c, factory = env
    a, b = register(c, "anna", "a@x.sk"), register(c, "boris", "b@x.sk")
    A, B = hdr(a["token"]), hdr(b["token"])
    ids = [c.post("/api/locations", json={"name": f"L{i}"}, headers=A).json()["data"]["id"] for i in range(5)]
    pattern = re.compile(f"^[{ACCESS_CODE_ALPHABET}]{{{ACCESS_CODE_LENGTH}}}$")
    assert all(pattern.match(i) for i in ids) and len(set(ids)) == 5
    assert "1" not in ids  # not sequential

    lid = ids[0]
    assert c.get(f"/api/locations/{lid}").json()["data"]["id"] == lid
    assert c.get(f"/api/locations/{lid.lower()}").status_code == 200  # case-insensitive
    assert c.get("/api/locations/1").status_code == 404                # internal id is not accepted
    assert c.get("/api/auth/me", headers=A).json()["data"]["ownedLocationIds"] == ids

    # join by code, devices and sensors?locationId= work with the code
    assert c.post(f"/api/locations/{lid}/users", json={"targetUserId": b["user"]["id"]}, headers=B).status_code == 200
    assert c.get("/api/auth/me", headers=B).json()["data"]["accessibleLocationIds"] == [lid]
    telemetry(factory, "dev1")
    assert c.post(f"/api/locations/{lid}/devices", json={"deviceId": "dev1", "name": "R1"}, headers=A).status_code == 201
    assert c.get(f"/api/comfort/dev1/sensors?locationId={lid}").json()["data"]["name"] == "R1"
    assert c.get("/api/comfort/dev1/sensors?locationId=NOPE").status_code == 404
    assert c.delete(f"/api/locations/{lid}", headers=A).status_code == 200


def test_existing_locations_keep_their_ids(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect, text
    import app.db as dbm
    engine = create_engine(f"sqlite:///{(tmp_path / 'old.db').as_posix()}")
    with engine.begin() as conn:  # `locations` as it was before public_id
        conn.execute(text("CREATE TABLE locations (id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL, "
                          "building VARCHAR(50) NOT NULL, floor INTEGER NOT NULL, description TEXT, "
                          "is_active BOOLEAN, created_at DATETIME, admin_id INTEGER)"))
        conn.execute(text("INSERT INTO locations (id, name, building, floor) VALUES (1, 'A', 'Main', 1), (2, 'B', 'Main', 1)"))
    monkeypatch.setattr(dbm, "engine", engine)
    dbm.init_db()
    dbm.init_db()  # idempotent
    with engine.connect() as conn:
        assert conn.execute(text("SELECT id, public_id FROM locations ORDER BY id")).all() == [(1, "1"), (2, "2")]
    assert any(ix["unique"] and ix["column_names"] == ["public_id"] for ix in inspect(engine).get_indexes("locations"))
    engine.dispose()


def test_simulator_feeds_the_same_pipeline(env):
    c, factory = env
    sim = Simulator(session_factory=factory)
    sim.configure(3)
    for _ in range(5):
        asyncio.run(sim.tick(1.5))
    ids = [r["id"] for r in sim.describe()]
    assert ids[0] == device_id_for(0) and len(set(ids)) == 3
    for dev in ids:
        s = c.get(f"/api/comfort/{dev}/sensors").json()["data"]["latestReading"]
        assert 200 <= s["gas"] <= 10000 and 40 <= s["sound"] <= 120 and s["units"]["gas"] == "ppm"
        assert 0 <= c.get(f"/api/comfort/{dev}").json()["data"]["comfortPercentage"] <= 100
    # a simulated device can be added to a location like a real one
    admin = register(c, "adm", "adm@x.sk")
    lid = c.post("/api/locations", json={"name": "Sim"}, headers=hdr(admin["token"])).json()["data"]["id"]
    assert c.post(f"/api/locations/{lid}/devices", json={"deviceId": ids[0]}, headers=hdr(admin["token"])).status_code == 201


def test_telemetry_helpers():
    t = parse_telemetry({"sensors": {"temperature": {"value": "abc", "units": "C"}}})
    assert t["temperature"] != t["temperature"]  # NaN
    ok_ = {"temperature": 22, "humidity": 45, "gas": 600, "light": 500, "sound": 30}
    assert calculate_manual_comfort(ok_) == 100 and generate_tips(ok_) == []
    assert calculate_manual_comfort({**ok_, "temperature": 27}) == 88
    tips = generate_tips({**ok_, "gas": 2000, "temperature": 27})
    assert tips[0]["type"] == "gas" and tips[0]["priority"] == "high" and [t["id"] for t in tips] == [1, 2]


def test_timestamp_formats():
    assert parse_timestamp(1765978387) == 1765978387000          # epoch, seconds
    assert parse_timestamp("1765978387") == 1765978387000
    assert parse_timestamp("2025-12-17T13:33:07Z") == 1765978387000   # ISO — firmware format
    assert parse_timestamp(1765978387000) == 1765978387000       # milliseconds
    assert abs(parse_timestamp(None) - time.time() * 1000) < 2000
    assert abs(parse_timestamp("garbage") - time.time() * 1000) < 2000


# ---------------------------------------------------------------- history
def _reading(factory, device_id, ts, temp):
    payload = {"timestamp": ts, "sensors": {
        "temperature": {"value": temp, "units": "C"}, "humidity": {"value": 45, "units": "%"},
        "gas": {"value": 32768, "units": "ppm"}, "light": {"value": 32768, "units": "lx"},
        "sound": {"value": 32768, "units": "dB"}}}
    asyncio.run(handle_message(f"iot/device/{device_id}/telemetry", json.dumps(payload).encode(), factory))


def test_history_raw_points_and_stats(env):
    c, factory = env
    now = int(time.time())
    for i, temp in enumerate([20, 22, 24]):
        _reading(factory, "hist-1", now - 3600 + i * 600, temp)
    _reading(factory, "hist-1", now - 3 * 86400, 30)   # outside the default 24 h window
    _reading(factory, "other", now - 60, 99)            # another device

    d = c.get("/api/comfort/hist-1/history").json()["data"]
    assert d["count"] == 3 and d["bucketSeconds"] == 0
    assert [p["temperature"] for p in d["points"]] == [20, 22, 24]
    assert d["points"][0]["timestamp"].endswith("Z") and 0 <= d["points"][0]["comfortIndex"] <= 100
    assert d["stats"]["temperature"] == {"min": 20, "max": 24, "avg": 22}
    assert d["units"]["temperature"] == "C"

    assert c.get("/api/comfort/hist-1/history?hours=168").json()["data"]["count"] == 4
    empty = c.get("/api/comfort/nobody/history").json()["data"]
    assert empty["points"] == [] and empty["count"] == 0 and empty["stats"] == {}


def test_history_downsampling_in_sql(env):
    c, factory = env
    now = int(time.time())
    for i in range(60):                                  # one reading per minute, alternating 20 / 22 °C
        _reading(factory, "hist-2", now - 3590 + i * 60, 20 + (i % 2) * 2)
    d = c.get("/api/comfort/hist-2/history?hours=1&points=10").json()["data"]
    assert d["count"] == 60 and d["bucketSeconds"] == 360
    assert 10 <= len(d["points"]) <= 11
    assert all(p["temperature"] == 21 for p in d["points"][1:-1])   # 20/22 averaged
    times = [p["timestamp"] for p in d["points"]]
    assert times == sorted(times)

    start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 1800))
    assert c.get(f"/api/comfort/hist-2/history?start={start}").json()["data"]["count"] == 30


def test_history_validation(env):
    c, _ = env
    assert c.get("/api/comfort/x/history?hours=0").status_code == 422
    assert c.get("/api/comfort/x/history?points=5").status_code == 422
    r = c.get("/api/comfort/x/history?start=bad")
    assert r.status_code == 400 and r.json() == {"success": False, "error": "Invalid 'start' date, expected ISO-8601"}
    assert c.get("/api/comfort/x/history?start=2026-01-02T00:00:00Z&end=2026-01-01T00:00:00Z").status_code == 400


def test_history_retention(env, monkeypatch):
    c, factory = env
    from app import history
    from app.config import settings
    now = int(time.time())
    _reading(factory, "ret", now - 40 * 86400, 20)
    _reading(factory, "ret", now - 60, 21)
    monkeypatch.setattr(settings, "HISTORY_RETENTION_DAYS", 30)
    assert history.purge_expired(factory) == 1
    assert c.get("/api/comfort/ret/history?hours=2160").json()["data"]["count"] == 1
    monkeypatch.setattr(settings, "HISTORY_RETENTION_DAYS", 0)
    assert history.purge_expired(factory) == 0
