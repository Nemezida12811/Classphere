"""Local LLM advisor: trend analysis, output parsing and the /recommendations integration.
No real model is needed: the LLM server is replaced with httpx.MockTransport."""
import json
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import llm, trends
from app.config import settings
from app.db import Base, SensorReading, get_db
from app.main import app

DEV = "room-1"
NOW = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'llm.db').as_posix()}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setattr(settings, "LLM_ENABLED", False)
    try:
        yield TestClient(app), factory
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def seed_week(factory, rising_now=True):
    """7 days, a reading every 10 min. CO2 is high every day 10:00-12:00 UTC; in the last 3 h it climbs."""
    rows = []
    t = NOW - timedelta(days=7)
    while t <= NOW:
        gas = 1400 if 10 <= t.hour < 12 else 600
        if rising_now and t >= NOW - timedelta(hours=3):
            gas = 600 + (t - (NOW - timedelta(hours=3))).total_seconds() / 3600 * 150  # +150 ppm/h
        rows.append(SensorReading(device_id=DEV, temperature=22, humidity=45, gas=gas, light=500, sound=40,
                                  units={}, timestamp=t.replace(tzinfo=None)))
        t += timedelta(minutes=10)
    with factory() as db:
        db.add_all(rows)
        db.commit()


def use_service(monkeypatch, handler, **cfg):
    monkeypatch.setattr(settings, "LLM_ENABLED", True)
    for k, v in cfg.items():
        monkeypatch.setattr(settings, k, v)
    service = llm.AdviceService(llm.LlmClient(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr("app.routers.comfort.advice_service", service)
    return service


AI_JSON = {
    "summary": "CO2 is rising and the room is usually stuffy late morning.",
    "tips": [
        {"priority": "medium", "type": "gas", "message": "Air the room for 5 minutes during the next break.",
         "reason": "CO2 grows about 150 ppm per hour."},
        {"priority": "low", "type": "general", "message": "Ventilate before 10:00.",
         "reason": "CO2 is usually above 1000 ppm at 10:00-12:00."},
    ],
}


# --- trends ---

def test_trends_detect_rise_and_daily_pattern(env):
    _, factory = env
    seed_week(factory)
    with factory() as db:
        s = trends.analyze(db, DEV, now=NOW)
    gas = s["metrics"]["gas"]
    assert gas["trend3h"] == "rising"
    assert 100 < gas["changePerHour"] < 200
    assert "10:00-12:00" in gas["usuallyOutOfRangeAt"]
    assert gas["day"]["timeAboveRangePct"] > 0
    assert s["metrics"]["temperature"]["trend3h"] == "stable"
    assert s["metrics"]["temperature"]["usuallyOutOfRangeAt"] == []
    assert s["readings24h"] > 100


def test_trends_local_timezone(env):
    _, factory = env
    seed_week(factory)
    with factory() as db:
        s = trends.analyze(db, DEV, now=NOW, tz_name="Europe/Bratislava")
    # 10-12 UTC is 11-13 (winter) or 12-14 (summer) local time
    assert s["metrics"]["gas"]["usuallyOutOfRangeAt"][0] in ("11:00-13:00", "12:00-14:00")


def test_trends_no_data(env):
    _, factory = env
    with factory() as db:
        assert trends.analyze(db, "nothing") is None


# --- output parsing ---

def test_parse_advice_sanitises():
    text = "```json\n" + json.dumps({"summary": "ok", "tips": [
        {"priority": "HIGH", "type": "CO2", "message": "Open the window", "reason": "CO2 1500"},
        {"priority": "urgent", "type": "gas", "message": "invalid priority", "reason": ""},
        {"priority": "low", "type": "noise", "message": "Close the door", "reason": "55 dB"},
        {"priority": "low", "type": "noise", "message": "close the door", "reason": "duplicate"},
        "garbage",
    ]}) + "\n```"
    a = llm.parse_advice(text)
    assert [(t.priority, t.type) for t in a.tips] == [("high", "gas"), ("low", "sound")]


def test_parse_advice_rejects_garbage():
    with pytest.raises(llm.LlmError):
        llm.parse_advice("I think you should open a window.")
    with pytest.raises(llm.LlmError):
        llm.parse_advice('{"tips": [{"priority": "x"}]}')


def test_merge_keeps_uncovered_high_alert():
    rules = [{"id": 1, "priority": "high", "type": "temperature", "message": "Heat", "reason": "15 °C"}]
    merged = llm.merge_tips(rules, llm.parse_advice(json.dumps(AI_JSON)))
    assert [t["source"] for t in merged] == ["rules", "ai", "ai"]
    assert [t["id"] for t in merged] == [1, 2, 3]


# --- endpoint ---

def test_recommendations_disabled_is_unchanged(env):
    c, factory = env
    seed_week(factory)
    d = c.get(f"/api/comfort/{DEV}/recommendations").json()["data"]
    assert d["source"] == "rules" and d["aiStatus"] == "disabled" and d["aiSummary"] is None
    assert all(set(t) >= {"id", "priority", "type", "message", "reason"} for t in d["recommendations"])


def test_recommendations_with_ollama(env, monkeypatch):
    c, factory = env
    seed_week(factory)
    calls = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        calls.append(body)
        assert req.url.path == "/api/chat"
        assert body["format"]["required"] == ["summary", "tips"] and body["stream"] is False
        user = json.loads(body["messages"][1]["content"])
        assert user["trends"]["metrics"]["gas"]["trend3h"] == "rising"
        return httpx.Response(200, json={"message": {"role": "assistant", "content": json.dumps(AI_JSON)}})

    use_service(monkeypatch, handler, LLM_PROVIDER="ollama")
    d = c.get(f"/api/comfort/{DEV}/recommendations").json()["data"]
    assert d["source"] == "ai" and d["aiStatus"] == "ready"
    assert d["aiSummary"].startswith("CO2 is rising")
    assert d["recommendations"][0]["message"].startswith("Air the room")

    d2 = c.get(f"/api/comfort/{DEV}/recommendations").json()["data"]
    assert d2["aiStatus"] == "cached" and len(calls) == 1

    d3 = c.get(f"/api/comfort/{DEV}/recommendations?ai=false").json()["data"]
    assert d3["source"] == "rules" and len(calls) == 1


def test_recommendations_openai_compatible_fallback_without_schema(env, monkeypatch):
    c, factory = env
    seed_week(factory)
    bodies = []

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        bodies.append(body)
        assert req.url.path == "/v1/chat/completions"
        if "response_format" in body:
            return httpx.Response(400, json={"error": "response_format not supported"})
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(AI_JSON)}}]})

    use_service(monkeypatch, handler, LLM_PROVIDER="openai", LLM_BASE_URL="http://llama:8080")
    d = c.get(f"/api/comfort/{DEV}/recommendations").json()["data"]
    assert d["source"] == "ai" and len(bodies) == 2


def test_recommendations_server_down_falls_back(env, monkeypatch):
    c, factory = env
    seed_week(factory)
    hits = []

    def handler(req):
        hits.append(1)
        raise httpx.ConnectError("connection refused")

    service = use_service(monkeypatch, handler)
    d = c.get(f"/api/comfort/{DEV}/recommendations").json()["data"]
    assert d["source"] == "rules" and d["aiStatus"] == "error"
    assert "connection refused" in service.status()["lastError"]
    # no retry storm: the next request inside LLM_RETRY_AFTER_SECONDS doesn't call the server
    assert c.get(f"/api/comfort/{DEV}/recommendations").json()["data"]["aiStatus"] == "error"
    assert len(hits) == 1


def test_recommendations_slow_model_returns_rules_then_ai(env, monkeypatch):
    c, factory = env
    seed_week(factory)

    def handler(req):
        time.sleep(0.5)
        return httpx.Response(200, json={"message": {"content": json.dumps(AI_JSON)}})

    use_service(monkeypatch, handler, LLM_WAIT_SECONDS=0.05)
    d = c.get(f"/api/comfort/{DEV}/recommendations").json()["data"]
    assert d["aiStatus"] == "pending" and d["source"] == "rules"
    time.sleep(0.8)
    d = c.get(f"/api/comfort/{DEV}/recommendations").json()["data"]
    assert d["aiStatus"] == "cached" and d["source"] == "ai"


def test_insights_endpoint_and_status(env):
    c, factory = env
    assert c.get("/api/comfort/none/insights").status_code == 404
    seed_week(factory)
    d = c.get(f"/api/comfort/{DEV}/insights").json()["data"]
    assert d["metrics"]["gas"]["trend3h"] == "rising"
    s = c.get("/api/llm/status").json()["data"]
    assert s["enabled"] is False and s["model"] == settings.LLM_MODEL


def test_trends_fresh_device(env):
    """A device that just started: <15 min -> insufficient_data; 40 min of rising CO2 -> rising."""
    _, factory = env

    def add(minutes):
        with factory() as db:
            db.add_all([SensorReading(device_id="fresh", temperature=22, humidity=45, gas=500 + m * 5, light=500,
                                      sound=40, units={}, timestamp=(NOW - timedelta(minutes=minutes - m)).replace(tzinfo=None))
                        for m in range(0, minutes, 1)])
            db.commit()

    add(5)
    with factory() as db:
        assert trends.analyze(db, "fresh", now=NOW)["metrics"]["gas"]["trend3h"] == "insufficient_data"
    with factory() as db:
        db.query(SensorReading).delete()
        db.commit()
    add(40)
    with factory() as db:
        gas = trends.analyze(db, "fresh", now=NOW)["metrics"]["gas"]
    assert gas["trend3h"] == "rising" and 250 < gas["changePerHour"] < 350  # 5 ppm/min = 300 ppm/h


def test_ensure_model_pulls_missing_model(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "ollama")
    monkeypatch.setattr(settings, "LLM_AUTO_PULL", True)
    state = {"tags_calls": 0, "pulled": False}

    def handler(req: httpx.Request):
        if req.url.path == "/api/tags":
            state["tags_calls"] += 1
            if state["tags_calls"] == 1:
                raise httpx.ConnectError("not up yet")
            return httpx.Response(200, json={"models": []})
        if req.url.path == "/api/pull":
            assert json.loads(req.content) == {"model": settings.LLM_MODEL, "stream": False}
            state["pulled"] = True
            return httpx.Response(200, json={"status": "success"})
        return httpx.Response(404)

    svc = llm.AdviceService(llm.LlmClient(transport=httpx.MockTransport(handler)))
    assert svc.ensure_model(attempts=3, delay=0, sleep=lambda s: None) is True
    assert state["pulled"] and svc.status()["modelState"] == "ready"


def test_ensure_model_server_never_up(monkeypatch):
    def handler(req):
        raise httpx.ConnectError("down")

    svc = llm.AdviceService(llm.LlmClient(transport=httpx.MockTransport(handler)))
    assert svc.ensure_model(attempts=2, delay=0, sleep=lambda s: None) is False
    assert svc.status()["modelState"] == "waiting_for_server"
