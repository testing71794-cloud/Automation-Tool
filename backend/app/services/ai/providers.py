"""AI providers: Cursor SDK (primary) and Gemini REST (optional fallback).

Cursor runs are *local* SDK agents launched by the bundled ``cursor-sdk-bridge`` (no Cursor desktop
app needed). Each call is isolated: an empty temporary working directory, ``tools=[]`` (text-only,
no file/shell/MCP tools), no ambient settings (``setting_sources=[]``), no parent rules. The model
only sees the explicit prompt text and images passed in. Verified capabilities (cursor-sdk 1.5.x):
  * images: yes (``UserMessage(images=[SDKImage])``); PDF/documents: NOT supported → Gemini fallback
  * token usage: ``RunResult.usage`` when the runtime reports it (else None — never estimated)
  * cost: ``agent.get_usage().cost`` (local usage is gated per account; recorded only if returned)
  * model listing: ``Cursor.models.list()``; identity check: ``Cursor.me()`` (no run, zero tokens)
  * structured output: none native → strict JSON prompt + pydantic validation in the service
"""
from __future__ import annotations

import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from app.services.ai.errors import (
    AiAuthError,
    AiCancelled,
    AiError,
    AiModelUnavailable,
    AiNotConfigured,
    AiProviderError,
    AiQuotaExceeded,
    AiTimeout,
    AiTransientError,
    AiUnsupportedInput,
)

IMAGE_MIMES = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"}
_QUOTA_HINTS = ("quota", "usage limit", "rate limit", "credits", "insufficient", "exceeded", "429")


@dataclass
class ProviderResult:
    provider: str
    model: str | None
    text: str | None = None
    data: Any = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_total: int | None = None
    cost_cents: float | None = None
    usage_reported: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


def _cancel_quietly(run: Any) -> None:
    try:
        run.cancel()
    except Exception:  # noqa: BLE001 — best effort; the run may already be terminal
        pass


def wait_run(run: Any, timeout_s: float, poll_s: float = 0.5) -> Any:
    """``run.wait()`` bounded by ``timeout_s`` and the current request's cancel token."""
    from app.services.ai import cancellation

    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["result"] = run.wait()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    worker = threading.Thread(target=target, name="cursor-run-wait", daemon=True)
    worker.start()
    deadline = time.monotonic() + timeout_s
    while worker.is_alive():
        worker.join(poll_s)
        if not worker.is_alive():
            break
        if cancellation.is_cancelled():
            _cancel_quietly(run)
            raise AiCancelled("AI request cancelled by user; the Cursor run was cancelled.")
        if time.monotonic() >= deadline:
            _cancel_quietly(run)
            raise AiTimeout(f"Cursor run exceeded the {int(timeout_s)}s timeout and was cancelled.")
    if "error" in box:
        raise box["error"]
    return box["result"]


def _looks_like_quota(text: str | None) -> bool:
    low = (text or "").lower()
    return any(h in low for h in _QUOTA_HINTS)


class CursorProvider:
    name = "cursor"

    def __init__(self, api_key: str | None, timeout_s: int = 180):
        self.api_key = api_key
        self.timeout_s = timeout_s

    def configured(self) -> bool:
        return bool(self.api_key)

    @staticmethod
    def sdk_installed() -> bool:
        try:
            import cursor_sdk  # noqa: F401
        except ImportError:
            return False
        return True

    def _require(self):
        if not self.api_key:
            raise AiNotConfigured("Cursor API key is not configured.")
        try:
            import cursor_sdk
        except ImportError as exc:
            raise AiNotConfigured("cursor-sdk is not installed in the backend environment (pip install cursor-sdk).") from exc
        return cursor_sdk

    def _client(self):
        """Portal-owned isolated bridge client (Windows-safe discovery, empty workspace)."""
        from app.services.ai import sdk_compat

        try:
            return sdk_compat.isolated_client()
        except Exception as exc:  # noqa: BLE001
            sdk_compat.reset_client()
            raise self._map_error(exc) from exc

    def _sanitize(self, text: str) -> str:
        text = str(text or "")
        if self.api_key:
            text = text.replace(self.api_key, "<redacted>")
        from app.services.ai.guard import scrub_text

        return scrub_text(text, 400)

    def _map_error(self, exc: Exception) -> Exception:
        sdk = self._require()
        msg = self._sanitize(getattr(exc, "message", None) or exc)
        if isinstance(exc, sdk.RateLimitError):
            return AiQuotaExceeded(f"Cursor rate/usage limit: {msg}", getattr(exc, "retry_after", None))
        if isinstance(exc, (sdk.AuthenticationError, sdk.PermissionDeniedError)):
            return AiAuthError(f"Cursor API key rejected (invalid, expired or lacking permission): {msg}")
        if isinstance(exc, sdk.ConfigurationError):
            return AiModelUnavailable(f"Cursor model/config rejected: {msg}")
        if isinstance(exc, (sdk.NetworkError, sdk.APITimeoutError)):
            return AiTransientError(f"Cursor network error (check internet/proxy): {msg}")
        if isinstance(exc, sdk.FeatureUnavailableError):
            return AiProviderError(f"Cursor feature unavailable for this account: {msg}")
        if type(exc) is sdk.CursorSDKError and getattr(exc, "status", None) is None and not _looks_like_quota(msg):
            from app.services.ai import sdk_compat

            sdk_compat.reset_client()
            return AiProviderError(f"Cursor SDK bridge failed: {msg}")
        if isinstance(exc, sdk.CursorAgentError):
            if _looks_like_quota(msg):
                return AiQuotaExceeded(f"Cursor usage limit / credits exhausted: {msg}", getattr(exc, "retry_after", None))
            if getattr(exc, "is_retryable", False):
                return AiTransientError(f"Cursor transient error: {msg}")
            return AiProviderError(f"Cursor error: {msg}")
        return AiProviderError(f"Cursor SDK call failed ({type(exc).__name__}): {msg}")

    def list_models(self) -> list[dict[str, Any]]:
        sdk = self._require()
        client = self._client()
        try:
            models = sdk.Cursor.models.list(client=client, api_key=self.api_key)
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc
        return [
            {"id": m.id, "display_name": getattr(m, "display_name", m.id), "description": getattr(m, "description", "") or ""}
            for m in models
        ]

    def test_connection(self) -> dict[str, Any]:
        """Identity + model catalog only — does not start an agent run, consumes no model tokens."""
        sdk = self._require()
        client = self._client()
        try:
            me = sdk.Cursor.me(client=client, api_key=self.api_key)
        except Exception as exc:  # noqa: BLE001
            raise self._map_error(exc) from exc
        models = self.list_models()
        return {"api_key_name": getattr(me, "api_key_name", None), "models": models}

    def generate(self, prompt: str, *, model: str, images: list[tuple[bytes, str]] | None = None) -> ProviderResult:
        sdk = self._require()
        images = images or []
        for _, mime in images:
            if mime.lower() not in IMAGE_MIMES:
                raise AiUnsupportedInput(f"Cursor SDK accepts images only (got {mime}); documents/PDF are not supported.")
        from cursor_sdk import AgentOptions, LocalAgentOptions, SDKImage, UserMessage

        message = UserMessage(text=prompt, images=[SDKImage.from_data(b, m) for b, m in images] or None)
        client = self._client()
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="portal-ai-") as empty_cwd:
            options = AgentOptions(
                model=model,
                api_key=self.api_key,
                name="portal-runtime-analysis",
                tools=[],
                local=LocalAgentOptions(cwd=empty_cwd, setting_sources=[], load_parent_rules=False),
            )
            try:
                with sdk.Agent.create(options, client=client) as agent:
                    run = agent.send(message)
                    result = wait_run(run, self.timeout_s)
                    cost = None
                    if result.status == "finished":
                        try:
                            usage = agent.get_usage(run_id=None)
                            if getattr(usage, "cost", None) is not None:
                                cost = float(usage.cost.charged_cents)
                        except Exception:  # noqa: BLE001 — usage endpoint gated per account
                            cost = None
            except AiError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise self._map_error(exc) from exc
        if result.status != "finished":
            detail = f"{result.error_code or ''} {result.error_message or ''}".strip() or result.status
            if _looks_like_quota(detail):
                raise AiQuotaExceeded(f"Cursor run stopped: {detail[:300]}")
            raise AiProviderError(f"Cursor run {result.status}: {detail[:300]}")
        usage = result.usage
        used_model = getattr(result.model, "id", None) or model
        return ProviderResult(
            provider=self.name,
            model=used_model,
            text=result.result,
            tokens_in=usage.input_tokens if usage else None,
            tokens_out=usage.output_tokens if usage else None,
            tokens_total=usage.total_tokens if usage else None,
            cost_cents=cost,
            usage_reported=usage is not None,
            meta={"duration_ms": int((time.monotonic() - started) * 1000), "run_id": result.id},
        )


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str | None, key_source: str = "environment"):
        self.api_key = api_key
        self.key_source = key_source

    def configured(self) -> bool:
        return bool(self.api_key)

    def generate(self, prompt: str, *, model: str | None = None, images: list[tuple[bytes, str]] | None = None) -> ProviderResult:
        from app.services import gemini_client

        if not self.api_key:
            raise AiNotConfigured("Gemini API key is not configured.")
        images = images or []
        if len(images) > 1:
            raise AiUnsupportedInput("Gemini fallback accepts a single inline file per request.")
        kwargs: dict[str, Any] = {"inline_file": images[0] if images else None}
        if self.key_source == "portal_settings":
            kwargs["api_key"] = self.api_key
        try:
            resp = gemini_client.generate_json(prompt, **kwargs)
        except gemini_client.GeminiUnavailable as exc:
            raise AiNotConfigured(str(exc)) from exc
        except gemini_client.GeminiError as exc:
            if _looks_like_quota(str(exc)):
                raise AiQuotaExceeded(str(exc)) from exc
            raise AiProviderError(str(exc)) from exc
        reported = bool(resp.get("tokens_total") or resp.get("tokens_in") or resp.get("tokens_out"))
        return ProviderResult(
            provider=self.name,
            model=resp.get("model"),
            data=resp.get("data"),
            tokens_in=resp.get("tokens_in") if reported else None,
            tokens_out=resp.get("tokens_out") if reported else None,
            tokens_total=resp.get("tokens_total") if reported else None,
            usage_reported=reported,
        )
