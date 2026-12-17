# Deployment Guide

Environment template: [`data/config/.env.example`](../data/config/.env.example). Copy to `data/config/.env` (gitignored). `Start_Portal.bat` / `Start_Portal.sh` seeds from the example on first run.

**Mac migration:** see [`MAC_MIGRATION_CHECKLIST.md`](./MAC_MIGRATION_CHECKLIST.md) for data-safe cutover to a dedicated macOS portal host.

## Environment variables

| Variable | Purpose |
|----------|---------|
| `APP_ENV` | `local` (default), `staging`, or `production` — deployment posture |
| `DATABASE_URL` | SQLAlchemy URL; when set, wins over `PORTAL_DB_PATH` |
| `PORTAL_DB_PATH` | SQLite file path (relative → repo root) when `DATABASE_URL` is unset |
| `FIGMA_ACCESS_TOKEN` | Optional live Figma API token (never commit; UI masked storage also supported) |
| `AUTH_SECRET_KEY` | Session signing secret — **required** when `APP_ENV` is `staging` or `production`; local may omit (dev default) |
| `WORKER_REGISTRATION_SECRET` | Optional headless worker bootstrap (never commit or log) |
| `HOST` / `PORT` | Uvicorn bind (Docker sets `HOST=0.0.0.0`, `PORT=8000`) |

Default database: `data/portal.db` with no env overrides. No hardcoded machine paths when `DATABASE_URL` or `PORTAL_DB_PATH` is set.

### Docker Compose (local API shape)

Reproducible **API + static UI** image; optional **worker placeholder** (no real device farm in container).

| Step | Action |
|------|--------|
| Env | Copy [`docker/env.example`](../docker/env.example) → `docker/.env` (gitignored). For `APP_ENV=staging` or `production`, set `AUTH_SECRET_KEY`. You may also use existing `data/config/.env` — compose merges both when present. |
| Build & run | `docker compose up --build` |
| UI + API | http://localhost:8000 (Vite build served by FastAPI when `frontend/dist` is in the image) |
| Data | Host `./data` mounted at `/app/data` (SQLite, artifacts, backups) |
| Worker stub | `docker compose --profile worker up --build` — see [WORKER_GUIDE.md](./WORKER_GUIDE.md) |

No cloud provisioning, paid hosts, or external deploy from this guide — local containers only.

### Health checks

| Endpoint | Auth | Purpose |
|----------|------|---------|
| `GET /api/health` | Public | Liveness (`status`, `app`) |
| `GET /api/ping` | Public | Minimal ping |
| `GET /api/health/dependencies` | Public | Appium/adb/locator dependency probe (device host must reach Appium; may report failures inside Docker) |

Compose and the `Dockerfile` `HEALTHCHECK` use `/api/health`. After `docker compose up`, wait until the `api` service is **healthy** before smoke-testing login.

## Local (default)

### Dedicated macOS portal host (preferred for Android + iOS)

| Step | Action |
|------|--------|
| Setup | `./scripts/macos/setup_portal_host.sh` (Python, Node, adb, Appium, uiautomator2, xcuitest) |
| Manual | Xcode + WDA signing + trust USB devices |
| Start | `./Start_Portal.sh` |
| Stop | `./Stop_Portal.sh` |
| iOS URL | Empty or `http://127.0.0.1:4723` (remote Mac URL not required) |
| UI / API / Appium | http://127.0.0.1:5173 / `:8000` / `:4723` |
| Config | `data/config/.env` |

### Windows (optional)

| Step | Action |
|------|--------|
| Setup | `Setup_Windows.bat` (Python 3.11+, Node 20+, JDK, adb, Appium) |
| Start | `Start_Portal.bat` |
| Stop | `Stop_Portal.bat` |
| UI | http://127.0.0.1:5173 |
| API | http://127.0.0.1:8000 |
| Appium | http://127.0.0.1:4723 |
| Config | `data/config/.env` |
| iOS | Portal-wide remote Mac Appium URL + optional SSH (Settings) |

Back up SQLite before schema migrations (`migrations.py` also writes timestamped backups on mutate). Keep `data/suite_build/` under version control or backup — not excluded from dev.

### Backup / restore (`portal.db`)

**Backup** (manual, before upgrades):

- Windows: `powershell -File scripts\backup_portal_db.ps1`
- Unix: `bash scripts/backup_portal_db.sh`
- Or copy `data/portal.db` → `data/backups/portal_YYYYMMDD_HHMMSS.db`

**Restore** (only when you intend to roll back or clone an environment):

1. Stop the portal (`Stop_Portal.sh` / `Stop_Portal.bat` or stop uvicorn).
2. Copy the chosen backup over the active DB file (default `data/portal.db`, or the path from `PORTAL_DB_PATH` / `sqlite` segment of `DATABASE_URL`).
3. Start the portal; confirm API health and `SCHEMA_VERSION` in logs if migrating.

Do not auto-restore from `data/backups/` on startup — that is a deliberate operator action.

## Staging

- Copy repo + `data/` except secrets; restore DB from `data/backups/` only when staging needs a known dataset.
- Set `APP_ENV=staging` and production-like Figma token via env or UI (masked storage).
- Run backend with same `migrations.py` startup; verify `SCHEMA_VERSION`.

## Production

- Document host OS, device farm, and Mac iOS relay separately.
- Set `APP_ENV=production`; env: no committed tokens; restrict `data/` permissions.
- Rollback: restore `data/backups/*.db`; never delete sole backup before migrate.

### PostgreSQL (future)

The backend reads `DATABASE_URL`; PostgreSQL URLs (`postgresql+psycopg://…`) are reserved for a later migration pass. Local/dev remains SQLite. This guide does **not** provision cloud infrastructure — only document env and backup discipline until a server DB is implemented.

### Security notes (§28 alignment)

- `AUTH_SECRET_KEY` is enforced at settings load when `APP_ENV` is not `local`.
- Log output passes through a secret-masking filter (`app.log_sanitize`) for bearer tokens, Figma-style tokens, and password-shaped JSON.
- `POST /api/auth/login` is rate-limited in-memory (per client IP); use a reverse proxy for distributed rate limits in multi-instance deploys.

TLS, reverse proxy templates, and external monitoring remain **document-only** until explicit production approval.

## Deployment gates (Master Spec §31)

Do not expose the portal externally or claim production readiness until gates are satisfied with evidence:

| Gate | Meaning |
|------|---------|
| **1** | Local implementation complete |
| **2** | Local end-to-end verification successful |
| **3** | Isolated staging deployment and database migration rehearsal |
| **4** | Multi-user, worker, performance and security acceptance |
| **5** | Explicit production deployment approval |
| **6** | Controlled team rollout |

Docker Compose on a developer machine supports **Gate 1–2** rehearsal only. Gates **3–6** require deliberate staging/production steps, backups, and sign-off — not automated by this repo.