"""Provider-agnostic AI error taxonomy (messages never contain secrets)."""
from __future__ import annotations


class AiError(RuntimeError):
    code = "ai_error"
    retryable = False


class AiNotConfigured(AiError):
    code = "not_configured"


class AiAuthError(AiError):
    code = "auth_failed"


class AiQuotaExceeded(AiError):
    """Rate limit / usage limit / credits exhausted — switch model or provider, keep progress."""

    code = "quota_exhausted"

    def __init__(self, message: str, retry_after: str | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class AiModelUnavailable(AiError):
    code = "model_unavailable"


class AiUnsupportedInput(AiError):
    """Provider cannot accept this input type (e.g. PDF on Cursor) — try the next provider."""

    code = "unsupported_input"


class AiTransientError(AiError):
    code = "transient"
    retryable = True


class AiProviderError(AiError):
    code = "provider_error"


class AiOutputInvalid(AiError):
    code = "invalid_output"


class AiIsolationError(AiError):
    """Payload contained forbidden content (secrets, repo/DB paths) — never sent to a provider."""

    code = "isolation_violation"


class AiCancelled(AiError):
    code = "cancelled"


class AiTimeout(AiError):
    """Provider run exceeded the configured timeout; the run is cancelled and the chain stops (no token burn)."""

    code = "timeout"
