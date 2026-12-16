"""Local LLM comfort advisor.

Talks to a model running on your own machine / server, so measurement data never leaves the school:
  - LLM_PROVIDER=ollama  -> Ollama  (POST {LLM_BASE_URL}/api/chat, structured output via `format`)
  - LLM_PROVIDER=openai  -> any OpenAI-compatible server: llama.cpp `llama-server`, LM Studio, vLLM, LocalAI
                            (POST {LLM_BASE_URL}/v1/chat/completions)

Design:
  * The model gets a compact trend summary (app.trends), the rule-based tips and outdoor weather — never raw rows.
  * Output is JSON validated against a schema; anything invalid -> the rule-based tips are used instead.
  * Results are cached per device (LLM_CACHE_TTL_SECONDS) and regenerated early when the situation changes.
  * Generation runs in a background thread; the request waits at most LLM_WAIT_SECONDS, then returns
    rule-based tips and the AI tips appear on the next request (one in-flight generation per device).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from .config import settings

log = logging.getLogger("llm")

TIP_TYPES = ("temperature", "humidity", "gas", "light", "sound", "general")


class AiTip(BaseModel):
    priority: Literal["low", "medium", "high"]
    type: Literal["temperature", "humidity", "gas", "light", "sound", "general"]
    message: str = Field(min_length=3, max_length=300)
    reason: str = Field(default="", max_length=400)


class AiAdvice(BaseModel):
    summary: str = Field(default="", max_length=600)
    tips: list[AiTip] = Field(default_factory=list)


# JSON schema sent to the model (Ollama `format` / OpenAI `response_format`): constrains decoding to valid JSON
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "tips": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "priority": {"type": "string", "enum": ["low", "medium", "high"]},
                    "type": {"type": "string", "enum": list(TIP_TYPES)},
                    "message": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["priority", "type", "message", "reason"],
            },
        },
    },
    "required": ["summary", "tips"],
}

SYSTEM_PROMPT = """You are the comfort advisor of a smart school classroom monitoring system.
You receive JSON with: the room's measurement trends (last 3 hours, last 24 hours, last 7 days),
rule-based alerts for the current reading, and the current outdoor weather.

Comfortable ranges: temperature 20-24 °C, humidity 30-60 %, CO2 ("gas") 400-1000 ppm,
light 300-1000 lx, noise ("sound") below 50 dB.

Write practical advice for a teacher or a school administrator:
- Start with what matters most right now; then use the trends to anticipate problems
  (e.g. CO2 is rising and will pass 1000 ppm soon; the room is usually stuffy at 10:00-12:00, so ventilate during the break before it).
- Take outdoor weather into account (do not suggest opening windows during heavy rain, storm or strong frost — suggest short airing instead).
- Use ONLY numbers present in the input. Never invent measurements, times or devices.
- If everything is comfortable and stable, say so and give at most one preventive tip.
- Each tip: one concrete action in "message"; in "reason" the data behind it (trend, time pattern, value).
- "type" is the metric the tip is about, or "general". "priority": high = act now, medium = soon, low = optional.
- At most {max_tips} tips. "summary" = 1-2 sentences about the room's condition and trend.
- Write "summary", "message" and "reason" in {language}. Reply with JSON only."""


def build_messages(trends: dict, rule_tips: list[dict], weather: dict | None) -> list[dict]:
    payload = {
        "trends": trends,
        "ruleBasedAlerts": [{k: t[k] for k in ("priority", "type", "message", "reason")} for t in rule_tips],
        "outdoorWeather": None if not weather else {
            k: weather.get(k) for k in ("temperature", "apparentTemperature", "humidity", "windSpeed",
                                        "precipitation", "condition", "isRaining", "isSnowing", "isStorm")
        },
    }
    system = SYSTEM_PROMPT.format(max_tips=settings.LLM_MAX_TIPS, language=settings.LLM_LANGUAGE)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
    ]


class LlmError(RuntimeError):
    pass


def _extract_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)  # code fences
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()  # reasoning models
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise


def parse_advice(text: str) -> AiAdvice:
    """Parse and sanitise model output. Invalid tips are dropped; raises LlmError when nothing usable remains."""
    try:
        data = _extract_json(text)
    except (json.JSONDecodeError, ValueError) as e:
        raise LlmError(f"model did not return JSON: {e}") from e
    if not isinstance(data, dict):
        raise LlmError("model returned JSON that is not an object")
    tips, seen = [], set()
    for raw in data.get("tips") or []:
        if not isinstance(raw, dict):
            continue
        if isinstance(raw.get("priority"), str):
            raw["priority"] = raw["priority"].lower().strip()
        if isinstance(raw.get("type"), str):
            t = raw["type"].lower().strip()
            raw["type"] = {"co2": "gas", "noise": "sound", "lighting": "light"}.get(t, t)
        for k in ("message", "reason"):
            if isinstance(raw.get(k), str):
                raw[k] = raw[k].strip()[:300 if k == "message" else 400]
        try:
            tip = AiTip(**raw)
        except (ValidationError, TypeError):
            continue
        key = tip.message.lower()
        if key not in seen:
            seen.add(key)
            tips.append(tip)
    summary = data.get("summary") if isinstance(data.get("summary"), str) else ""
    if not tips and not summary:
        raise LlmError("model output has no valid tips")
    order = {"high": 0, "medium": 1, "low": 2}
    tips.sort(key=lambda t: order[t.priority])
    return AiAdvice(summary=summary.strip()[:600], tips=tips[: settings.LLM_MAX_TIPS])


class LlmClient:
    """Minimal HTTP client for Ollama / OpenAI-compatible chat APIs (sync; runs in a worker thread)."""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._transport = transport  # tests inject httpx.MockTransport

    def _client(self) -> httpx.Client:
        headers = {"Authorization": f"Bearer {settings.LLM_API_KEY}"} if settings.LLM_API_KEY else {}
        return httpx.Client(base_url=settings.LLM_BASE_URL.rstrip("/"), timeout=settings.LLM_TIMEOUT_SECONDS,
                            headers=headers, transport=self._transport)

    def chat(self, messages: list[dict]) -> str:
        try:
            with self._client() as c:
                if settings.LLM_PROVIDER == "ollama":
                    return self._ollama(c, messages)
                return self._openai(c, messages)
        except httpx.HTTPError as e:
            raise LlmError(f"{settings.LLM_PROVIDER} request failed: {e!r}") from e

    def _ollama(self, c: httpx.Client, messages: list[dict]) -> str:
        r = c.post("/api/chat", json={
            "model": settings.LLM_MODEL,
            "messages": messages,
            "stream": False,
            "format": RESPONSE_SCHEMA,
            "keep_alive": settings.LLM_KEEP_ALIVE,
            "options": {"temperature": settings.LLM_TEMPERATURE, "num_ctx": settings.LLM_CONTEXT_TOKENS},
        })
        if r.status_code != 200:
            raise LlmError(f"ollama HTTP {r.status_code}: {r.text[:200]}")
        return r.json()["message"]["content"]

    def _openai(self, c: httpx.Client, messages: list[dict]) -> str:
        body = {
            "model": settings.LLM_MODEL,
            "messages": messages,
            "temperature": settings.LLM_TEMPERATURE,
            "stream": False,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "comfort_advice", "schema": RESPONSE_SCHEMA}},
        }
        r = c.post("/v1/chat/completions", json=body)
        if r.status_code == 400:  # server without json_schema support -> rely on the prompt
            body.pop("response_format")
            r = c.post("/v1/chat/completions", json=body)
        if r.status_code != 200:
            raise LlmError(f"openai-compatible HTTP {r.status_code}: {r.text[:200]}")
        return r.json()["choices"][0]["message"]["content"]

    def pull(self) -> None:
        """Ollama: download LLM_MODEL (blocking until done)."""
        with self._client() as c:
            r = c.post("/api/pull", json={"model": settings.LLM_MODEL, "stream": False},
                       timeout=settings.LLM_PULL_TIMEOUT_SECONDS)
        if r.status_code != 200 or r.json().get("status") != "success":
            raise LlmError(f"ollama pull HTTP {r.status_code}: {r.text[:200]}")

    def ping(self) -> dict:
        """Is the server reachable and is the model available?"""
        try:
            with self._client() as c:
                if settings.LLM_PROVIDER == "ollama":
                    r = c.get("/api/tags", timeout=3)
                    names = [m.get("name", "") for m in r.json().get("models", [])]
                else:
                    r = c.get("/v1/models", timeout=3)
                    names = [m.get("id", "") for m in r.json().get("data", [])]
        except Exception as e:  # noqa: BLE001
            return {"reachable": False, "modelAvailable": False, "error": repr(e)}
        want = settings.LLM_MODEL
        available = any(n == want or n.split(":")[0] == want or n == f"{want}:latest" for n in names)
        return {"reachable": True, "modelAvailable": available, "models": names[:20]}


class AdviceService:
    """Per-device cache + single-flight background generation."""

    def __init__(self, client: LlmClient | None = None):
        self.client = client or LlmClient()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="llm")  # CPU inference: one at a time
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[str, float, AiAdvice]] = {}   # key -> (fingerprint, expires_at, advice)
        self._inflight: dict[str, tuple[str, Future]] = {}
        self._errors: dict[str, tuple[float, str]] = {}            # key -> (retry_after, message)
        self.last_error: str | None = None
        self.last_latency: float | None = None
        self.model_state = "unknown"  # unknown | waiting_for_server | pulling | ready | pull_failed | not_managed

    @staticmethod
    def fingerprint(trends: dict, rule_tips: list[dict]) -> str:
        """Changes when the situation changes enough to deserve new advice."""
        alerts = ",".join(sorted(f"{t['type']}:{t['priority']}" for t in rule_tips))
        dirs = ",".join(f"{f}:{m['trend3h']}" for f, m in sorted(trends["metrics"].items()))
        return f"{alerts}|{dirs}|{trends['comfort']['current'] // 10}"

    def _run(self, key: str, fp: str, messages: list[dict]) -> AiAdvice:
        t0 = time.monotonic()
        try:
            advice = parse_advice(self.client.chat(messages))
        except Exception as e:
            msg = str(e)
            log.warning("LLM advice failed for %s: %s", key, msg)
            with self._lock:
                self.last_error = msg
                self._errors[key] = (time.monotonic() + settings.LLM_RETRY_AFTER_SECONDS, msg)
                self._done(key, fp)
            raise
        latency = time.monotonic() - t0
        log.info("🤖 LLM advice for %s in %.1fs (%s tips)", key, latency, len(advice.tips))
        with self._lock:
            self.last_latency = latency
            self._cache[key] = (fp, time.monotonic() + settings.LLM_CACHE_TTL_SECONDS, advice)
            self._errors.pop(key, None)
            self.last_error = None
            self._done(key, fp)
        return advice

    def _done(self, key: str, fp: str) -> None:  # caller holds the lock
        if key in self._inflight and self._inflight[key][0] == fp:
            del self._inflight[key]

    def get(self, key: str, trends: dict, rule_tips: list[dict], weather: dict | None,
            wait_seconds: float | None = None) -> tuple[AiAdvice | None, str]:
        """Return (advice, status). status: ready | cached | pending | error."""
        fp = self.fingerprint(trends, rule_tips)
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get(key)
            if hit and hit[0] == fp and hit[1] > now:
                return hit[2], "cached"
            err = self._errors.get(key)
            if err and err[0] > now:  # recently failed: don't hammer a dead server on every request
                return (hit[2] if hit else None), "error"
            inflight = self._inflight.get(key)
            if inflight is None or inflight[0] != fp:
                fut = self._pool.submit(self._run, key, fp, build_messages(trends, rule_tips, weather))
                self._inflight[key] = (fp, fut)
            else:
                fut = inflight[1]
        wait = settings.LLM_WAIT_SECONDS if wait_seconds is None else wait_seconds
        try:
            return fut.result(timeout=max(0.0, wait)), "ready"
        except FutureTimeout:
            return (hit[2] if hit else None), "pending"  # stale advice is better than none while regenerating
        except Exception:  # noqa: BLE001
            return (hit[2] if hit else None), "error"

    def status(self) -> dict:
        return {
            "enabled": settings.LLM_ENABLED,
            "provider": settings.LLM_PROVIDER,
            "baseUrl": settings.LLM_BASE_URL,
            "model": settings.LLM_MODEL,
            "cachedDevices": len(self._cache),
            "inFlight": len(self._inflight),
            "lastLatencySeconds": round(self.last_latency, 2) if self.last_latency else None,
            "modelState": self.model_state,
            "lastError": self.last_error,
        }

    def ensure_model(self, attempts: int = 60, delay: float = 10.0, sleep=time.sleep) -> bool:
        """Startup helper: wait for the LLM server, then (Ollama + LLM_AUTO_PULL) download the model if missing."""
        for _ in range(attempts):
            info = self.client.ping()
            if info["reachable"]:
                break
            self.model_state = "waiting_for_server"
            sleep(delay)
        else:
            log.warning("LLM server %s not reachable; AI advice falls back to rules", settings.LLM_BASE_URL)
            return False
        if info["modelAvailable"]:
            self.model_state = "ready"
            return True
        if settings.LLM_PROVIDER != "ollama" or not settings.LLM_AUTO_PULL:
            self.model_state = "not_managed"
            log.warning("model %s not found on %s", settings.LLM_MODEL, settings.LLM_BASE_URL)
            return False
        self.model_state = "pulling"
        log.info("⬇️  pulling LLM model %s (first start, may take several minutes)…", settings.LLM_MODEL)
        try:
            self.client.pull()
        except Exception as e:  # noqa: BLE001
            self.model_state = "pull_failed"
            self.last_error = f"model pull failed: {e}"
            log.error("pulling %s failed: %s", settings.LLM_MODEL, e)
            return False
        self.model_state = "ready"
        log.info("✅ LLM model %s ready", settings.LLM_MODEL)
        return True


advice_service = AdviceService()


def merge_tips(rule_tips: list[dict], advice: AiAdvice | None) -> list[dict]:
    """AI tips in the frontend's RecommendationItem format. High-priority rule alerts the model did not cover are
    kept on top, so a hallucinating / overly brief model can never hide e.g. a CO2 alarm."""
    if not advice or not advice.tips:
        return [{**t, "source": "rules"} for t in rule_tips]
    covered = {t.type for t in advice.tips}
    must = [t for t in rule_tips if t["priority"] == "high" and t["type"] not in covered]
    merged = [{**t, "source": "rules"} for t in must] + [{**t.model_dump(), "source": "ai"} for t in advice.tips]
    return [{**t, "id": i + 1} for i, t in enumerate(merged)]
