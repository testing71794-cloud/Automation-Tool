from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.log_sanitize import mask_secrets


def test_auth_secret_required_outside_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.delenv("AUTH_SECRET_KEY", raising=False)
    with pytest.raises(ValidationError, match="AUTH_SECRET_KEY"):
        Settings()


def test_auth_secret_local_default_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.delenv("AUTH_SECRET_KEY", raising=False)
    cfg = Settings()
    assert cfg.auth_secret_key


def test_mask_secrets_redacts_common_patterns() -> None:
    raw = (
        'Bearer abcdefghijklmnop '
        'figd_1234567890abcdef '
        '"password": "super-secret" '
        'access_token=sk-live-abcdef'
    )
    masked = mask_secrets(raw)
    assert "abcdefghijklmnop" not in masked
    assert "figd_1234567890abcdef" not in masked
    assert "super-secret" not in masked
    assert "sk-live-abcdef" not in masked
    assert "***" in masked


def test_settings_respects_explicit_auth_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_SECRET_KEY", "test-prod-secret-from-env")
    cfg = Settings()
    assert cfg.auth_secret_key == "test-prod-secret-from-env"