from __future__ import annotations

import os
import tempfile
from pathlib import Path

# Must run before any `app.*` import: the engine binds to DATABASE_URL at import time, and
# tests call drop_all(), which would otherwise wipe data/portal.db.
_TMP = Path(tempfile.mkdtemp(prefix="map_tests_"))
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'portal_test.db').as_posix()}"
os.environ.setdefault("APP_ENV", "local")
os.environ.setdefault("LOCAL_AUTH_BOOTSTRAP", "1")
os.environ.setdefault("BOOTSTRAP_ADMIN_EMAIL", "admin@test.local")
os.environ.setdefault("BOOTSTRAP_ADMIN_PASSWORD", "test-admin-pass")
os.environ["GEMINI_API_KEY"] = ""
os.environ["CURSOR_API_KEY"] = ""
os.environ.pop("AI_SECRET_KEY", None)
for _key in ("ARTIFACTS_DIR", "SCRIPTS_DIR", "REPORTS_DIR", "APPS_DIR", "IMPORTS_DIR", "BACKUPS_DIR", "DFD_DIR", "CONFIG_DIR", "REFERENCE_DOCS_DIR"):
    os.environ[_key] = str(_TMP / _key.lower())


def pytest_configure() -> None:
    from app.database import init_db

    from tests.test_helpers import ensure_test_admin

    init_db()
    ensure_test_admin()


def login_test_client(client, email: str = "admin@test.local", password: str = "test-admin-pass"):
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()
