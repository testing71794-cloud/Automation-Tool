from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.api.ai_routes import router as ai_router
from app.api.auth_routes import router as auth_router
from app.api.device_capture_routes import router as device_capture_router
from app.api.dfd_routes import router as dfd_router
from app.api.reference_doc_routes import router as reference_docs_router
from app.api.source_onboarding_routes import router as source_onboarding_router
from app.api.routes import router
from app.api.worker_routes import router as workers_router
from app.config import ensure_directories, settings
from app.database import init_db
from app.log_sanitize import install_secret_masking
from app.middleware.api_path_normalize import ApiPathNormalizeMiddleware
from app.middleware.login_rate_limit import LoginRateLimitMiddleware
from app.middleware.browser_origin import BrowserOriginMiddleware


def create_app() -> FastAPI:
    install_secret_masking()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    ensure_directories()
    init_db()
    app = FastAPI(title=settings.app_name, version="1.0.0")
    app.add_middleware(ApiPathNormalizeMiddleware)
    app.add_middleware(LoginRateLimitMiddleware)
    if settings.app_env != "local":
        app.add_middleware(BrowserOriginMiddleware, trusted_origins=settings.trusted_web_origins)
    local_ui_origins = [
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:4173",
        "http://localhost:4173",
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=local_ui_origins if settings.app_env == "local" else [],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.auth_secret_key,
        same_site="lax",
        https_only=settings.app_env != "local",
        max_age=60 * 60 * 24 * 14,
        path="/",
    )
    app.include_router(auth_router, prefix=settings.api_prefix)
    app.include_router(workers_router, prefix=settings.api_prefix)
    app.include_router(router, prefix=settings.api_prefix)
    app.include_router(dfd_router, prefix=settings.api_prefix)
    app.include_router(reference_docs_router, prefix=settings.api_prefix)
    app.include_router(device_capture_router, prefix=settings.api_prefix)
    app.include_router(ai_router, prefix=settings.api_prefix)
    app.include_router(source_onboarding_router, prefix=settings.api_prefix)

    from app.database import SessionLocal
    from app.services.ai.jobs import recover_interrupted_jobs

    with SessionLocal() as db:
        recover_interrupted_jobs(db)

    frontend_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if frontend_dist.exists():
        app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")

    @app.get("/api/ping")
    def ping() -> dict[str, str]:
        return {"pong": "ok"}

    return app


app = create_app()
