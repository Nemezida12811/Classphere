# Backend (Python / FastAPI)

Core of the **Smart School Environment** project: user authentication and location management.

## Tech stack
- **Language**: Python 3.11+
- **Framework**: FastAPI
- **ORM**: SQLAlchemy 2.0
- **Validation**: Pydantic v2
- **Authentication**: JWT (JSON Web Tokens) + Bcrypt
- **Database**: SQLite (default for local development) or PostgreSQL (for Docker)

---

## Quick start (local)

1. Create and activate a virtual environment:
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # Linux/macOS:
   source .venv/bin/activate
   ```

2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

3. Create a `.env` file (you can copy the example):
   ```bash
   cp .env.example .env
   ```

4. Start the development server (port **3001**, which the frontend expects):
   ```bash
   python -m app            # or: uvicorn app.main:app --reload --port 3001
   ```

The server runs at `http://localhost:3001`.
Interactive Swagger docs: `http://localhost:3001/docs`

> If `school_env.db` is left over from an old version, delete it: the `admin_id` column was added to the `locations` table, and `create_all` does not alter existing tables.

---

## Running without a physical device (backend + frontend)

Set `SIMULATE_DEVICE=true` in `.env` (already in `.env.example`). The backend then generates telemetry for
3 rooms (`school-day`, `comfortable`, `stuffy`) in the same format as the firmware (ISO time, raw 16-bit
ADC values) and feeds it through the same pipeline as MQTT, so **no MQTT broker is needed**.

```bash
# terminal 1
cd backend && python -m app
# terminal 2
cd frontend/client && npm install && npm run dev
```
1. List of simulated device ids: `GET http://localhost:3001/api/simulator/devices`
   (also printed in the backend console; ids are stable: `com-0a6085b9ed2396e6-fort`, …).
2. In the frontend: sign up → create a location → "Add room" → paste a device id.
3. Simulation speed: `SIM_INTERVAL_SECONDS` (measurement period) and `SIM_SPEED` (1 s of real time = N s of model time).

Real devices over MQTT: set `MQTT_URL=mqtt://host:1883` (requires `paho-mqtt`).

Recommendations at `/api/comfort/{id}/recommendations` include the location's cached outdoor `weather` and `locationAddress` alongside the existing recommendations (ready for AI prompt integration or UI display). Outdoor weather is fetched from **Open-Meteo** (no API key needed) using exact coordinates resolved via Photon / OpenStreetMap Nominatim, cached in `weather_snapshots` (`WEATHER_CACHE_TTL_SECONDS`, default 15 min), and refreshed in the background (`WEATHER_REFRESH_INTERVAL_SECONDS`).

---

## Local LLM advisor (trend-aware recommendations)

`/api/comfort/{id}/recommendations` can use a **local** language model to turn measurement history into advice
(e.g. *"CO₂ grows ~150 ppm/h and this room is usually stuffy at 10:00–12:00 — air it during the break before"*).
Data never leaves your machine. When the model is off, slow or broken, the rule-based tips are returned as before.

How it works:
1. `app/trends.py` compresses history into a small numeric summary: last 3 h (direction + rate of change),
   last 24 h (avg/min/max, % of time outside the comfortable range, comfort index), last 7 days (average and the
   local hours of day when a metric is usually out of range). See it at `GET /api/comfort/{id}/insights`.
2. `app/llm.py` sends that summary + the rule-based alerts + outdoor weather to the model and asks for JSON
   (schema-constrained output). The answer is validated; invalid tips are dropped.
3. High-priority rule alerts the model did not mention are always kept on top (the model cannot hide a CO₂ alarm).
4. Advice is cached per room for `LLM_CACHE_TTL_SECONDS` and regenerated earlier when the situation changes.
   A request waits at most `LLM_WAIT_SECONDS`; if the model is slower, rule tips are returned now and AI tips on the next request.

Setup with [Ollama](https://ollama.com):
```bash
ollama pull qwen2.5:3b        # ~2 GB, runs on CPU; qwen2.5:1.5b for weak machines, qwen2.5:7b / llama3.1:8b with a GPU
# .env
LLM_ENABLED=true
python -m app
curl "http://localhost:3001/api/llm/status?check=true"   # reachable + model pulled?
```
Docker: `LLM_ENABLED=true docker compose --profile llm up -d`. The backend downloads the model into the `ollama` container on first start (`LLM_AUTO_PULL=true`); progress in `GET /api/llm/status` (`modelState`).

Any OpenAI-compatible server works too (llama.cpp `llama-server`, LM Studio, vLLM): `LLM_PROVIDER=openai`,
`LLM_BASE_URL=http://localhost:8080`, `LLM_MODEL=<model name>`.

Response additions (the frontend can ignore them): every tip has `source` (`ai` / `rules`); the response has
`source`, `aiStatus` (`ready`, `cached`, `pending`, `error`, `disabled`) and `aiSummary`. `?ai=false` forces rule tips.

---

## Running with Docker Compose

```bash
docker compose up --build
```
The backend will be at `http://localhost:3001` (the simulator is enabled in `docker-compose.yml`).

---

## Main API endpoints

### For the frontend (`/api/...`, responses `{"success": true, "data": ...}`, errors `{"success": false, "error": "..."}`)
- `POST /api/auth/register`, `POST /api/auth/login` (JSON `{email, password}`), `POST /api/auth/logout`, `GET /api/auth/me`
- `GET|POST /api/locations`, `GET|PATCH|DELETE /api/locations/{id}` (supports `address`, `latitude`, `longitude`, `timezone`, returns `weather`)
- `GET /api/locations/{id}/weather` (outdoor weather for a location; `?refresh=true` subject to cooldown)
- `GET /api/weather/search?q=...`, `GET /api/weather/reverse?lat=...&lon=...` (exact school/address search & reverse geocoding; auth + rate-limited)
- `POST /api/locations/{id}/users`, `DELETE /api/locations/{id}/users/{userId}`
- `POST /api/locations/{id}/devices`, `PATCH .../devices/{deviceId}/hide|show`, `DELETE .../devices/{deviceId}`
- `GET /api/comfort/{deviceId}`, `/api/comfort/{deviceId}/recommendations`, `/api/comfort/{deviceId}/sensors`
- `GET /api/comfort/{deviceId}/history`: measurement history for charts (see below)
- `GET /api/simulator/devices`

### Classic REST (`/api/v1`)

### Authentication (`/api/v1/auth`)
- `POST /api/v1/auth/register`: register a new user
- `POST /api/v1/auth/login`: log in and get a JWT token
- `GET /api/v1/auth/me`: information about the current authenticated user

### Locations / classrooms (`/api/v1/locations`)
- `GET /api/v1/locations/`: list all locations
- `POST /api/v1/locations/`: create a new location (token required)
- `GET /api/v1/locations/{id}`: get a location by ID
- `PUT /api/v1/locations/{id}`: update a location (token required)
- `DELETE /api/v1/locations/{id}`: delete a location (token required)

---

## One device in several locations
A device (`deviceId`) can be added to several locations, including locations of different owners. Each addition
is a separate "room" with its own name and `hidden` flag (table `location_devices`, key `location_id + device_id`).
Telemetry and history are shared by the device.
- `POST /api/locations/{id}/devices`: returns `409` only if the device is already in **this** location.
- `DELETE /api/locations/{id}/devices/{deviceId}`: removes the device from this location only; the data is kept.
- `GET /api/locations/{id}`: besides `deviceIds`, returns `devices: [{deviceId, name, hidden}]`.
- `GET /api/comfort/{deviceId}/sensors?locationId=…`: `name`/`hidden` for a specific location
  (without `locationId` they are filled in only if the device is in exactly one location).

The old `devices` table is migrated to `location_devices` automatically on startup, so there is no need to delete `school_env.db`.

## Location access codes
The location `id` returned by the API (and used in URLs and "join by id") is a random access code such as
`MKQ2EKYW8P`: 10 characters from `A–Z` and `2–9` without the look-alikes `0/O`, `1/I/L` (~10^15 combinations),
generated with `secrets`. Codes are matched case-insensitively. Internally locations keep an integer primary key
(column `public_id` holds the code).

Locations created before this change keep their old ids (`public_id = "1"`, `"2"`, …), so existing links still work;
only new locations get random codes. The column is added automatically on startup.

## Measurement history
Each measurement (MQTT or simulator) is stored as a separate row in the `sensor_readings` table
(index `device_id + timestamp`). Records older than `HISTORY_RETENTION_DAYS` (default 30, `0` keeps
everything) are deleted by a background task on startup and every hour.

`GET /api/comfort/{deviceId}/history?hours=24&points=200` (or `?start=ISO&end=ISO`):
```json
{"deviceId": "com-…-fort", "from": "…Z", "to": "…Z", "count": 530, "bucketSeconds": 1728,
 "units": {"temperature": "°C", "...": "..."},
 "stats": {"temperature": {"min": 18.8, "max": 24.3, "avg": 21.5}, "...": {}},
 "points": [{"timestamp": "…Z", "temperature": 21.7, "humidity": 48.2, "gas": 640,
             "light": 512.3, "sound": 47, "comfortIndex": 92}]}
```
- `hours`: up to 2160 (90 days); `points`: 10–1000.
- If the period has more measurements than `points`, they are averaged in SQL over equal intervals
  (`bucketSeconds`); a point's `comfortIndex` is computed from the averaged values.
- `stats`: min/max/avg over all raw measurements in the period.

In the frontend this is the chart on the room page: `frontend/client/src/components/HistoryChart.tsx`
(period 1 h / 24 h / 7 days / 30 days, metric selector, line gaps where the device sent no data).

## Test account
- Uername: test1234 
- Email address: test1234@gmail.com
- Password: 123456789qq
