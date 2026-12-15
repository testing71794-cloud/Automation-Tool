"""Centralized, provider-agnostic AI service.

``run_ai_task`` is the single entry point for every runtime AI call in the portal:
module enable check → isolation guard → cache (input hash + source versions) → Cursor models
(selected or "auto" chain; quota → next model) → optional Gemini fallback → pydantic validation +
locator-fabrication guard → ``ai_requests`` record (real usage only, sanitized diagnostics).
It never raises for provider problems; it returns an honest status the caller can surface.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import AiRequest, AiSetting
from app.services.ai import config_store
from app.services.ai.errors import (
    AiAuthError,
    AiCancelled,
    AiError,
    AiIsolationError,
    AiModelUnavailable,
    AiNotConfigured,
    AiOutputInvalid,
    AiQuotaExceeded,
    AiTimeout,
    AiTransientError,
    AiUnsupportedInput,
)
from app.services.ai import cancellation
from app.services.ai.guard import assert_safe_payload, reject_fabricated_locators
from app.services.ai.providers import CursorProvider, GeminiProvider, ProviderResult

SYSTEM_RULES = (
    "You are a stateless analysis function inside a mobile test-automation portal (Appium Python). "
    "Use ONLY the JSON INPUT below. You have no tools: do not read files, browse, or run commands. "
    "Never invent screens, UI element identifiers, locators, XPath, test IDs or accessibility IDs — "
    "locators come exclusively from Figma. Approved project evidence (Figma, approved DFD, approved "
    "requirements, approved QA answers, approved knowledge-base rules) outranks general knowledge; if "
    "evidence conflicts or is insufficient, say so explicitly so a QA clarification can be raised. "
    "Your output is a suggestion that requires QA approval. Respond with exactly ONE JSON object that "
    "validates against JSON_SCHEMA, with no prose and no markdown fences."
)

_sleep = time.sleep
_MODEL_CACHE: dict[str, tuple[float, list[str]]] = {}
_MODEL_CACHE_TTL_S = 600
AUTO_FALLBACK_MODELS = ["composer-2.5"]
MAX_AUTO_CHAIN = 3


@dataclass
class AiOutcome:
    status: str  # ok | cached | disabled | not_configured | quota_exhausted | invalid_output | failed | blocked
    module: str
    task: str
    data: dict[str, Any] | None = None
    provider: str | None = None
    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_total: int | None = None
    cost_cents: float | None = None
    usage_reported: bool = False
    request_id: int | None = None
    duration_ms: int | None = None
    message: str = ""
    fallback_trail: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in ("ok", "cached")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _extract_json(text: str | None) -> Any:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        raise AiOutputInvalid("AI response did not contain a JSON object.")
    try:
        return json.loads(raw[start : end + 1])
    except json.JSONDecodeError as exc:
        raise AiOutputInvalid(f"AI response was not valid JSON ({exc.msg}).") from exc


def build_prompt(instruction: str, schema: type[BaseModel], payload_json: str) -> str:
    schema_json = json.dumps(schema.model_json_schema(), separators=(",", ":"))
    return f"{SYSTEM_RULES}\n\nTASK: {instruction}\n\nJSON_SCHEMA: {schema_json}\n\nINPUT: {payload_json}"


RULES_CACHE_VERSION = "v16-nav-act-verify-2"


def cache_key_for(module: str, task: str, payload_json: str, schema: type[BaseModel],
                  source_versions: dict[str, Any] | None, image_hashes: list[str],
                  instruction: str | None = None) -> str:
    material = json.dumps(
        {
            "m": module,
            "t": task,
            "s": schema.__name__,
            "r": RULES_CACHE_VERSION,
            "ins": hashlib.sha256(instruction.encode("utf-8")).hexdigest()[:16] if instruction else None,
            "p": payload_json,
            "v": source_versions or {},
            "i": image_hashes,
        },
        sort_keys=True, default=str,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def cursor_model_chain(provider: CursorProvider, selected: str) -> list[str]:
    """Prefer selected/Composer 2.5 first, then fall back to other available Cursor-native models on quota/error."""
    now = time.monotonic()
    cache_key = f"cursor:{getattr(provider, 'api_key', '') or ''}:{id(provider) if type(provider).__name__ != 'CursorProvider' else 'real'}"
    cached = _MODEL_CACHE.get(cache_key)
    ids: list[str]
    if cached and now - cached[0] < _MODEL_CACHE_TTL_S:
        ids = cached[1]
    else:
        try:
            ids = [m["id"] for m in provider.list_models()]
        except AiError:
            ids = list(AUTO_FALLBACK_MODELS)
        _MODEL_CACHE[cache_key] = (now, ids)

    chain: list[str] = []
    if selected and selected != config_store.AUTO_MODEL:
        chain.append(selected)
    else:
        if config_store.PREFERRED_MODEL in ids or not ids:
            chain.append(config_store.PREFERRED_MODEL)
        chain.append(config_store.AUTO_MODEL)
    for mid in ids:
        if mid not in chain and mid not in ("auto-smart", "default") and len(chain) < MAX_AUTO_CHAIN:
            chain.append(mid)
    return chain or [config_store.PREFERRED_MODEL]


def _sanitize(msg: str, secrets: Iterable[str]) -> str:
    out = str(msg or "")[:1000]
    for s in secrets:
        if s and len(s) >= 6:
            out = out.replace(s, "[redacted]")
    return out


def _providers(db: Session) -> tuple[CursorProvider, GeminiProvider | None, list[str]]:
    """Enforce Cursor-only live portal AI routing (never fall back to Gemini or other external providers)."""
    cursor_key, _ = config_store.provider_key(db, "cursor")
    cursor = CursorProvider(cursor_key, timeout_s=settings.cursor_timeout_s)
    return cursor, None, [k for k in (cursor_key,) if k]


# Test hook: replace provider construction (mock Cursor / Gemini) without touching real SDKs.
provider_factory = _providers
PROVIDER_COOLDOWN_SECONDS = 600
_COOLDOWN_ERROR_CODES = ("provider_error", "quota_exceeded", "auth_failed")


def active_provider_cooldown(
    db: Session,
    *,
    cooldown_seconds: int = PROVIDER_COOLDOWN_SECONDS,
) -> AiRequest | None:
    """Return the recent provider-level failure if within cooldown and config wasn't updated after it."""
    if cooldown_seconds <= 0:
        return None
    recent = db.scalar(
        select(AiRequest)
        .where(
            AiRequest.status.in_(("failed", "quota_exhausted")),
            AiRequest.error_code.in_(_COOLDOWN_ERROR_CODES),
        )
        .order_by(AiRequest.id.desc())
        .limit(1)
    )
    if recent is None or recent.created_at is None:
        return None
    created = recent.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - created >= timedelta(seconds=cooldown_seconds):
        return None
    latest_setting_at = db.scalar(
        select(AiSetting.updated_at).order_by(AiSetting.updated_at.desc()).limit(1)
    )
    if latest_setting_at is not None:
        if latest_setting_at.tzinfo is None:
            latest_setting_at = latest_setting_at.replace(tzinfo=timezone.utc)
        if latest_setting_at > created:
            return None
    return recent


def run_ai_task(
    db: Session,
    *,
    project_id: int | None,
    module: str,
    task: str,
    instruction: str,
    payload: dict[str, Any],
    schema: type[BaseModel],
    images: list[tuple[bytes, str]] | None = None,
    source_versions: dict[str, Any] | None = None,
    allowed_locators: Iterable[str] | None = None,
    actor: str | None = None,
    job_id: int | None = None,
    use_cache: bool = True,
    respect_cooldown: bool | None = None,
) -> AiOutcome:
    images = images or []
    out = AiOutcome(status="failed", module=module, task=task)
    avail = config_store.module_availability(db, module)
    if not avail["available"]:
        out.status = "disabled" if "disabled" in (avail["reason"] or "") else "not_configured"
        out.message = avail["reason"] or ""
        return out
    cursor, gemini, secrets = provider_factory(db)
    try:
        payload_json = assert_safe_payload(payload, known_secrets=secrets)
    except AiIsolationError as exc:
        out.status, out.message = "blocked", str(exc)
        _record(db, out, project_id, None, False, 0, 0, None, actor, job_id, error=exc)
        return out
    image_hashes = [hashlib.sha256(b).hexdigest() for b, _ in images]
    key = cache_key_for(module, task, payload_json, schema, source_versions, image_hashes, instruction=instruction)
    if use_cache:
        hit = db.scalar(
            select(AiRequest)
            .where(AiRequest.cache_key == key, AiRequest.status == "ok", AiRequest.project_id == project_id)
            .order_by(AiRequest.id.desc())
        )
        if hit is not None and hit.response_json:
            out.status, out.data = "cached", json.loads(hit.response_json)
            out.provider, out.model = hit.provider, hit.model
            out.message = f"Reused cached AI result from request #{hit.id} (no tokens consumed)."
            _record(db, out, project_id, key, True, len(payload_json), len(images), None, actor, job_id)
            return out

    apply_cooldown = (provider_factory is _providers) if respect_cooldown is None else bool(respect_cooldown)
    if apply_cooldown and cursor.configured():
        recent_fail = active_provider_cooldown(db)
        if recent_fail is not None:
            out.status = "quota_exhausted" if recent_fail.error_code == "quota_exceeded" else "failed"
            prior_msg = _sanitize(recent_fail.error_message or recent_fail.error_code or "AI provider error", secrets)
            out.message = (
                f"AI provider paused during 10-minute cooldown after request #{recent_fail.id} "
                f"({recent_fail.error_code}: {prior_msg[:220]}). Update AI Settings or retry after cooldown."
            )
            return out

    prompt = build_prompt(instruction, schema, payload_json)
    attempts: list[tuple[Any, str | None]] = []
    if cursor.configured():
        for model in cursor_model_chain(cursor, config_store.get_config(db)["cursor_model"]):
            attempts.append((cursor, model))
    if not attempts:
        out.status, out.message = "not_configured", "Cursor API key is not configured."
        return out

    started = time.monotonic()
    total_tries = 0
    last_error: AiError | None = None
    quota_hit = False
    skip_provider: set[str] = set()
    stop_chain = False
    for provider, model in attempts:
        if stop_chain:
            break
        if provider.name in skip_provider:
            continue
        for attempt in range(settings.ai_max_retries + 1):
            total_tries += 1
            try:
                if cancellation.is_cancelled():
                    raise AiCancelled("AI request cancelled by user.")
                res: ProviderResult = provider.generate(prompt, model=model, images=images)
                raw = res.data if res.data is not None else _extract_json(res.text)
                if not isinstance(raw, dict):
                    raise AiOutputInvalid("AI response JSON must be an object.")
                reject_fabricated_locators(raw, allowed_locators)
                try:
                    data = schema.model_validate(raw).model_dump(by_alias=True)
                except ValidationError as exc:
                    raise AiOutputInvalid(f"AI output failed schema validation: {exc.errors()[:3]}") from exc
                out.status, out.data = "ok", data
                out.provider, out.model = res.provider, res.model
                out.tokens_in, out.tokens_out, out.tokens_total = res.tokens_in, res.tokens_out, res.tokens_total
                out.cost_cents, out.usage_reported = res.cost_cents, res.usage_reported
                out.fallback_trail.append({"provider": provider.name, "model": model, "result": "ok"})
                out.message = f"AI suggestion from {res.provider} ({res.model}) — requires QA approval."
                _record(db, out, project_id, key, False, len(payload_json), len(images),
                        int((time.monotonic() - started) * 1000), actor, job_id, attempts=total_tries, secrets=secrets)
                return out
            except (AiCancelled, AiTimeout) as exc:
                last_error, stop_chain = exc, True
                out.fallback_trail.append({"provider": provider.name, "model": model, "result": exc.code})
                break
            except AiTransientError as exc:
                last_error = exc
                out.fallback_trail.append({"provider": provider.name, "model": model, "result": exc.code})
                if attempt < settings.ai_max_retries:
                    _sleep(min(2 ** attempt, 8))
                    continue
                break
            except AiOutputInvalid as exc:
                last_error = exc
                out.fallback_trail.append({"provider": provider.name, "model": model, "result": exc.code,
                                           "detail": _sanitize(str(exc), secrets)[:200]})
                if attempt < 1:
                    continue
                break
            except AiQuotaExceeded as exc:
                last_error, quota_hit = exc, True
                out.fallback_trail.append({"provider": provider.name, "model": model, "result": exc.code})
                break
            except (AiModelUnavailable,) as exc:
                last_error = exc
                out.fallback_trail.append({"provider": provider.name, "model": model, "result": exc.code})
                break
            except (AiAuthError, AiNotConfigured, AiUnsupportedInput) as exc:
                last_error = exc
                out.fallback_trail.append({"provider": provider.name, "model": model, "result": exc.code})
                skip_provider.add(provider.name)
                break
            except AiError as exc:
                last_error = exc
                out.fallback_trail.append({"provider": provider.name, "model": model, "result": exc.code})
                break
    if isinstance(last_error, (AiCancelled, AiTimeout)):
        out.status = last_error.code
    elif isinstance(last_error, AiOutputInvalid):
        out.status = "invalid_output"
    elif quota_hit and all(t["result"] in ("quota_exhausted", "not_configured", "unsupported_input", "auth_failed")
                           for t in out.fallback_trail):
        out.status = "quota_exhausted"
    elif isinstance(last_error, AiUnsupportedInput):
        out.status = "not_configured"
    else:
        out.status = "failed"
    out.message = _sanitize(str(last_error) if last_error else "AI request failed", secrets)
    if out.status == "quota_exhausted":
        out.message += " — all configured models/providers are out of quota; progress saved, resume later or answer manually."
    _record(db, out, project_id, key, False, len(payload_json), len(images),
            int((time.monotonic() - started) * 1000), actor, job_id, error=last_error, attempts=total_tries, secrets=secrets)
    return out


def _record(db: Session, out: AiOutcome, project_id: int | None, key: str | None, cache_hit: bool,
            input_bytes: int, image_count: int, duration_ms: int | None, actor: str | None, job_id: int | None,
            *, error: Exception | None = None, attempts: int = 0, secrets: Iterable[str] = ()) -> None:
    out.duration_ms = duration_ms
    row = AiRequest(
        project_id=project_id, module=out.module, task=out.task, provider=out.provider, model=out.model,
        status="ok" if out.status == "ok" else out.status, cache_key=key, cache_hit=cache_hit, attempts=attempts,
        tokens_in=out.tokens_in, tokens_out=out.tokens_out, tokens_total=out.tokens_total, cost_cents=out.cost_cents,
        usage_reported=out.usage_reported, duration_ms=duration_ms, input_bytes=input_bytes, image_count=image_count,
        response_json=json.dumps(out.data, default=str) if out.status == "ok" and out.data is not None else None,
        error_code=getattr(error, "code", None) if error else None,
        error_message=_sanitize(str(error), secrets) if error else None,
        fallback_trail_json=json.dumps(out.fallback_trail) if out.fallback_trail else None,
        job_id=job_id, actor=actor,
    )
    db.add(row)
    db.commit()
    out.request_id = row.id


def usage_summary(db: Session, project_id: int | None = None) -> dict[str, Any]:
    from sqlalchemy import func

    stmt = select(
        AiRequest.provider, AiRequest.model, func.count(AiRequest.id),
        func.sum(AiRequest.tokens_in), func.sum(AiRequest.tokens_out), func.sum(AiRequest.tokens_total),
        func.sum(AiRequest.cost_cents),
    ).group_by(AiRequest.provider, AiRequest.model)
    if project_id is not None:
        stmt = stmt.where(AiRequest.project_id == project_id)
    rows = []
    for provider, model, n, tin, tout, ttot, cost in db.execute(stmt).all():
        rows.append({"provider": provider, "model": model, "requests": int(n),
                     "tokens_in": int(tin) if tin is not None else None,
                     "tokens_out": int(tout) if tout is not None else None,
                     "tokens_total": int(ttot) if ttot is not None else None,
                     "cost_cents": float(cost) if cost is not None else None})
    status_stmt = select(AiRequest.status, func.count(AiRequest.id)).group_by(AiRequest.status)
    if project_id is not None:
        status_stmt = status_stmt.where(AiRequest.project_id == project_id)
    by_status = {s: int(n) for s, n in db.execute(status_stmt).all()}
    return {
        "by_model": rows,
        "by_status": by_status,
        "note": "Token and cost values are shown only when the provider reported them (never estimated).",
    }


def serialize_request(r: AiRequest) -> dict[str, Any]:
    return {
        "id": r.id, "project_id": r.project_id, "module": r.module, "task": r.task, "provider": r.provider,
        "model": r.model, "status": r.status, "cache_hit": bool(r.cache_hit), "attempts": r.attempts,
        "tokens_in": r.tokens_in, "tokens_out": r.tokens_out, "tokens_total": r.tokens_total,
        "cost_cents": r.cost_cents, "usage_reported": bool(r.usage_reported), "duration_ms": r.duration_ms,
        "input_bytes": r.input_bytes, "image_count": r.image_count, "error_code": r.error_code,
        "error_message": r.error_message,
        "fallback_trail": json.loads(r.fallback_trail_json) if r.fallback_trail_json else [],
        "job_id": r.job_id, "actor": r.actor, "created_at": r.created_at.isoformat() if r.created_at else None,
    }
