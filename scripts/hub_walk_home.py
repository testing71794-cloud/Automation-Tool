"""Targeted Home-hub device walk for QA-1098 (authorized live run).

Uses Appium on ZA222RFQ75 / com.caglobal.hp.sprocket (noReset).
Captures Home, taps each hub candidate, records destination, returns via Back.
Writes artifacts under data/device_evidence/hub_walk_20261208/. Does NOT approve QA.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "device_evidence" / "hub_walk_20261208"
APPIUM = "http://127.0.0.1:4723"
PKG = "com.caglobal.hp.sprocket"
ACTIVITY = "com.hp.impulse.sprocket.MainActivity"
UDID = "ZA222RFQ75"
SID_FILE = OUT / "session.json"

# Hub labels / patterns to try from Home (content-desc or text, case-insensitive substring)
HUBS = [
    {"id": "ai_tools", "match": ["sprocket ai", "ai tools", "enhance with powerful ai"], "expect_family": "MS_07B / AI"},
    {"id": "quick_print_gallery", "match": ["quick print", "print photos from your gallery", "gallery"], "expect_family": "CR_02 / Gallery"},
    {"id": "photobooth", "match": ["photobooth", "photo booth"], "expect_family": "CR_09"},
    {"id": "photo_id", "match": ["photo id", "photoid"], "expect_family": "CR_10"},
    {"id": "tiles", "match": ["tiles", "tile"], "expect_family": "CR_08"},
    {"id": "collage", "match": ["collage"], "expect_family": "collage"},
    {"id": "devices", "match": ["devices", "my devices", "printer"], "expect_family": "DE_01"},
    {"id": "print_queue", "match": ["print queue", "queue"], "expect_family": "DE_03"},
    {"id": "video_frames", "match": ["video frame", "video"], "expect_family": "video"},
    {"id": "precut", "match": ["precut", "pre-cut", "sticker"], "expect_family": "precut"},
]

PERM_ALLOW = ("While using the app", "Only this time", "Allow", "Allow all", "ALLOW")
BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def _req(method: str, path: str, body=None, timeout: int = 180):
    r = requests.request(method, APPIUM + path, json=body, timeout=timeout)
    try:
        data = r.json()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"{method} {path} -> {r.status_code} {r.text[:300]}") from exc
    if r.status_code >= 400:
        raise RuntimeError(f"{method} {path} -> {r.status_code} {json.dumps(data.get('value'))[:400]}")
    return data.get("value")


def new_session() -> str:
    caps = {
        "platformName": "Android",
        "appium:automationName": "UiAutomator2",
        "appium:udid": UDID,
        "appium:deviceName": UDID,
        "appium:appPackage": PKG,
        "appium:appActivity": ACTIVITY,
        "appium:noReset": True,
        "appium:fullReset": False,
        "appium:autoGrantPermissions": False,
        "appium:newCommandTimeout": 900,
        "appium:disableWindowAnimation": True,
        "appium:ignoreHiddenApiPolicyError": True,
        "appium:skipServerInstallation": False,
        "appium:skipDeviceInitialization": False,
    }
    v = _req("POST", "/session", {"capabilities": {"alwaysMatch": caps, "firstMatch": [{}]}}, timeout=300)
    sid = v["sessionId"]
    SID_FILE.write_text(json.dumps({"sid": sid, "created": time.time()}), encoding="utf-8")
    return sid


def sid() -> str:
    return json.loads(SID_FILE.read_text(encoding="utf-8"))["sid"]


def s(path: str) -> str:
    return f"/session/{sid()}{path}"


def apply_settings() -> None:
    _req(
        "POST",
        s("/appium/settings"),
        {
            "settings": {
                "allowInvisibleElements": True,
                "ignoreUnimportantViews": False,
                "enableMultiWindows": True,
                "snapshotMaxDepth": 70,
            }
        },
    )


def source() -> str:
    return _req("GET", s("/source"))


def screenshot() -> bytes:
    return base64.b64decode(_req("GET", s("/screenshot")))


def activity() -> str:
    return str(_req("GET", s("/appium/device/current_activity")) or "")


def package() -> str:
    return str(_req("GET", s("/appium/device/current_package")) or "")


def back() -> None:
    _req("POST", s("/back"), {})


def execute(script: str, args=None):
    return _req("POST", s("/execute/sync"), {"script": script, "args": [args or {}]})


def tap_xy(x: float, y: float) -> None:
    execute("mobile: clickGesture", {"x": int(x), "y": int(y)})


def activate() -> None:
    execute("mobile: activateApp", {"appId": PKG})


def terminate() -> None:
    try:
        execute("mobile: terminateApp", {"appId": PKG})
    except Exception:  # noqa: BLE001
        pass


def quit_session() -> None:
    try:
        _req("DELETE", s(""))
    except Exception:  # noqa: BLE001
        pass
    if SID_FILE.exists():
        SID_FILE.unlink()


def parse(xml: str) -> list[dict]:
    root = ET.fromstring(xml.encode("utf-8"))
    out = []
    for i, n in enumerate(root.iter()):
        a = n.attrib
        if "bounds" not in a:
            continue
        m = BOUNDS_RE.match(a.get("bounds", ""))
        b = tuple(int(x) for x in m.groups()) if m else (0, 0, 0, 0)
        out.append(
            {
                "idx": i,
                "class": a.get("class", ""),
                "package": a.get("package", ""),
                "resource_id": a.get("resource-id", ""),
                "content_desc": a.get("content-desc", ""),
                "text": a.get("text", ""),
                "clickable": a.get("clickable", "false") == "true",
                "enabled": a.get("enabled", "true") == "true",
                "bounds": b,
            }
        )
    return out


def label(e: dict) -> str:
    return e["content_desc"] or e["text"] or (e["resource_id"].split(":id/")[-1] if e["resource_id"] else "")


def screen_sig(els: list[dict]) -> str:
    bits = []
    for e in els:
        if e["package"] != PKG:
            continue
        lab = label(e).strip()
        if lab:
            bits.append(lab[:40])
    blob = "|".join(bits[:40])
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def capture(tag: str, note: str = "") -> dict:
    xml = source()
    png = screenshot()
    els = parse(xml)
    sig = screen_sig(els)
    name = f"{tag}_{sig}"
    (OUT / f"{name}.xml").write_text(xml, encoding="utf-8")
    (OUT / f"{name}.png").write_bytes(png)
    app_els = [e for e in els if e["package"] == PKG]
    clickable = [
        {
            "label": label(e),
            "content_desc": e["content_desc"],
            "text": e["text"],
            "resource_id": e["resource_id"],
            "class": e["class"],
            "bounds": list(e["bounds"]),
            "clickable": e["clickable"],
        }
        for e in app_els
        if e["clickable"] and e["enabled"] and label(e)
    ]
    rec = {
        "tag": tag,
        "sig": sig,
        "name": name,
        "note": note,
        "at": datetime.now(timezone.utc).isoformat(),
        "package": package(),
        "activity": activity(),
        "xml": f"{name}.xml",
        "png": f"{name}.png",
        "clickable_labels": clickable[:80],
        "top_labels": [c["label"][:80] for c in clickable[:30]],
    }
    print(f"CAPTURE {tag} pkg={rec['package']} act={rec['activity']} sig={sig} labels={len(clickable)}")
    return rec


def find_by_substrings(els: list[dict], needles: list[str]) -> dict | None:
    low_needles = [n.lower() for n in needles]
    best = None
    best_score = -1
    for e in els:
        if e["package"] != PKG or not e["clickable"] or not e["enabled"]:
            continue
        lab = label(e).lower()
        if not lab:
            continue
        score = sum(1 for n in low_needles if n in lab)
        if score > best_score:
            best_score = score
            best = e
    return best if best_score > 0 else None


def dismiss_permissions(max_rounds: int = 4) -> None:
    for _ in range(max_rounds):
        els = parse(source())
        hit = None
        for e in els:
            lab = label(e)
            if lab in PERM_ALLOW and e["clickable"]:
                hit = e
                break
        if not hit:
            return
        b = hit["bounds"]
        print(f"PERM allow '{label(hit)}'")
        tap_xy((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        time.sleep(1.2)


def tap_label_substr(needles: list[str]) -> dict | None:
    els = parse(source())
    e = find_by_substrings(els, needles)
    if not e:
        return None
    b = e["bounds"]
    info = {"label": label(e), "content_desc": e["content_desc"], "text": e["text"],
            "resource_id": e["resource_id"], "bounds": list(b)}
    print(f"TAP {info['label'][:80]!r} rid={info['resource_id']!r}")
    tap_xy((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    time.sleep(2.0)
    dismiss_permissions()
    time.sleep(0.8)
    return info


def swipe(direction: str = "up") -> None:
    # scroll home content
    execute(
        "mobile: swipeGesture",
        {"left": 120, "top": 500, "width": 840, "height": 1200, "direction": direction, "percent": 0.75},
    )
    time.sleep(1.0)


def ensure_home(report: dict) -> dict:
    """Best-effort: reach Home / Create tab. Prefer Continue without Logging In from signup options."""
    dismiss_permissions()
    home = capture("home_initial", "state after activate")
    report["screens"].append(home)

    labels = " | ".join(home["top_labels"]).lower()
    if any(x in labels for x in ("quick print", "sprocket ai", "photobooth", "photo id", "create")):
        print("Already looks like Home")
        return home

    # Onboarding / splash carousel → Get Started
    for _ in range(5):
        if tap_label_substr(["get started"]):
            time.sleep(1.5)
            break
        swipe("left")
    dismiss_permissions()
    mid = capture("after_get_started", "post Get Started / signup options")
    report["screens"].append(mid)

    if tap_label_substr(["continue without logging in", "continue without", "sign up later"]):
        time.sleep(2.5)
        dismiss_permissions()
    home2 = capture("home_after_guest", "after guest continue")
    report["screens"].append(home2)
    return home2


def return_home(home_sig: str, report: dict) -> None:
    for i in range(6):
        dismiss_permissions()
        cur = capture(f"back_{i}", "returning toward home")
        report["screens"].append(cur)
        if cur["package"] != PKG:
            # left the app — reactivate
            activate()
            time.sleep(2)
            continue
        labels = " | ".join(cur["top_labels"]).lower()
        if cur["sig"] == home_sig or any(x in labels for x in ("quick print", "sprocket ai", "photobooth")):
            print("Back on Home-like screen")
            return
        back()
        time.sleep(1.0)
    activate()
    time.sleep(2.0)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    report = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "udid": UDID,
        "package": PKG,
        "app_version": "1.0.4",
        "authorization": "user authorized live app run 2026-12-08 (app installed, device attached)",
        "screens": [],
        "hub_results": [],
        "errors": [],
    }
    print("Starting Appium session…")
    new_session()
    apply_settings()
    terminate()
    time.sleep(1)
    activate()
    time.sleep(3)
    dismiss_permissions()

    try:
        home = ensure_home(report)
        home_sig = home["sig"]
        # Collect home clickables across a couple of scrolls
        home_labels: list[str] = []
        for scroll_i in range(3):
            snap = capture(f"home_scroll_{scroll_i}", f"home inventory scroll {scroll_i}")
            report["screens"].append(snap)
            home_labels.extend(snap["top_labels"])
            if scroll_i < 2:
                swipe("up")
        # scroll back up
        for _ in range(3):
            swipe("down")
        time.sleep(1)
        home = capture("home_ready", "home after inventory")
        report["screens"].append(home)
        home_sig = home["sig"]
        report["home_clickable_inventory"] = sorted(set(home_labels))

        for hub in HUBS:
            print(f"\n=== HUB {hub['id']} ===")
            # ensure visible: try current, then scroll
            action = None
            for attempt in range(4):
                action = tap_label_substr(hub["match"])
                if action:
                    break
                swipe("up" if attempt % 2 == 0 else "down")
            if not action:
                report["hub_results"].append({
                    "hub": hub["id"],
                    "status": "not_found_on_home",
                    "expect_family": hub["expect_family"],
                    "match": hub["match"],
                })
                print("NOT FOUND")
                # re-center home
                for _ in range(2):
                    swipe("down")
                continue
            time.sleep(1.5)
            dest = capture(f"hub_{hub['id']}", f"destination after {hub['id']}")
            report["screens"].append(dest)
            report["hub_results"].append({
                "hub": hub["id"],
                "status": "observed",
                "expect_family": hub["expect_family"],
                "action": action,
                "destination": {
                    "sig": dest["sig"],
                    "package": dest["package"],
                    "activity": dest["activity"],
                    "top_labels": dest["top_labels"][:20],
                    "xml": dest["xml"],
                    "png": dest["png"],
                },
            })
            return_home(home_sig, report)

        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        (OUT / "hub_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("\nWrote", OUT / "hub_report.json")
        print(json.dumps(report["hub_results"], indent=2))
        return 0
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(str(exc))
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        (OUT / "hub_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("FAILED:", exc)
        return 1
    finally:
        quit_session()


if __name__ == "__main__":
    raise SystemExit(main())
