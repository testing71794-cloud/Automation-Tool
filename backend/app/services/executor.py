from __future__ import annotations

import json
import queue
import re
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.automation.nav import (
    case_needs_dfd_nav,
    clear_nav_caches,
    dismiss_rate_app_if_present,
    is_instrumentation_dead,
    navigate_for_case,
    soft_recover_find,
)
from app.automation.session import SessionRequest, session_manager
from app.config import settings
from app.database import SessionLocal
from app.models import Execution, ExecutionResult, Locator, TestCase
from app.services.devices import (
    list_android_devices,
    pick_android_device,
    preflight,
    resolve_android_launch_activity,
)
from app.services.reports import generate_all_reports
from app.services.script_generator import generate_script_for_case

# Known launcher activity for the default Sprocket Sense package (ADB also resolves at runtime).
_KNOWN_ANDROID_ACTIVITIES = {
    "com.caglobal.hp.sprocket": "com.hp.impulse.sprocket.SplashScreen",
}

# Cases that cannot pass without printer / empty-printer fixture or missing mapped locators.
_BLOCKED_CASE_REASONS: dict[str, str] = {
    "SENSE-UI-0245": (
        "Blocked - DE_01G_No Printers Added requires Printer-tab empty state "
        "(no paired printers) and verified locators mapped in DB. "
        "No android locators are mapped yet; do not invent. Reach DE_01G with an "
        "empty-printer fixture, then import/verify locators before re-run."
    ),
    "SENSE-UI-0273": (
        "Blocked - CR_07C_Print State - In Queue requires a connected printer and "
        "an active print-queue job. No android locators are mapped yet; needs "
        "printer HW + print fixture before mapping and execution."
    ),
}

# Real transport / instrumentation failures only — NOT NoSuchElementError.
# Do not include bare "uiautomator2": Appium stack traces always mention
# appium-uiautomator2-driver, which falsely labeled missing elements as transient.
_TRANSIENT_FIND_MARKERS = (
    "socket hang up",
    "could not proxy",
    "connection reset",
    "instrumentation process is not running",
    "cannot be proxied",
    "cannot be proxied to uiautomator2",
    "uiautomator2 server is not running",
    "econnreset",
    "broken pipe",
)

_NOSUCH_ELEMENT_MARKERS = (
    "nosuchelement",
    "no such element",
    "an element could not be located",
)

_DATE_A11Y_RE = re.compile(
    r"^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2},\s+\d{4}$",
    re.I,
)


_log_subscribers: dict[str, list[queue.Queue]] = {}
_progress: dict[str, dict[str, Any]] = {}


def subscribe_logs(run_id: str, q: queue.Queue) -> None:
    _log_subscribers.setdefault(run_id, []).append(q)


def publish_log(run_id: str, message: str) -> None:
    entry = {"ts": datetime.now(timezone.utc).isoformat(), "message": message}
    _progress.setdefault(run_id, {}).setdefault("logs", []).append(entry)
    for q in _log_subscribers.get(run_id, []):
        try:
            q.put_nowait(entry)
        except Exception:
            pass


def get_progress(run_id: str) -> dict[str, Any]:
    return _progress.get(run_id, {})


def _aware_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _finalize_execution(db: Session, execution: Execution, run_id: str) -> None:
    """Mark run complete and write reports before Appium session teardown."""
    if execution.status in {"completed", "cancelled", "blocked", "error"} and execution.finished_at:
        return
    execution.finished_at = datetime.now(timezone.utc)
    started = _aware_utc(execution.started_at)
    if started:
        execution.duration_s = (execution.finished_at - started).total_seconds()
    if execution.status == "running":
        execution.status = "cancelled" if execution.cancel_requested else "completed"
    generate_all_reports(db, execution)
    _progress[run_id]["status"] = execution.status
    publish_log(run_id, f"Execution finished: {execution.status}")
    db.commit()


def _artifact_dir(run_id: str, case_id: str) -> Path:
    path = settings.artifacts_dir / run_id / case_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def _capture_artifacts(driver: Any, art: Path, prefix: str) -> tuple[str | None, str | None]:
    """Capture screenshot/XML with a hard timeout so teardown cannot hang forever."""
    shot = art / f"{prefix}.png"
    xml = art / f"{prefix}_page_source.xml"
    box: dict[str, Any] = {"shot": None, "src": None, "error": None}

    def _work() -> None:
        try:
            box["shot"] = driver.get_screenshot_as_png()
            box["src"] = driver.page_source
        except Exception as exc:  # noqa: BLE001
            box["error"] = str(exc)

    thread = threading.Thread(target=_work, daemon=True)
    thread.start()
    thread.join(timeout=10)
    if thread.is_alive():
        return None, None
    if box["shot"]:
        shot.write_bytes(box["shot"])
    if box["src"]:
        xml.write_text(box["src"], encoding="utf-8")
    return (str(shot) if box["shot"] else None, str(xml) if box["src"] else None)


def _write_fail_log(
    art: Path,
    *,
    case_id: str,
    status: str,
    message: str,
    steps: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
) -> str:
    """Write a human-readable fail/blocked log under the case artifact folder."""
    payload = {
        "case_id": case_id,
        "status": status,
        "message": message,
        "ts": datetime.now(timezone.utc).isoformat(),
        "steps": steps or [],
        "extra": extra or {},
    }
    log_path = art / "fail.log"
    lines = [
        f"case_id: {case_id}",
        f"status: {status}",
        f"ts: {payload['ts']}",
        f"message: {message}",
        "",
        "--- steps ---",
        json.dumps(steps or [], indent=2, ensure_ascii=False),
        "",
        "--- extra ---",
        json.dumps(extra or {}, indent=2, ensure_ascii=False),
        "",
    ]
    log_path.write_text("\n".join(lines), encoding="utf-8")
    (art / "result.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return str(log_path)


def _today_gallery_labels() -> set[str]:
    now = datetime.now()
    # Device labels use "Dec 04, 2026" (zero-padded day) or occasionally unpadded.
    return {
        now.strftime("%b %d, %Y"),
        f"{now.strftime('%b')} {now.day}, {now.year}",
    }


def _is_ephemeral_locator(loc: Locator) -> bool:
    """Skip permission-dialog and non-today gallery-date locators during assertions."""
    strategy = (loc.strategy or "").upper()
    value = loc.value or ""
    key = (loc.element_key or "").lower()
    if "permissioncontroller" in value.lower() or "permissioncontroller" in key:
        return True
    if strategy == "ACCESSIBILITY_ID" and _DATE_A11Y_RE.match(value.strip()):
        if value.strip() not in _today_gallery_labels():
            return True
    return False


def _assertion_locators(db: Session, project_id: int, case_id: str, platform: str) -> list[Locator]:
    """Stable verified/imported accessibility anchors first; drop ephemeral junk."""
    locs = [
        loc
        for loc in _project_locators(db, project_id, case_id, platform)
        if not _is_ephemeral_locator(loc)
        and (loc.verification_status or "").lower() in ("verified", "imported")
    ]
    # Prefer primary screen anchors for collage / AI tools when present.
    preferred_keys = {
        "SENSE-UI-0078": {
            "select_2_to_4_photos",
            "next",
            "1",
            "2",
            "3",
            "4",
            "recent",
            "dec_04_2026",
        },
        "SENSE-UI-0159": {
            "create_with_ai_tools",
            "title",
            "remove_background",
            "remove_object",
            "restore_photo",
            "enhance_photo",
            "fix_lighting",
            "upscale_photo",
            "image_to_image",
            "coming_soon",
            "more_ai_tools_are_on_their_way",
            "check_back_soon_for_more_ways_to_create_with_ai",
            "more_tab_1_of_3",
            "create_tab_2_of_3",
            "printer_tab_3_of_3",
        },
        # HM_01B hamburger / More menu (guest) — exclude Dialer/Chrome pollution
        # that discovery mis-labeled as more_tab (e.g. "Add to favorites").
        "SENSE-UI-0308": {
            "log_in",
            "settings",
            "app_settings",
            "support",
            "printer_help",
            "order_photo_paper",
            "visit_support_website",
            "legal_privacy",
        },
    }.get(case_id)
    if preferred_keys:
        narrowed: list[Locator] = []
        seen_vals: set[tuple[str, str]] = set()
        for loc in locs:
            base = (loc.element_key or "").split("__")[0].lower()
            if base not in preferred_keys and (loc.element_key or "").lower() not in preferred_keys:
                continue
            key = (loc.strategy.upper(), loc.value)
            if key in seen_vals:
                continue
            seen_vals.add(key)
            narrowed.append(loc)
        if narrowed:
            locs = narrowed
    locs.sort(key=lambda loc: 0 if loc.strategy.upper() == "ACCESSIBILITY_ID" else 1)
    return locs


def _project_locators(db: Session, project_id: int, case_id: str, platform: str) -> list[Locator]:
    rows = list(
        db.scalars(
            select(Locator).where(
                Locator.project_id == project_id,
                Locator.case_id == case_id,
                Locator.platform == platform,
            )
        ).all()
    )
    # Deduplicate by strategy+value so discovery clones do not inflate assertions.
    status_rank = {"verified": 0, "imported": 1, "discovered": 2}
    rows.sort(
        key=lambda loc: (
            status_rank.get((loc.verification_status or "").lower(), 9),
            0 if loc.strategy.upper() == "ACCESSIBILITY_ID" else 1,
            loc.id or 0,
        )
    )
    deduped: list[Locator] = []
    seen: set[tuple[str, str]] = set()
    for loc in rows:
        key = (loc.strategy.upper(), loc.value)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(loc)
    return deduped


def _normalize_app_activity(
    *,
    app_package: str | None,
    app_activity: str | None,
    device_udid: str | None,
) -> str | None:
    """Replace missing/generic MainActivity with the real launcher activity."""
    raw = (app_activity or "").strip()
    generic = (not raw) or raw in {".MainActivity", "MainActivity", ".mainactivity"}
    if not generic:
        return raw
    if app_package and app_package in _KNOWN_ANDROID_ACTIVITIES:
        return _KNOWN_ANDROID_ACTIVITIES[app_package]
    resolved = resolve_android_launch_activity(device_udid, app_package)
    return resolved or (raw or None)


def _has_locator(db: Session, project_id: int, case_id: str, platform: str) -> bool:
    """True only when the case has imported/verified assertion locators (same bar as script gen)."""
    return bool(_assertion_locators(db, project_id, case_id, platform))


def _project_case(db: Session, project_id: int, case_id: str) -> TestCase | None:
    return db.scalar(
        select(TestCase).where(TestCase.project_id == project_id, TestCase.case_id == case_id)
    )


def _find_locator(db: Session, project_id: int, case_id: str, platform: str, keys: list[str]) -> Locator | None:
    locs = _project_locators(db, project_id, case_id, platform)
    for key in keys:
        for loc in locs:
            if loc.element_key == key:
                return loc
    return locs[0] if locs else None


def _is_transient_find_error(message: str) -> bool:
    low = (message or "").lower()
    # Missing element is a hard assertion failure, never a transient proxy blip.
    if any(marker in low for marker in _NOSUCH_ELEMENT_MARKERS):
        return False
    return any(marker in low for marker in _TRANSIENT_FIND_MARKERS)


def _assert_locator(
    driver: Any,
    locator: Locator,
    timeout: float = 12,
    *,
    udid: str | None = None,
) -> tuple[bool, str, str]:
    from appium.webdriver.common.appiumby import AppiumBy
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC

    strategy_map = {
        "ACCESSIBILITY_ID": AppiumBy.ACCESSIBILITY_ID,
        "ID": AppiumBy.ID,
        "XPATH": AppiumBy.XPATH,
        "CLASS_NAME": AppiumBy.CLASS_NAME,
        "ANDROID_UIAUTOMATOR": AppiumBy.ANDROID_UIAUTOMATOR,
        "IOS_PREDICATE": AppiumBy.IOS_PREDICATE,
        "IOS_CLASS_CHAIN": AppiumBy.IOS_CLASS_CHAIN,
    }
    by = strategy_map.get(locator.strategy.upper())
    if not by:
        return False, locator.value, f"Unsupported strategy {locator.strategy}"

    attempts = 3
    last_message = ""
    for attempt in range(attempts):
        try:
            el = WebDriverWait(driver, timeout).until(EC.presence_of_element_located((by, locator.value)))
            actual = (
                el.get_attribute("contentDescription")
                or el.get_attribute("name")
                or el.text
                or locator.value
            )
            if not el.is_displayed():
                return False, actual or "", f"Element present but not displayed: {locator.element_key}"
            return True, actual or "", "OK"
        except Exception as exc:  # noqa: BLE001
            last_message = str(exc)
            if _is_transient_find_error(last_message) and attempt < attempts - 1:
                soft_recover_find(driver)
                if udid:
                    session_manager.soft_recover_android(udid)
                try:
                    dismiss_rate_app_if_present(driver, rounds=1)
                except Exception:
                    pass
                time.sleep(1.0 * (attempt + 1))
                continue
            break
    return False, "", last_message


def _swipe_left(driver: Any) -> None:
    if str(driver.capabilities.get("platformName", "")).lower() == "android":
        from app.automation.nav import window_size as _nav_window_size

        size = _nav_window_size(driver)
        driver.execute_script(
            "mobile: swipeGesture",
            {
                "left": int(size["width"] * 0.15),
                "top": int(size["height"] * 0.65) - 10,
                "width": int(size["width"] * 0.7),
                "height": 20,
                "direction": "left",
                "percent": 0.85,
            },
        )
    else:
        driver.execute_script("mobile: swipe", {"direction": "left"})
    time.sleep(0.8)


def _relaunch_splash(driver: Any, session_req: SessionRequest | None) -> None:
    """Relaunch SplashScreen after a mid-case Appium/UIA2 session recreate."""
    if session_req is None or not session_req.app_package:
        return
    package = session_req.app_package
    activity = session_req.app_activity
    clear_nav_caches()
    try:
        if activity:
            driver.execute_script(
                "mobile: startActivity",
                {"component": f"{package}/{activity}"},
            )
        else:
            driver.activate_app(package)
    except Exception:
        try:
            driver.activate_app(package)
        except Exception:
            pass
    time.sleep(2.0)
    try:
        dismiss_rate_app_if_present(driver)
    except Exception:
        pass


def _run_screen_case(
    db: Session,
    driver: Any,
    case: TestCase,
    platform: str,
    run_id: str,
    *,
    udid: str | None = None,
    skip_nav: bool = False,
    session_req: SessionRequest | None = None,
) -> dict[str, Any]:
    locators = _assertion_locators(db, case.project_id, case.case_id, platform)
    if not locators:
        art = _artifact_dir(run_id, case.case_id)
        message = _BLOCKED_CASE_REASONS.get(
            case.case_id, f"No {platform} locators mapped for {case.case_id}"
        )
        log_path = _write_fail_log(
            art,
            case_id=case.case_id,
            status="blocked",
            message=message,
            steps=[],
            extra={"failure_kind": "missing_locator"},
        )
        return {
            "status": "blocked",
            "failure_kind": "missing_locator",
            "message": message,
            "expected": case.expected_result,
            "actual": None,
            "log_path": log_path,
            "steps": [],
        }

    steps: list[dict[str, Any]] = []
    active_driver = driver
    # Optional Rate App on any home / tab entry — never required for pass.
    # Dead UIA2 must not be soft-skipped here: surface it into the nav recreate loop.
    pre_nav_dead: str | None = None
    try:
        dismiss_rate_app_if_present(active_driver)
        steps.append({"action": "dismiss_rate_app_if_present", "ok": True, "message": "optional"})
    except Exception as rate_exc:  # noqa: BLE001
        if is_instrumentation_dead(rate_exc):
            pre_nav_dead = str(rate_exc)
            steps.append(
                {
                    "action": "dismiss_rate_app_if_present",
                    "ok": False,
                    "message": f"instrumentation_dead: {rate_exc}",
                }
            )
        else:
            steps.append({"action": "dismiss_rate_app_if_present", "ok": True, "message": f"skipped: {rate_exc}"})
    if not skip_nav and case_needs_dfd_nav(case.case_id):
        nav_ok, nav_msg = False, ""
        # Up to 3 attempts: soft recover once, then up to 2 full session recreates.
        for nav_attempt in range(3):
            if pre_nav_dead and nav_attempt == 0 and session_req is not None:
                # Seed first loop iteration with the pre-nav dead signal so recreate runs.
                nav_ok, nav_msg = False, f"Navigation error for {case.case_id}: {pre_nav_dead}"
                pre_nav_dead = None
            else:
                nav_ok, nav_msg = navigate_for_case(active_driver, case.case_id)
            if nav_ok:
                break
            dead = is_instrumentation_dead(nav_msg)
            if dead and session_req is not None and nav_attempt < 2:
                steps.append(
                    {
                        "action": "dfd_navigate_session_recreate",
                        "ok": False,
                        "message": nav_msg,
                        "attempt": nav_attempt + 1,
                    }
                )
                publish_log(
                    run_id,
                    f"UiAutomator2 dead during DFD nav for {case.case_id}; "
                    f"recreating Appium session (attempt {nav_attempt + 1})",
                )
                try:
                    clear_nav_caches(active_driver)
                    active_driver = session_manager.recreate_driver(session_req)
                    _relaunch_splash(active_driver, session_req)
                    publish_log(run_id, "Appium session recreated; SplashScreen relaunched — retrying DFD nav")
                    time.sleep(1.0)
                    continue
                except Exception as recreate_exc:  # noqa: BLE001
                    steps.append(
                        {
                            "action": "dfd_navigate_session_recreate",
                            "ok": False,
                            "message": f"recreate failed: {recreate_exc}",
                        }
                    )
                    nav_msg = f"{nav_msg} | session recreate failed: {recreate_exc}"
                    break
            if (not dead) and _is_transient_find_error(nav_msg) and nav_attempt == 0:
                steps.append({"action": "dfd_navigate_soft_retry", "ok": False, "message": nav_msg})
                soft_recover_find(active_driver)
                if udid:
                    session_manager.soft_recover_android(udid)
                try:
                    dismiss_rate_app_if_present(active_driver, rounds=1)
                except Exception:
                    pass
                time.sleep(1.5)
                continue
            # Instrumentation dead but no session_req / attempts exhausted, or hard nav miss.
            break
        steps.append({"action": "dfd_navigate", "ok": nav_ok, "message": nav_msg})
        if not nav_ok:
            art = _artifact_dir(run_id, case.case_id)
            shot_path, xml_path = _capture_artifacts(active_driver, art, "failure")
            message = f"DFD navigation failed before assertions: {nav_msg}"
            log_path = _write_fail_log(
                art,
                case_id=case.case_id,
                status="failed",
                message=message,
                steps=steps,
                extra={"failure_kind": "navigation"},
            )
            return {
                "status": "failed",
                "failure_kind": "navigation",
                "message": message,
                "expected": case.expected_result,
                "actual": None,
                "screenshot_path": shot_path,
                "page_source_path": xml_path,
                "log_path": log_path,
                "steps": steps,
                "driver": active_driver,
            }

    # Home / feature screen may show Rate App again after nav — dismiss before asserts.
    try:
        dismiss_rate_app_if_present(active_driver)
    except Exception:
        pass

    for loc in locators:
        ok, actual, message = _assert_locator(active_driver, loc, udid=udid)
        steps.append(
            {
                "element": loc.element_key,
                "strategy": loc.strategy,
                "value": loc.value,
                "ok": ok,
                "actual": actual,
                "message": message,
            }
        )
        if not ok:
            art = _artifact_dir(run_id, case.case_id)
            shot_path, xml_path = _capture_artifacts(active_driver, art, "failure")
            fail_msg = f"{loc.element_key}: {message}"
            if _is_transient_find_error(message):
                fail_msg = (
                    f"{loc.element_key}: transient UiAutomator2/proxy error after retries — {message}"
                )
            log_path = _write_fail_log(
                art,
                case_id=case.case_id,
                status="failed",
                message=fail_msg,
                steps=steps,
                extra={"failure_kind": "assertion", "locator": loc.element_key},
            )
            return {
                "status": "failed",
                "failure_kind": "assertion",
                "message": fail_msg,
                "expected": loc.observed_content or case.expected_result,
                "actual": actual,
                "screenshot_path": shot_path,
                "page_source_path": xml_path,
                "log_path": log_path,
                "steps": steps,
                "driver": active_driver,
            }
    art = _artifact_dir(run_id, case.case_id)
    shot_path, xml_path = _capture_artifacts(active_driver, art, "pass")
    return {
        "status": "passed",
        "failure_kind": None,
        "message": f"All {len(locators)} locator assertions passed",
        "expected": case.expected_result,
        "actual": "matched",
        "screenshot_path": shot_path,
        "page_source_path": xml_path,
        "steps": steps,
        "driver": active_driver,
    }


def _run_onboarding_sequence(db: Session, driver: Any, case: TestCase, platform: str, run_id: str) -> dict[str, Any]:
    pages = [
        ("SENSE-UI-0003", ["welcome_title", "title"]),
        ("SENSE-UI-0004", ["title"]),
        ("SENSE-UI-0005", ["title"]),
        ("SENSE-UI-0006", ["title", "get_started"]),
    ]
    steps: list[dict[str, Any]] = []
    package = driver.capabilities.get("appPackage")
    if package:
        try:
            driver.terminate_app(package)
            time.sleep(0.5)
            driver.activate_app(package)
            time.sleep(2.0)
        except Exception as exc:  # noqa: BLE001
            return {
                "status": "error",
                "failure_kind": "infrastructure",
                "message": f"Failed to cold-launch app: {exc}",
                "expected": case.expected_result,
                "actual": None,
                "steps": steps,
            }

    for idx, (page_case, keys) in enumerate(pages):
        loc = _find_locator(db, case.project_id, page_case, platform, keys)
        if not loc:
            return {
                "status": "blocked",
                "failure_kind": "missing_locator",
                "message": f"Missing locator for onboarding page {page_case}",
                "expected": case.expected_result,
                "actual": None,
                "steps": steps,
            }
        ok, actual, message = _assert_locator(driver, loc)
        steps.append({"page": page_case, "element": loc.element_key, "ok": ok, "actual": actual, "message": message})
        if not ok:
            art = _artifact_dir(run_id, case.case_id)
            shot_path, xml_path = _capture_artifacts(driver, art, "failure")
            return {
                "status": "failed",
                "failure_kind": "assertion",
                "message": f"{page_case}/{loc.element_key}: {message}",
                "expected": loc.observed_content or case.expected_result,
                "actual": actual,
                "screenshot_path": shot_path,
                "page_source_path": xml_path,
                "steps": steps,
            }
        if idx < len(pages) - 1:
            _swipe_left(driver)
            steps.append({"action": "swipe_left", "ok": True})

    if case.case_id == "SENSE-E2E-002":
        cta = _find_locator(db, case.project_id, "SENSE-UI-0006", platform, ["get_started"])
        if cta:
            from appium.webdriver.common.appiumby import AppiumBy
            strategy_map = {
                "ACCESSIBILITY_ID": AppiumBy.ACCESSIBILITY_ID,
                "XPATH": AppiumBy.XPATH,
                "ID": AppiumBy.ID,
            }
            by = strategy_map.get(cta.strategy.upper(), AppiumBy.ACCESSIBILITY_ID)
            driver.find_element(by, cta.value).click()
            steps.append({"action": "tap_get_started", "ok": True})

    return {
        "status": "passed",
        "failure_kind": None,
        "message": "Onboarding 1–4 sequence verified",
        "expected": case.expected_result,
        "actual": "sequence matched",
        "steps": steps,
    }


def _select_cases(
    db: Session, project_id: int, case_ids: list[str], module: str | None, run_all: bool
) -> list[TestCase]:
    query = select(TestCase).where(TestCase.project_id == project_id)
    if case_ids:
        query = query.where(TestCase.case_id.in_(case_ids))
    elif module:
        query = query.where(TestCase.module == module)
    elif run_all:
        pass
    else:
        return []
    return list(db.scalars(query.order_by(TestCase.dfd_order, TestCase.serial_no, TestCase.case_id)).all())


def start_execution(
    db: Session,
    *,
    project_id: int,
    platform: str,
    case_ids: list[str],
    module: str | None,
    run_all: bool,
    device_udid: str | None,
    appium_url: str | None,
    app_package: str | None,
    app_activity: str | None,
    app_path: str | None,
    bundle_id: str | None,
) -> Execution:
    cases = _select_cases(db, project_id, case_ids, module, run_all)
    if not cases:
        raise ValueError("No test cases selected for execution")

    # Locator readiness for selected cases that are screen/e2e onboarding
    needed = [c.case_id for c in cases if c.case_id.startswith("SENSE-UI-000") or c.case_id.startswith("SENSE-E2E-00")]
    locator_ready = True
    for cid in needed:
        # For e2e onboarding, check page anchors
        if cid in {"SENSE-E2E-001", "SENSE-E2E-002"}:
            for page in ["SENSE-UI-0003", "SENSE-UI-0004", "SENSE-UI-0005", "SENSE-UI-0006"]:
                if not _has_locator(db, project_id, page, platform):
                    locator_ready = False
                    break
        else:
            if not _has_locator(db, project_id, cid, platform):
                # Not all cases require locators; only mark false when executing mapped onboarding UI cases
                if cid in {"SENSE-UI-0003", "SENSE-UI-0004", "SENSE-UI-0005", "SENSE-UI-0006"}:
                    locator_ready = False

    selected_udid = device_udid
    device_name = None
    os_version = None
    if platform == "android":
        devices = list_android_devices(app_package=app_package)
        chosen = pick_android_device(
            devices,
            preferred_udid=selected_udid,
            require_app_installed=bool(app_package) and not selected_udid,
        )
        if not chosen:
            if selected_udid:
                raise RuntimeError(f"Android device {selected_udid} is not connected")
            raise RuntimeError("No connected Android device detected")
        selected_udid = chosen.udid
        device_name = chosen.name
        os_version = chosen.os_version

    resolved_activity = (
        _normalize_app_activity(
            app_package=app_package, app_activity=app_activity, device_udid=selected_udid
        )
        if platform == "android"
        else app_activity
    )

    pf = preflight(
        platform=platform,
        device_udid=selected_udid,
        appium_url=appium_url,
        app_package=app_package,
        bundle_id=bundle_id,
        case_ids=[c.case_id for c in cases],
        locator_ready=locator_ready if needed else True,
    )

    run_id = uuid.uuid4().hex[:12]
    execution = Execution(
        project_id=project_id,
        run_id=run_id,
        platform=platform,
        device_udid=selected_udid,
        device_name=device_name,
        os_version=os_version,
        app_package=app_package or bundle_id,
        appium_url=appium_url or (
            settings.default_appium_url if platform == "android" else settings.ios_appium_url
        ),
        status="queued",
        total=len(cases),
        preflight_json=json.dumps([c.model_dump() for c in pf.checks]),
    )
    db.add(execution)
    db.flush()
    for case in cases:
        db.add(
            ExecutionResult(
                project_id=project_id, execution_id=execution.id, case_id=case.case_id, status="pending"
            )
        )
        # Ensure scripts exist for reporting/traceability
        generate_script_for_case(db, case, platform=platform)
    db.commit()
    db.refresh(execution)

    _progress[run_id] = {
        "status": "queued",
        "current": 0,
        "total": len(cases),
        "logs": [],
        "preflight_ok": pf.ok,
    }

    thread = threading.Thread(
        target=_execute_worker,
        kwargs={
            "execution_id": execution.id,
            "app_activity": resolved_activity,
            "app_path": app_path,
            "bundle_id": bundle_id,
            "preflight_ok": pf.ok,
            "preflight_checks": [c.model_dump() for c in pf.checks],
        },
        daemon=True,
    )
    thread.start()
    return execution


def _execute_worker(
    *,
    execution_id: int,
    app_activity: str | None,
    app_path: str | None,
    bundle_id: str | None,
    preflight_ok: bool,
    preflight_checks: list[dict[str, Any]],
) -> None:
    db = SessionLocal()
    try:
        execution = db.get(Execution, execution_id)
        assert execution is not None
        run_id = execution.run_id
        publish_log(run_id, "Execution worker started")
        for check in preflight_checks:
            publish_log(run_id, f"Preflight [{check['name']}]: {'OK' if check['ok'] else 'FAIL'} — {check['detail']}")

        if not preflight_ok:
            # Re-check at worker start; install detection can be briefly flaky on ADB.
            time.sleep(1.0)
            pf_live = preflight(
                platform=execution.platform,
                device_udid=execution.device_udid,
                appium_url=execution.appium_url,
                app_package=execution.app_package if execution.platform == "android" else None,
                bundle_id=bundle_id,
                case_ids=[r.case_id for r in execution.results],
            )
            preflight_ok = pf_live.ok
            preflight_checks = [c.model_dump() for c in pf_live.checks]
            for check in preflight_checks:
                publish_log(run_id, f"Preflight(retry) [{check['name']}]: {'OK' if check['ok'] else 'FAIL'} — {check['detail']}")

        if not preflight_ok:
            execution.status = "blocked"
            execution.started_at = datetime.now(timezone.utc)
            execution.finished_at = execution.started_at
            execution.duration_s = 0
            results = list(execution.results)
            for result in results:
                result.status = "blocked"
                result.failure_kind = "preflight"
                result.message = "Preflight checks failed; test not executed"
                result.finished_at = datetime.now(timezone.utc)
                case = _project_case(db, execution.project_id, result.case_id)
                if case:
                    if execution.platform == "android":
                        case.android_status = "blocked"
                    else:
                        case.ios_status = "blocked"
            execution.blocked = len(results)
            generate_all_reports(db, execution)
            publish_log(run_id, "Execution blocked by preflight failures")
            _progress[run_id]["status"] = "blocked"
            db.commit()
            return

        execution.status = "running"
        execution.started_at = datetime.now(timezone.utc)
        db.commit()
        _progress[run_id]["status"] = "running"

        effective_activity = app_activity
        if execution.platform == "android":
            effective_activity = _normalize_app_activity(
                app_package=execution.app_package,
                app_activity=app_activity,
                device_udid=execution.device_udid,
            )
            if effective_activity:
                publish_log(run_id, f"Using Android launch activity: {effective_activity}")

        req = SessionRequest(
            platform=execution.platform,
            appium_url=execution.appium_url or settings.default_appium_url,
            udid=execution.device_udid or "unknown",
            app_package=execution.app_package if execution.platform == "android" else None,
            app_activity=effective_activity,
            app_path=app_path,
            bundle_id=bundle_id,
            no_reset=True,
        )

        try:
            with session_manager.session(req) as driver:
                foreground = None
                try:
                    foreground = getattr(driver, "current_package", None)
                except Exception:
                    foreground = None
                publish_log(
                    run_id,
                    f"Appium session established on {execution.device_udid}"
                    + (f" (foreground={foreground})" if foreground else ""),
                )
                results = list(
                    db.scalars(
                        select(ExecutionResult)
                        .where(ExecutionResult.execution_id == execution.id)
                        .order_by(ExecutionResult.id)
                    ).all()
                )
                for index, result in enumerate(results, start=1):
                    db.refresh(execution)
                    if execution.cancel_requested:
                        result.status = "skipped"
                        result.failure_kind = "cancelled"
                        result.message = "Cancelled by user"
                        execution.skipped += 1
                        publish_log(run_id, f"Cancelled before {result.case_id}")
                        continue

                    case = _project_case(db, execution.project_id, result.case_id)
                    if not case:
                        result.status = "error"
                        result.failure_kind = "infrastructure"
                        result.message = "Test case missing from database"
                        execution.error_infra += 1
                        continue

                    # Recover dead UiAutomator2 / hung proxy before the next case.
                    try:
                        _ = driver.get_window_size()
                    except Exception as alive_exc:  # noqa: BLE001
                        publish_log(
                            run_id,
                            f"Session unhealthy before {case.case_id}; recreating Appium session ({alive_exc})",
                        )
                        try:
                            driver = session_manager.recreate_driver(req)
                            publish_log(run_id, "Appium session recreated")
                        except Exception as recreate_exc:  # noqa: BLE001
                            result.status = "error"
                            result.failure_kind = "infrastructure"
                            result.message = f"Failed to recreate Appium session: {recreate_exc}"
                            execution.error_infra += 1
                            publish_log(run_id, f"{case.case_id} → error (session recreate failed)")
                            db.commit()
                            continue

                    _progress[run_id]["current"] = index
                    _progress[run_id]["current_case"] = case.case_id
                    publish_log(run_id, f"[{index}/{execution.total}] Running {case.case_id}")
                    result.started_at = datetime.now(timezone.utc)
                    started = time.time()
                    # Optional Rate App after app foreground / between cases — never required.
                    try:
                        dismiss_rate_app_if_present(driver, rounds=1)
                    except Exception:
                        pass
                    try:
                        if case.case_id in {"SENSE-E2E-001", "SENSE-E2E-002"} or (
                            case.module and "Onboarding" in case.module and case.is_e2e_flow
                        ):
                            outcome = _run_onboarding_sequence(db, driver, case, execution.platform, run_id)
                        elif case.case_id in {"SENSE-UI-0003", "SENSE-UI-0004", "SENSE-UI-0005", "SENSE-UI-0006"}:
                            package = driver.capabilities.get("appPackage")
                            if package:
                                try:
                                    driver.terminate_app(package)
                                    time.sleep(0.5)
                                    driver.activate_app(package)
                                except Exception:
                                    pass
                            # Splash auto-advances to onboarding; wait for page 1 anchor.
                            anchor = _find_locator(
                                db,
                                execution.project_id,
                                "SENSE-UI-0003",
                                execution.platform,
                                ["welcome_title", "title"],
                            )
                            if anchor:
                                ok, _, message = _assert_locator(driver, anchor)
                                if not ok:
                                    outcome = {
                                        "status": "failed",
                                        "failure_kind": "assertion",
                                        "message": (
                                            "Onboarding Step 1 not reached after launch. "
                                            "App may already be past onboarding or requires a fresh fixture. "
                                            f"Detail: {message}"
                                        ),
                                        "expected": case.expected_result,
                                        "actual": None,
                                        "steps": [{"action": "wait_onboarding_1", "ok": False, "message": message}],
                                    }
                                    result.status = outcome["status"]
                                    result.failure_kind = outcome.get("failure_kind")
                                    result.message = outcome.get("message")
                                    result.expected = outcome.get("expected")
                                    result.actual = outcome.get("actual")
                                    result.step_results_json = json.dumps(outcome.get("steps") or [])
                                    result.duration_s = time.time() - started
                                    result.finished_at = datetime.now(timezone.utc)
                                    execution.failed += 1
                                    if execution.platform == "android":
                                        case.android_status = result.status
                                        case.last_android_run_at = result.finished_at
                                    else:
                                        case.ios_status = result.status
                                        case.last_ios_run_at = result.finished_at
                                    publish_log(run_id, f"{case.case_id} → {result.status}")
                                    db.commit()
                                    continue
                            page_index = {
                                "SENSE-UI-0003": 0,
                                "SENSE-UI-0004": 1,
                                "SENSE-UI-0005": 2,
                                "SENSE-UI-0006": 3,
                            }[case.case_id]
                            for _ in range(page_index):
                                _swipe_left(driver)
                            outcome = _run_screen_case(
                                db,
                                driver,
                                case,
                                execution.platform,
                                run_id,
                                udid=execution.device_udid,
                                skip_nav=True,
                                session_req=req,
                            )
                        else:
                            if not _has_locator(db, execution.project_id, case.case_id, execution.platform):
                                art = _artifact_dir(run_id, case.case_id)
                                message = _BLOCKED_CASE_REASONS.get(
                                    case.case_id,
                                    "Locators/requirements incomplete — not marked passed",
                                )
                                log_path = _write_fail_log(
                                    art,
                                    case_id=case.case_id,
                                    status="blocked",
                                    message=message,
                                    steps=[],
                                    extra={"failure_kind": "missing_locator"},
                                )
                                outcome = {
                                    "status": "blocked",
                                    "failure_kind": "missing_locator",
                                    "message": message,
                                    "expected": case.expected_result,
                                    "actual": None,
                                    "log_path": log_path,
                                    "steps": [],
                                }
                            else:
                                outcome = _run_screen_case(
                                    db,
                                    driver,
                                    case,
                                    execution.platform,
                                    run_id,
                                    udid=execution.device_udid,
                                    session_req=req,
                                )
                    except Exception as exc:  # noqa: BLE001
                        outcome = {
                            "status": "error",
                            "failure_kind": "infrastructure",
                            "message": f"{exc}\n{traceback.format_exc()}",
                            "expected": case.expected_result,
                            "actual": None,
                            "steps": [],
                        }

                    # Keep using a driver recreated mid-case (DFD nav recovery).
                    if outcome.get("driver") is not None:
                        driver = outcome["driver"]

                    result.status = outcome["status"]
                    result.failure_kind = outcome.get("failure_kind")
                    result.message = outcome.get("message")
                    result.expected = outcome.get("expected")
                    result.actual = outcome.get("actual")
                    result.screenshot_path = outcome.get("screenshot_path")
                    result.page_source_path = outcome.get("page_source_path")
                    result.step_results_json = json.dumps(outcome.get("steps") or [])
                    result.duration_s = time.time() - started
                    result.finished_at = datetime.now(timezone.utc)

                    if result.status == "passed":
                        execution.passed += 1
                    elif result.status == "failed":
                        execution.failed += 1
                    elif result.status == "blocked":
                        execution.blocked += 1
                    elif result.status == "skipped":
                        execution.skipped += 1
                    else:
                        execution.error_infra += 1

                    if execution.platform == "android":
                        case.android_status = result.status
                        case.last_android_run_at = result.finished_at
                    else:
                        case.ios_status = result.status
                        case.last_ios_run_at = result.finished_at

                    publish_log(run_id, f"{case.case_id} → {result.status}")
                    db.commit()
                # Finalize while session is still open so UI does not sit on "running"
                # if driver.quit() or instrumentation cleanup is slow.
                _finalize_execution(db, execution, run_id)
        except Exception as exc:  # noqa: BLE001
            publish_log(run_id, f"Session/infrastructure failure: {exc}")
            execution.status = "error"
            for result in execution.results:
                if result.status == "pending":
                    result.status = "error"
                    result.failure_kind = "infrastructure"
                    result.message = str(exc)
                    execution.error_infra += 1
                    case = _project_case(db, execution.project_id, result.case_id)
                    if case:
                        if execution.platform == "android":
                            case.android_status = "error"
                        else:
                            case.ios_status = "error"
            db.commit()
            _finalize_execution(db, execution, run_id)
    finally:
        db.close()


def request_cancel(db: Session, run_id: str) -> Execution | None:
    execution = db.scalar(select(Execution).where(Execution.run_id == run_id))
    if not execution:
        return None
    execution.cancel_requested = True
    db.commit()
    db.refresh(execution)
    publish_log(run_id, "Cancel requested")
    return execution
