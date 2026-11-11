# Backend (Python / FastAPI)

The core of the system, providing user authentication and location management for the **Smart School Environment** project.

## Technology Stack

- **Language:** Python 3.11+
- **Framework:** FastAPI
- **ORM:** SQLAlchemy 2.0
- **Validation:** Pydantic v2
- **Authentication:** JWT (JSON Web Tokens) + Bcrypt
- **Database:** SQLite (default for local development) or PostgreSQL (for Docker)

---

## Quick Start (Local Development)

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

3. Create a `.env` file (you can copy the example configuration):

   ```bash
   cp .env.example .env
   ```

4. Start the development server (port **3001** is expected by the frontend):

   ```bash
   python -m app
   # Alternatively:
   uvicorn app.main:app --reload --port 3001
   ```

The server will be available at:

- API: `http://localhost:3001`
- Swagger documentation: `http://localhost:3001/docs`

> The existing database (including user accounts and locations) is automatically updated on startup by adding the `locations.admin_id` column. Legacy locations without an owner remain in the database and can still be accessed by ID, but are not displayed in the frontend location list.

---

## Running Without Physical Devices (Backend + Frontend)

Set `SIMULATE_DEVICE=true` in the `.env` file (already enabled in `.env.example`).

In this mode, the backend automatically generates telemetry for three rooms (`school-day`, `comfortable`, and `stuffy`) using the same format as the device firmware (ISO timestamps and raw 16-bit ADC values).

The generated data goes through the same processing pipeline as MQTT telemetry. **No MQTT broker is required.**

```bash
# Terminal 1 - Backend
cd backend
python -m app

# Terminal 2 - Frontend
cd frontend/client
npm install
npm run dev
```

1. Get the list of simulated device IDs:

   `GET http://localhost:3001/api/simulator/devices`

   The IDs are also printed in the backend console. Device IDs are stable (e.g. `com-0a6085b9ed2396e6-fort`).

2. In the frontend:
   - Register an account.
   - Create a location.
   - Select **Add room**.
   - Enter the simulated device ID.

3. Simulation speed can be configured using:
   - `SIM_INTERVAL_SECONDS` — interval between measurements.
   - `SIM_SPEED` — number of simulated seconds per one real second.

### Connecting Physical Devices via MQTT

To connect real devices, configure the MQTT broker URL:

```env
MQTT_URL=mqtt://host:1883
```

The `paho-mqtt` dependency is required.

### Comfort Recommendations

Recommendations available at `/api/comfort/{id}/recommendations` are generated using a rule-based system, without OpenAI.

---

## Running with Docker Compose

Start the application using:

```bash
docker compose up --build
```

The backend will be available at:

`http://localhost:3001`

The device simulator is enabled by default in `docker-compose.yml`.

---

## Main API Endpoints

### Frontend API (`/api/...`)

Responses follow a consistent format:

**Success:**

```json
{
  "success": true,
  "data": {}
}
```

**Error:**

```json
{
  "success": false,
  "error": "Error message"
}
```

#### Authentication

| Method | Endpoint | Description |
|---|---|---|
| POST | `/api/auth/register` | Register a new user |
| POST | `/api/auth/login` | Log in (`email`, `password`) |
| POST | `/api/auth/logout` | Log out |
| GET | `/api/auth/me` | Get the current authenticated user |

#### Locations

| Method | Endpoint | Description |
|---|---|---|
| GET | `/api/locations` | Get all locations |
| POST | `/api/locations` | Create a location |
| GET | `/api/locations/{id}` | Get a location by ID |
| PATCH | `/api/locations/{id}` | Update a location |
| DELETE | `/api/locations/{id}` | Delete a location |
| POST | `/api/locations/{id}/users` | Add a user to a location |
| DELETE | `/api/locations/{id}/users/{userId}` | Remove a user from a location |

#### Devices and Comfort Monitoring

| Method | Endpoint | Description |
|---|---|---|
| POST | `/api/locations/{id}/devices` | Add a device to a location |
| PATCH | `.../devices/{deviceId}/hide` | Hide a device |
| PATCH | `.../devices/{deviceId}/show` | Show a device |
| DELETE | `.../devices/{deviceId}` | Remove a device |
| GET | `/api/comfort/{deviceId}` | Get comfort data |
| GET | `/api/comfort/{deviceId}/recommendations` | Get comfort recommendations |
| GET | `/api/comfort/{deviceId}/sensors` | Get sensor measurements |
| GET | `/api/simulator/devices` | Get simulated device IDs |

---

### Classic REST API (`/api/v1`)

#### Authentication (`/api/v1/auth`)

| Method | Endpoint | Description |
|---|---|---|
| POST | `/api/v1/auth/register` | Register a new user |
| POST | `/api/v1/auth/login` | Log in and obtain a JWT token |
| GET | `/api/v1/auth/me` | Get information about the currently authenticated user |

#### Locations / Classrooms (`/api/v1/locations`)

| Method | Endpoint | Description |
|---|---|---|
| GET | `/api/v1/locations/` | Get all locations |
| POST | `/api/v1/locations/` | Create a new location (authentication required) |
| GET | `/api/v1/locations/{id}` | Get a location by ID |
| PUT | `/api/v1/locations/{id}` | Update a location (authentication required) |
| DELETE | `/api/v1/locations/{id}` | Delete a location (authentication required) |