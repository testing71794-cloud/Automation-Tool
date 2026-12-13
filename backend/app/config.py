from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Self

from pydantic import model_validator
from pydantic_settings import BaseSettings


ROOT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT_DIR / "data"
_DEFAULT_SQLITE_URL = f"sqlite:///{(DATA_DIR / 'portal.db').as_posix()}"


class Settings(BaseSettings):
    app_name: str = "Mobile Automation Portal"
    api_prefix: str = "/api"
    host: str = "127.0.0.1"
    port: int = 8000
    app_env: Literal["local", "staging", "production"] = "local"
    # Full SQLAlchemy URL (sqlite or future PostgreSQL). Env: DATABASE_URL
    database_url: str = _DEFAULT_SQLITE_URL
    # SQLite file path when DATABASE_URL is unset. Env: PORTAL_DB_PATH (relative paths → repo root)
    portal_db_path: Path | None = None
    artifacts_dir: Path = DATA_DIR / "artifacts"
    scripts_dir: Path = DATA_DIR / "scripts"
    reports_dir: Path = DATA_DIR / "reports"
    apps_dir: Path = DATA_DIR / "apps"
    imports_dir: Path = DATA_DIR / "imports"
    config_dir: Path = DATA_DIR / "config"
    backups_dir: Path = DATA_DIR / "backups"
    # When False (default), schema migrations and hard-delete do not copy portal.db unless
    # PORTAL_AUTOMATIC_SQLITE_BACKUP=1 or an API explicitly requests create_backup=true.
    # DFD uploads: data/dfd/<project_slug>/<version>/ (env: DFD_DIR, DFD_MAX_UPLOAD_MB)
    dfd_dir: Path = DATA_DIR / "dfd"
    dfd_max_upload_mb: int = 20
    # Figma export references (PDF/PNG/JPG/ZIP): data/reference_docs/<project_slug>/figma_exports/
    # (env: REFERENCE_DOCS_DIR, REFERENCE_DOCS_MAX_UPLOAD_MB — Figma canvas PDFs can exceed 200 MB)
    reference_docs_dir: Path = DATA_DIR / "reference_docs"
    reference_docs_max_upload_mb: int = 400
    # Runtime AI: Cursor SDK is the primary provider; Gemini is an optional fallback. Keys are never
    # logged or returned. Env: CURSOR_API_KEY, CURSOR_MODEL ("auto" = best available), CURSOR_TIMEOUT_S,
    # AI_SECRET_KEY (Fernet key for keys saved from the UI; else data/config/ai_secret.key).
    cursor_api_key: str | None = None
    cursor_model: str = "auto"
    cursor_timeout_s: int = 180
    ai_secret_key: str | None = None
    ai_max_retries: int = 2
    ai_max_input_kb: int = 256
    # Env: GEMINI_API_KEY, GEMINI_MODEL, GEMINI_FALLBACK_MODELS (comma-separated), GEMINI_TIMEOUT_S
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    gemini_fallback_models: str = "gemini-2.0-flash"
    gemini_timeout_s: int = 90
    default_project_name: str = "HP Sprocket Sense"
    default_project_app_package: str = "com.caglobal.hp.sprocket"
    default_appium_url: str = "http://127.0.0.1:4723"
    ios_appium_url: str = "http://127.0.0.1:4723"
    android_system_port_base: int = 8200
    ios_wda_local_port_base: int = 8100
    session_startup_timeout_s: int = 120
    command_timeout_s: int = 60
    recovery_attempts: int = 2
    # Figma personal access token — never commit; never log. Env: FIGMA_ACCESS_TOKEN
    figma_access_token: str | None = None
    # Session signing — required outside local; env: AUTH_SECRET_KEY
    auth_secret_key: str = ""
    # Exact HTTPS origins for trusted browser requests; comma separated.
    trusted_web_origins: str = ""
    # Optional LOCAL-ONLY bootstrap (never enable in production). Env: LOCAL_AUTH_BOOTSTRAP=1
    local_auth_bootstrap: bool = False
    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None
    # Optional headless worker self-registration (env: WORKER_REGISTRATION_SECRET). Never log.
    worker_registration_secret: str | None = None
    worker_heartbeat_stale_seconds: int = 90

    class Config:
        env_file = str(DATA_DIR / "config" / ".env")
        extra = "ignore"

    @model_validator(mode="after")
    def _resolve_database_url(self) -> Self:
        if os.environ.get("DATABASE_URL"):
            return self
        if self.portal_db_path is not None:
            p = Path(self.portal_db_path)
            if not p.is_absolute():
                p = (ROOT_DIR / p).resolve()
            object.__setattr__(self, "database_url", f"sqlite:///{p.as_posix()}")
        return self

    @model_validator(mode="after")
    def _resolve_auth_secret(self) -> Self:
        if self.auth_secret_key:
            return self
        if self.app_env == "local":
            object.__setattr__(self, "auth_secret_key", "local-dev-only-set-AUTH_SECRET_KEY")
            return self
        raise ValueError("AUTH_SECRET_KEY must be set when APP_ENV is not local")


settings = Settings()


def ensure_directories() -> None:
    for path in (
        settings.artifacts_dir,
        settings.scripts_dir,
        settings.reports_dir,
        settings.apps_dir,
        settings.imports_dir,
        settings.config_dir,
        settings.backups_dir,
        settings.dfd_dir,
        settings.reference_docs_dir,
    ):
        path.mkdir(parents=True, exist_ok=True)
