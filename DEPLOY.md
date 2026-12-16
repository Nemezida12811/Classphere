# Deploy to Coolify (KPI Student Docker PaaS)

Result: the whole app (frontend + API + PostgreSQL + local LLM) at
`https://<name>.student.kpi.fei.tuke.sk`, reachable from the TUKE network or the KPI WireGuard VPN.

```
browser ──https──> Traefik/HAProxy ──> frontend (nginx :80) ──/api──> backend (:3001) ──> db (PostgreSQL)
                                                                              └────────> ollama (:11434, LLM)
```
Only `frontend` gets a domain. Nothing publishes host ports (the shared workers forbid it).

## 1. Repository and deploy key
Coolify clones the repo from `git.kpi.fei.tuke.sk` over SSH.

1. Coolify → **Keys & Tokens → Private Keys → + Add** → generate a key, copy the **public** key.
2. GitLab → the project → **Settings → Repository → Deploy keys** → paste it (read-only is enough).
   Adding a deploy key needs the *Maintainer* role. Without it, fork the project under your own
   GitLab username and deploy the fork.

## 2. Coolify resource
1. **Projects → + New project** (e.g. `classphere`) → open it → **+ New resource**.
2. Server: **student-w7** or **student-w8** (never `localhost`).
3. Source: **Private Git Repository (with Deploy Key)** →
   `git@git.kpi.fei.tuke.sk:<group-or-user>/smart-school-environment.git`, branch `main` (or yours).
4. Build pack: **Docker Compose**
   - Base Directory: `/`
   - Docker Compose Location: `/docker-compose.coolify.yml`

## 3. Environment variables (Coolify → Environment Variables)
| Variable | Required | Value |
|---|---|---|
| `SECRET_KEY` | yes | long random string (JWT signing), e.g. `python -c "import secrets;print(secrets.token_urlsafe(48))"` |
| `POSTGRES_PASSWORD` | yes | random, **letters and digits only** (it is put into a database URL) |
| `LLM_ENABLED` | no | `true` (default) / `false` = rule-based tips only, Ollama stays idle |
| `LLM_MODEL` | no | `qwen2.5:1.5b` (default, ~1 GB, ~2 GB RAM) or `qwen2.5:3b` (better, ~2 GB, ~4 GB RAM) |
| `SIMULATE_DEVICE` | no | `true` (default) = demo rooms without hardware |
| `MQTT_URL` | no | `mqtt://host:1883` for real devices |
| `LLM_LANGUAGE` | no | language of AI advice, default `English` |

Never commit these values to git.

## 4. Domain
On the **frontend** service → Domains: `https://<lastname>-classphere.student.kpi.fei.tuke.sk`
(one label before `.student…`, no extra dots). Turn on **Redirect HTTP to HTTPS**.
The other services get no domain.

## 5. Deploy
Click **Deploy**. First deployment:
- builds the backend and frontend images (a few minutes);
- the backend then **downloads the LLM model into the `ollama_models` volume** (1–2 GB, once).
  Until it finishes, recommendations are rule-based. Progress: backend logs or `/api/llm/status`.

Checks (from the TUKE network / VPN):
- `https://<domain>/` – the app
- `https://<domain>/health` – `{"status":"ok"}`
- `https://<domain>/api/llm/status?check=true` – `modelState: "ready"`, `modelAvailable: true`
- `https://<domain>/docs` – Swagger UI
- `https://<domain>/api/simulator/devices` – device ids to add as rooms in the UI

Auto-deploy on push: Coolify resource → **Webhooks** → add the GitLab push webhook
(see `kpi/student-paas-examples/a-push-webhook`). Don't combine it with a CI deploy job.

## Data
- PostgreSQL data and the model live in named volumes (`postgres_data`, `ollama_models`) and survive redeploys.
- Worker disks are not a backup: GitLab is the real copy of the project.

## Troubleshooting
| Problem | Fix |
|---|---|
| Deploy fails: `required variable SECRET_KEY / POSTGRES_PASSWORD` | set them in Environment Variables |
| 404 right after setting the domain | wait ~1 min, check Deployment Logs |
| 502 / blank page | Runtime Logs of `backend` and `frontend` |
| Backend restarts, `No module named 'psycopg'` | old image; redeploy (requirements now include `psycopg[binary]`) |
| `modelState: "pull_failed"` | the worker can't reach the internet / disk full; set `LLM_ENABLED=false` or ask KPI admins |
| AI advice slow (`aiStatus: "pending"`) | normal on a shared CPU: tips appear on the next refresh; use `qwen2.5:1.5b` |
| Changed `POSTGRES_PASSWORD` after the first deploy | PostgreSQL keeps the old one in its volume: revert, or delete the `postgres_data` volume (data loss) |

## Local test of the production setup
```bash
SECRET_KEY=dev POSTGRES_PASSWORD=dev docker compose -f docker-compose.coolify.yml up --build
docker compose -f docker-compose.coolify.yml exec frontend wget -qO- http://127.0.0.1/health
```
For development keep using `backend/docker-compose.yml` + `npm run dev` (see `backend/README.md`).
