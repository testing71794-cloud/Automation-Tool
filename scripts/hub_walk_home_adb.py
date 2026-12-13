"""ADB-only Home hub walk (no Appium) for QA-1098 when port 4723 is contested.

Authorized live run on ZA222RFQ75 / com.caglobal.hp.sprocket.
Uses `uiautomator dump` + `input tap` / `input swipe`. Does NOT approve QA.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "device_evidence" / "hub_walk_20261208"
PKG = "com.caglobal.hp.sprocket"
UDID = "ZA222RFQ75"
ADB = ["adb", "-s", UDID]
BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")

HUBS = [
    {"id": "ai_tools", "match": ["sprocket ai", "ai tools", "enhance with powerful ai"], "expect_family": "MS_07B / AI"},
    {"id": "quick_print_gallery", "match": ["quick print", "print photos from your gallery", "gallery"], "expect_family": "CR_02 / Gallery"},
    {"id": "photobooth", "match": ["photobooth", "photo booth"], "expect_family": "CR_09"},
    {"id": "photo_id", "match": ["photo id", "photoid"], "expect_family": "CR_10"},
    {"id": "tiles", "match": ["tiles", "tile module"], "expect_family": "CR_08"},
    {"id": "collage", "match": ["collage"], "expect_family": "collage"},
    {"id": "devices", "match": ["devices", "my devices"], "expect_family": "DE_01"},
    {"id": "print_queue", "match": ["print queue"], "expect_family": "DE_03"},
    {"id": "video_frames", "match": ["video frame", "videos"], "expect_family": "video"},
    {"id": "precut", "match": ["precut", "pre-cut", "stickers"], "expect_family": "precut"},
]

PERM_ALLOW = ("While using the app", "Only this time", "Allow", "Allow all", "ALLOW")


def run(args: list[str], timeout: int = 60) -> str:
    p = subprocess.run(ADB + args, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"adb {args} -> {p.returncode}: {(p.stderr or p.stdout)[:400]}")
    return p.stdout or ""


def run_ok(args: list[str], timeout: int = 60) -> str:
    p = subprocess.run(ADB + args, capture_output=True, text=True, timeout=timeout)
    return (p.stdout or "") + (p.stderr or "")


def foreground() -> tuple[str, str]:
    out = run_ok(["shell", "dumpsys", "window"], timeout=30)
    m = re.search(r"mCurrentFocus=Window\{[^ ]+ ([^/]+)/([^\} ]+)", out)
    if m:
        return m.group(1), m.group(2)
    m2 = re.search(r"mFocusedApp=.*? ([^/ ]+)/([^\s\}]+)", out)
    if m2:
        return m2.group(1), m2.group(2)
    return "", ""


def launch_app() -> None:
    run_ok(["shell", "am", "force-stop", PKG])
    time.sleep(0.8)
    # monkey launch main
    run_ok(["shell", "monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1"])
    time.sleep(3.5)


def activate() -> None:
    run_ok(["shell", "monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1"])
    time.sleep(2.0)


def dump_xml() -> str:
    remote = "/sdcard/hub_uidump.xml"
    run_ok(["shell", "rm", "-f", remote])
    # uiautomator dump can fail if another service holds accessibility — retry
    last = ""
    for _ in range(5):
        out = run_ok(["shell", "uiautomator", "dump", remote], timeout=45)
        last = out
        if "UI hierchary dumped" in out or "UI hierarchy dumped" in out or "dumped to:" in out.lower():
            break
        time.sleep(1.2)
    else:
        # fallback: try dump compressed
        run_ok(["shell", "uiautomator", "dump", "--compressed", remote], timeout=45)
    local = OUT / "_uidump.xml"
    p = subprocess.run(ADB + ["pull", remote, str(local)], capture_output=True, text=True, timeout=60)
    if p.returncode != 0 or not local.exists():
        raise RuntimeError(f"pull dump failed: {p.stderr or last}")
    return local.read_text(encoding="utf-8", errors="replace")


def screenshot(path: Path) -> None:
    remote = "/sdcard/hub_shot.png"
    run_ok(["shell", "screencap", "-p", remote])
    subprocess.run(ADB + ["pull", remote, str(path)], capture_output=True, text=True, timeout=60)
    run_ok(["shell", "rm", "-f", remote])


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
    bits = [label(e).strip()[:40] for e in els if e["package"] == PKG and label(e).strip()]
    return hashlib.sha1("|".join(bits[:40]).encode("utf-8")).hexdigest()[:12]


def tap(x: float, y: float) -> None:
    run(["shell", "input", "tap", str(int(x)), str(int(y))])


def back() -> None:
    run(["shell", "input", "keyevent", "4"])


def swipe(direction: str) -> None:
    # from/to in portrait
    if direction == "up":
        run(["shell", "input", "swipe", "540", "1600", "540", "700", "350"])
    elif direction == "down":
        run(["shell", "input", "swipe", "540", "700", "540", "1600", "350"])
    elif direction == "left":
        run(["shell", "input", "swipe", "900", "1200", "180", "1200", "350"])
    else:
        run(["shell", "input", "swipe", "180", "1200", "900", "1200", "350"])
    time.sleep(1.0)


def capture(tag: str, note: str = "") -> dict:
    xml = dump_xml()
    els = parse(xml)
    sig = screen_sig(els)
    name = f"{tag}_{sig}"
    (OUT / f"{name}.xml").write_text(xml, encoding="utf-8")
    png = OUT / f"{name}.png"
    screenshot(png)
    pkg, act = foreground()
    clickable = []
    for e in els:
        if e["package"] != PKG or not e["clickable"] or not e["enabled"]:
            continue
        lab = label(e)
        if not lab:
            continue
        clickable.append(
            {
                "label": lab,
                "content_desc": e["content_desc"],
                "text": e["text"],
                "resource_id": e["resource_id"],
                "class": e["class"],
                "bounds": list(e["bounds"]),
            }
        )
    rec = {
        "tag": tag,
        "sig": sig,
        "name": name,
        "note": note,
        "at": datetime.now(timezone.utc).isoformat(),
        "package": pkg,
        "activity": act,
        "xml": f"{name}.xml",
        "png": f"{name}.png",
        "clickable_labels": clickable[:80],
        "top_labels": [c["label"][:80] for c in clickable[:40]],
    }
    print(f"CAPTURE {tag} pkg={pkg} act={act} sig={sig} labels={len(clickable)}", flush=True)
    return rec


def find_by_substrings(els: list[dict], needles: list[str]) -> dict | None:
    low = [n.lower() for n in needles]
    best, score = None, -1
    for e in els:
        if e["package"] != PKG or not e["clickable"] or not e["enabled"]:
            continue
        lab = label(e).lower()
        if not lab:
            continue
        sc = sum(1 for n in low if n in lab)
        if sc > score:
            score, best = sc, e
    return best if score > 0 else None


def dismiss_permissions() -> None:
    for _ in range(4):
        els = parse(dump_xml())
        hit = next((e for e in els if label(e) in PERM_ALLOW and e["clickable"]), None)
        if not hit:
            return
        b = hit["bounds"]
        print(f"PERM {label(hit)!r}", flush=True)
        tap((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        time.sleep(1.2)


def tap_needles(needles: list[str]) -> dict | None:
    els = parse(dump_xml())
    e = find_by_substrings(els, needles)
    if not e:
        return None
    b = e["bounds"]
    info = {
        "label": label(e),
        "content_desc": e["content_desc"],
        "text": e["text"],
        "resource_id": e["resource_id"],
        "bounds": list(b),
    }
    print(f"TAP {info['label'][:80]!r} rid={info['resource_id']!r}", flush=True)
    tap((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    time.sleep(2.2)
    dismiss_permissions()
    time.sleep(0.6)
    return info


def ensure_home(report: dict) -> dict:
    dismiss_permissions()
    home = capture("home_initial", "after launch")
    report["screens"].append(home)
    labels = " | ".join(home["top_labels"]).lower()
    if any(x in labels for x in ("quick print", "sprocket ai", "photobooth", "photo id", "create")):
        print("Already looks like Home", flush=True)
        return home
    for _ in range(6):
        if tap_needles(["get started"]):
            break
        swipe("left")
    mid = capture("after_get_started", "signup options?")
    report["screens"].append(mid)
    tap_needles(["continue without logging in", "continue without", "sign up later"])
    time.sleep(2.0)
    dismiss_permissions()
    home2 = capture("home_after_guest", "guest path")
    report["screens"].append(home2)
    return home2


def return_home(home_sig: str, report: dict) -> None:
    for i in range(7):
        dismiss_permissions()
        cur = capture(f"back_{i}", "return home")
        report["screens"].append(cur)
        if cur["package"] and cur["package"] != PKG:
            activate()
            time.sleep(2)
            continue
        labels = " | ".join(cur["top_labels"]).lower()
        if cur["sig"] == home_sig or any(x in labels for x in ("quick print", "sprocket ai", "photobooth")):
            print("Back on Home-like screen", flush=True)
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
        "method": "adb_uiautomator_dump",
        "authorization": "user authorized live app run 2026-12-08",
        "screens": [],
        "hub_results": [],
        "errors": [],
    }
    print("ADB hub walk starting…", flush=True)
    try:
        run(["get-state"])
        launch_app()
        home = ensure_home(report)
        home_sig = home["sig"]

        home_labels: list[str] = []
        for i in range(3):
            snap = capture(f"home_scroll_{i}", f"inventory {i}")
            report["screens"].append(snap)
            home_labels.extend(snap["top_labels"])
            if i < 2:
                swipe("up")
        for _ in range(3):
            swipe("down")
        home = capture("home_ready", "ready")
        report["screens"].append(home)
        home_sig = home["sig"]
        report["home_clickable_inventory"] = sorted(set(home_labels))
        print("HOME LABELS:", report["home_clickable_inventory"][:40], flush=True)

        for hub in HUBS:
            print(f"\n=== HUB {hub['id']} ===", flush=True)
            action = None
            for attempt in range(4):
                action = tap_needles(hub["match"])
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
                print("NOT FOUND", flush=True)
                for _ in range(2):
                    swipe("down")
                continue
            time.sleep(1.2)
            dest = capture(f"hub_{hub['id']}", f"after {hub['id']}")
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
                    "top_labels": dest["top_labels"][:25],
                    "xml": dest["xml"],
                    "png": dest["png"],
                },
            })
            return_home(home_sig, report)

        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        (OUT / "hub_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("\nWrote", OUT / "hub_report.json", flush=True)
        print(json.dumps(report["hub_results"], indent=2), flush=True)
        return 0
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(str(exc))
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        (OUT / "hub_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("FAILED:", exc, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
