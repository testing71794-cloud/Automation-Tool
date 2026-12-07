"""Mask secrets in log messages — never emit raw tokens or passwords."""
from __future__ import annotations

import logging
import re
from typing import Final

_BEARER: Final[re.Pattern[str]] = re.compile(
    r"(?i)(Bearer\s+)([A-Za-z0-9._\-]{8,})",
)
_FIGMA: Final[re.Pattern[str]] = re.compile(r"(?i)(figd_[A-Za-z0-9]{6,})")
_AI_KEYS: Final[re.Pattern[str]] = re.compile(r"(crsr_[A-Za-z0-9]{8,}|key_[A-Za-z0-9]{24,}|AIza[0-9A-Za-z_\-]{20,}|fernet:[A-Za-z0-9_\-=]{16,})")
_API_KEY_KV: Final[re.Pattern[str]] = re.compile(r'(?i)((?:"?api[_-]?key"?)\s*[:=]\s*"?)([^"\s,}]+)')
_AUTH_TOKEN: Final[re.Pattern[str]] = re.compile(
    r"(?i)((?:auth[_-]?token|access[_-]?token|registration[_-]?secret)\s*[:=]\s*)(\S+)",
)
_PASSWORD_JSON: Final[re.Pattern[str]] = re.compile(
    r'(?i)("password"\s*:\s*)"[^"]*"',
)
_MASK: Final[str] = "***"


def mask_secrets(text: str) -> str:
    """Return *text* with likely secrets replaced by a fixed mask."""
    if not text:
        return text
    out = _BEARER.sub(rf"\g<1>{_MASK}", text)
    out = _FIGMA.sub(_MASK, out)
    out = _AI_KEYS.sub(_MASK, out)
    out = _API_KEY_KV.sub(rf"\g<1>{_MASK}", out)
    out = _AUTH_TOKEN.sub(rf"\g<1>{_MASK}", out)
    out = _PASSWORD_JSON.sub(rf'\g<1>"{_MASK}"', out)
    return out


class SecretMaskingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            return True
        masked = mask_secrets(rendered)
        if masked != rendered:
            record.msg = masked
            record.args = ()
        return True


def install_secret_masking() -> None:
    """Attach masking to the root logger (idempotent)."""
    root = logging.getLogger()
    for filt in root.filters:
        if isinstance(filt, SecretMaskingFilter):
            return
    root.addFilter(SecretMaskingFilter())