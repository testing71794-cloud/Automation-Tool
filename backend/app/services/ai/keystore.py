"""Encrypted storage for AI provider keys (Fernet). Values are never logged or returned."""
from __future__ import annotations

import os
from pathlib import Path

from app.config import settings


def _key_path() -> Path:
    return settings.config_dir / "ai_secret.key"


def _fernet():
    from cryptography.fernet import Fernet

    env_key = (settings.ai_secret_key or "").strip()
    if env_key:
        return Fernet(env_key.encode("ascii"))
    path = _key_path()
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(Fernet.generate_key())
    return Fernet(path.read_bytes().strip())


def encrypt_secret(value: str) -> str:
    return "fernet:" + _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(stored: str | None) -> str | None:
    if not stored or not stored.startswith("fernet:"):
        return None
    try:
        return _fernet().decrypt(stored[len("fernet:"):].encode("ascii")).decode("utf-8")
    except Exception:
        return None


def mask_secret(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip()
    if len(text) <= 8:
        return "••••"
    return f"{text[:4]}••••••••{text[-4:]}"
