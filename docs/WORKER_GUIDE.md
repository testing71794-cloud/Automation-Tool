# Worker connection guide (stub)

Headless **worker agents** register with the portal API, send heartbeats, and expose device reservation hooks. This document is a connection stub — it does **not** provision cloud workers or change the protected execution engine.

## Base URL

- Local (bat): `http://127.0.0.1:8000/api`
- Docker Compose: `http://localhost:8000/api` (service name `api` → `http://api:8000/api` from other containers)

## Authentication

| Flow | How |
|------|-----|
| Operator UI session | Cookie session from `POST /api/auth/login` — requires `workers:register` permission for registration |
| Headless bootstrap | `X-Worker-Registration-Secret` header when `WORKER_REGISTRATION_SECRET` is set in env (never commit or log) |
| Worker calls | `Authorization: Bearer <worker_id>.<secret>` returned from registration |

## API surface (`/api/workers/*`)

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/api/workers/register` | Create worker + initial device list; returns `auth_token` |
| `POST` | `/api/workers/{worker_id}/heartbeat` | Liveness, capability and device refresh |
| `GET` | `/api/workers` | List registered workers (session + `workers:read`) |
| `POST` | `/api/workers/devices/{device_id}/reserve` | Hold device for a run |
| `POST` | `/api/workers/devices/{device_id}/release` | Release reservation |

Stale workers are flagged using `WORKER_HEARTBEAT_STALE_SECONDS` (default 90s).

## Docker Compose placeholder

`docker-compose.yml` defines an optional `worker` service under profile `worker`. It does not run automation yet — use it only to validate API reachability and env wiring:

```bash
docker compose --profile worker up --build
```

Replace the placeholder image/command with your worker process when implementing the agent.

## Related docs

- Deployment: [DEPLOYMENT_GUIDE.md](./DEPLOYMENT_GUIDE.md)
- API tests: `backend/tests/test_worker_registry.py`