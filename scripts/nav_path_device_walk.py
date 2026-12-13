"""Live device walk to observe open nav-path edge actions (QA-authorized).

Targets ZA222RFQ75 / com.caglobal.hp.sprocket via Appium :4723.
Writes evidence under data/device_evidence/nav_path_walk_20261208/.
Does not approve QA by itself — companion apply script consumes report.json.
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
OUT = ROOT / "data" / "device_evidence" / "nav_path_walk_20261208"
APPIUM = "http://127.0.0.1:4723"
PKG = "com.caglobal.hp.sprocket"
ACTIVITY = "com.hp.impulse.sprocket.MainActivity"
UDID = "ZA222RFQ75"
SID_FILE = OUT / "session.json"
BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
PERM_ALLOW = ("While using the app", "Only this time", "Allow", "Allow all", "ALLOW", "OK", "Continue")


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
    OUT.mkdir(parents=True, exist_ok=True)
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
    }
    v = _req("POST", "/session", {"capabilities": {"alwaysMatch": caps, "firstMatch": [{}]}}, timeout=300)
    sid = v["sessionId"]
    SID_FILE.write_text(json.dumps({"sid": sid, "created": time.time()}), encoding="utf-8")
    return sid


def sid() -> str:
    return json.loads(SID_FILE.read_text(encoding="utf-8"))["sid"]


def s(path: str) -> str:
    return f"/session/{sid()}{path}"


def execute(script: str, args=None):
    return _req("POST", s("/execute/sync"), {"script": script, "args": [args or {}]})


def source() -> str:
    return _req("GET", s("/source"))


def screenshot() -> bytes:
    return base64.b64decode(_req("GET", s("/screenshot")))


def activity() -> str:
    return str(_req("GET", s("/appium/device/current_activity")) or "")


def back() -> None:
    _req("POST", s("/back"), {})


def tap_xy(x: float, y: float) -> None:
    execute("mobile: clickGesture", {"x": int(x), "y": int(y)})


def swipe(direction: str = "up") -> None:
    execute(
        "mobile: swipeGesture",
        {"left": 120, "top": 500, "width": 840, "height": 1200, "direction": direction, "percent": 0.7},
    )
    time.sleep(1.0)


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
    bits = [label(e).strip()[:40] for e in els if e["package"] == PKG and label(e).strip()]
    return hashlib.sha1("|".join(bits[:40]).encode("utf-8")).hexdigest()[:12]


def capture(tag: str, note: str = "") -> dict:
    xml = source()
    png = screenshot()
    els = parse(xml)
    sig = screen_sig(els)
    name = f"{tag}_{sig}"
    (OUT / f"{name}.xml").write_text(xml, encoding="utf-8")
    (OUT / f"{name}.png").write_bytes(png)
    app_els = [e for e in els if e["package"] == PKG]
    clickable = []
    for e in app_els:
        if not (e["clickable"] and e["enabled"]):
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
    # also collect non-clickable but useful texts
    texts = []
    for e in app_els:
        t = (e["text"] or e["content_desc"] or "").strip()
        if t and len(t) < 80:
            texts.append(t)
    rec = {
        "tag": tag,
        "sig": sig,
        "name": name,
        "note": note,
        "at": datetime.now(timezone.utc).isoformat(),
        "activity": activity(),
        "xml": f"{name}.xml",
        "png": f"{name}.png",
        "clickable": clickable[:100],
        "top_labels": [c["label"][:80] for c in clickable[:40]],
        "sample_texts": list(dict.fromkeys(texts))[:60],
    }
    print(f"CAPTURE {tag} act={rec['activity']} labels={rec['top_labels'][:12]}")
    return rec


def dismiss_permissions(max_rounds: int = 5) -> None:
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
        print(f"PERM '{label(hit)}'")
        tap_xy((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        time.sleep(1.0)


def find(needles: list[str], *, clickable_only: bool = True) -> dict | None:
    els = parse(source())
    low = [n.lower() for n in needles]
    best, score = None, -1
    for e in els:
        if e["package"] != PKG:
            continue
        if clickable_only and not (e["clickable"] and e["enabled"]):
            continue
        lab = label(e).lower()
        if not lab:
            continue
        sc = sum(1 for n in low if n in lab)
        if sc > score:
            score, best = sc, e
    return best if score > 0 else None


def tap_needles(needles: list[str]) -> dict | None:
    e = find(needles)
    if not e:
        print(f"MISS {needles}")
        return None
    b = e["bounds"]
    info = {
        "label": label(e),
        "resource_id": e["resource_id"],
        "content_desc": e["content_desc"],
        "text": e["text"],
        "bounds": list(b),
    }
    print(f"TAP {info['label']!r} rid={info['resource_id']!r}")
    tap_xy((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    time.sleep(1.8)
    dismiss_permissions()
    return info


def tap_center_of(e: dict) -> None:
    b = e["bounds"]
    tap_xy((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    time.sleep(1.5)
    dismiss_permissions()


def looks_like(rec: dict, needles: list[str]) -> bool:
    blob = " ".join(rec.get("top_labels", []) + rec.get("sample_texts", [])).lower()
    return any(n.lower() in blob for n in needles)


def ensure_home(report: dict) -> dict:
    dismiss_permissions()
    cur = capture("start", "after activate")
    report["screens"].append(cur)
    blob = " ".join(cur["top_labels"]).lower()
    if any(x in blob for x in ("quick print", "sprocket ai", "photobooth", "photo id", "collage", "tiles")):
        return cur
    # signup / login options
    if tap_needles(["continue without", "sign up later", "skip"]):
        time.sleep(1.5)
        dismiss_permissions()
        cur = capture("after_guest", "continue without login")
        report["screens"].append(cur)
        return cur
    if tap_needles(["get started", "next"]):
        time.sleep(1.0)
        for _ in range(4):
            if tap_needles(["continue without", "sign up later", "skip", "get started", "next"]):
                time.sleep(1.0)
        dismiss_permissions()
        cur = capture("after_onboarding", "forced through onboarding")
        report["screens"].append(cur)
    return cur


def observe_edge(report: dict, qa_id: int, key: str, before_tag: str, action_fn, after_tag: str, expect: list[str]) -> dict:
    before = capture(before_tag, f"before QA-{qa_id}")
    report["screens"].append(before)
    action = action_fn()
    time.sleep(1.2)
    after = capture(after_tag, f"after QA-{qa_id}")
    report["screens"].append(after)
    ok = looks_like(after, expect)
    rec = {
        "qa_id": qa_id,
        "key": key,
        "action": action,
        "before": before["name"],
        "after": after["name"],
        "after_labels": after["top_labels"][:20],
        "success_guess": ok,
        "expect": expect,
    }
    report["edges"].append(rec)
    print(f"EDGE QA-{qa_id} success_guess={ok} action={action}")
    return rec


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "started": datetime.now(timezone.utc).isoformat(),
        "udid": UDID,
        "package": PKG,
        "screens": [],
        "edges": [],
        "tc_seq_notes": [],
        "errors": [],
    }
    try:
        # drop stale sessions if any
        try:
            if SID_FILE.exists():
                quit_session()
        except Exception:  # noqa: BLE001
            pass
        new_session()
        _req(
            "POST",
            s("/appium/settings"),
            {"settings": {"allowInvisibleElements": True, "ignoreUnimportantViews": False, "enableMultiWindows": True}},
        )
        terminate()
        time.sleep(1.0)
        activate()
        time.sleep(3.0)
        # splash timing observation
        t0 = time.time()
        splash = capture("cold_start", "cold activate")
        report["screens"].append(splash)
        time.sleep(2.0)
        mid = capture("after_2s", "2s after cold")
        report["screens"].append(mid)
        time.sleep(4.0)
        later = capture("after_6s", "6s after cold")
        report["screens"].append(later)
        report["tc_seq_notes"].append(
            {
                "qa": 1099,
                "note": "Cold start sequence captured; splash→onboarding/home observed via screens",
                "elapsed_s": round(time.time() - t0, 1),
                "screens": [splash["top_labels"][:8], mid["top_labels"][:8], later["top_labels"][:8]],
            }
        )

        home = ensure_home(report)

        # --- Home hub order (supports tc-seq 1101 primary creative hubs) ---
        home_labels = home["top_labels"]
        report["tc_seq_notes"].append({"qa": 1101, "home_labels": home_labels, "note": "Home hub labels in UI order as exposed"})

        # --- QA-1102 Gallery → Select Mode ---
        if tap_needles(["quick print", "print photos from your gallery", "gallery"]):
            time.sleep(1.5)
            dismiss_permissions()
            gal = capture("gallery", "entered gallery via Quick Print")
            report["screens"].append(gal)

            def act_select_mode():
                # Prefer explicit Select / Select Mode; else long-press/tap photo then look for select UI
                hit = tap_needles(["select mode", "select", "edit"])
                if hit:
                    return {"kind": "tap", **hit, "hypothesized_dev_key": "dev:gallery_btn_next"}
                # tap first photo-ish tile
                els = parse(source())
                photos = [
                    e
                    for e in els
                    if e["package"] == PKG
                    and e["clickable"]
                    and e["bounds"][2] - e["bounds"][0] > 80
                    and e["bounds"][3] - e["bounds"][1] > 80
                    and e["bounds"][1] > 200
                ]
                if photos:
                    photos.sort(key=lambda e: (e["bounds"][1], e["bounds"][0]))
                    e = photos[0]
                    info = {"kind": "tap_photo", "label": label(e), "resource_id": e["resource_id"], "bounds": list(e["bounds"])}
                    print(f"TAP photo-ish {info}")
                    tap_center_of(e)
                    # then try Select
                    hit2 = tap_needles(["select mode", "select", "next"])
                    if hit2:
                        info["followup"] = hit2
                        info["hypothesized_dev_key"] = "dev:gallery_btn_next"
                    else:
                        info["hypothesized_dev_key"] = "dev:gallery_photo_grid"
                    return info
                return {"kind": "failed", "reason": "no select control"}

            observe_edge(
                report,
                1102,
                "nav-path:edge-action:137",
                "gallery_before_select",
                act_select_mode,
                "gallery_after_select",
                ["select", "selected", "next", "print", "mode"],
            )
            # back to home
            for _ in range(4):
                back()
                time.sleep(0.6)
            ensure_home(report)

        # --- Collage QA-1112 ---
        if tap_needles(["collage"]):
            time.sleep(1.5)
            dismiss_permissions()

            def act_first_photo():
                els = parse(source())
                photos = [
                    e
                    for e in els
                    if e["package"] == PKG
                    and e["clickable"]
                    and e["bounds"][2] - e["bounds"][0] > 60
                    and e["bounds"][3] - e["bounds"][1] > 60
                    and e["bounds"][1] > 180
                ]
                photos.sort(key=lambda e: (e["bounds"][1], e["bounds"][0]))
                if not photos:
                    return {"kind": "failed"}
                e = photos[0]
                info = {
                    "kind": "tap_photo",
                    "label": label(e),
                    "resource_id": e["resource_id"],
                    "content_desc": e["content_desc"],
                    "bounds": list(e["bounds"]),
                    "hypothesized_dev_key": "dev:creative_collage_screen",
                    "note": "Selecting first photo tile (not swipe)",
                }
                tap_center_of(e)
                return info

            observe_edge(
                report,
                1112,
                "nav-path:edge-action:59",
                "collage_before",
                act_first_photo,
                "collage_after_first",
                ["selected", "1", "next", "print", "collage"],
            )
            for _ in range(4):
                back()
                time.sleep(0.5)
            ensure_home(report)

        # --- PreCut QA-1104 ---
        if not tap_needles(["pre-cut", "precut", "sticker"]):
            swipe("up")
            tap_needles(["pre-cut", "precut", "sticker"])
        time.sleep(1.5)
        dismiss_permissions()
        if looks_like(capture("precut_check", "precut entry"), ["pre", "sticker", "photo", "select", "cut"]):

            def act_second_photo():
                els = parse(source())
                photos = [
                    e
                    for e in els
                    if e["package"] == PKG
                    and e["clickable"]
                    and e["bounds"][2] - e["bounds"][0] > 60
                    and e["bounds"][3] - e["bounds"][1] > 60
                    and e["bounds"][1] > 180
                ]
                photos.sort(key=lambda e: (e["bounds"][1], e["bounds"][0]))
                if len(photos) < 2:
                    # tap first then second attempt
                    if photos:
                        tap_center_of(photos[0])
                        time.sleep(0.8)
                        els = parse(source())
                        photos = [
                            e
                            for e in els
                            if e["package"] == PKG
                            and e["clickable"]
                            and e["bounds"][2] - e["bounds"][0] > 60
                            and e["bounds"][3] - e["bounds"][1] > 60
                            and e["bounds"][1] > 180
                        ]
                        photos.sort(key=lambda e: (e["bounds"][1], e["bounds"][0]))
                if len(photos) < 2:
                    return {"kind": "failed", "photo_count": len(photos)}
                # first then second
                tap_center_of(photos[0])
                time.sleep(0.7)
                els = parse(source())
                photos2 = [
                    e
                    for e in els
                    if e["package"] == PKG
                    and e["clickable"]
                    and e["bounds"][2] - e["bounds"][0] > 60
                    and e["bounds"][3] - e["bounds"][1] > 60
                    and e["bounds"][1] > 180
                ]
                photos2.sort(key=lambda e: (e["bounds"][1], e["bounds"][0]))
                e2 = photos2[1] if len(photos2) > 1 else photos2[0]
                info = {
                    "kind": "tap_second_photo",
                    "label": label(e2),
                    "resource_id": e2["resource_id"],
                    "bounds": list(e2["bounds"]),
                    "hypothesized_dev_key": "dev:creative_precut_screen",
                    "note": "Second photo tap advances PreCut selection (not swipe)",
                }
                tap_center_of(e2)
                return info

            observe_edge(
                report,
                1104,
                "nav-path:edge-action:79",
                "precut_before",
                act_second_photo,
                "precut_after_second",
                ["2", "selected", "next", "print", "pre"],
            )
            for _ in range(4):
                back()
                time.sleep(0.5)

        # --- Signup options (Android): force reopen auth if possible via More / Account ---
        ensure_home(report)
        if tap_needles(["more", "menu", "hamburger"]):
            time.sleep(1.0)
            report["screens"].append(capture("more_menu", "hamburger/more"))
            if tap_needles(["log in", "login", "sign up", "account", "settings"]):
                time.sleep(1.2)
                auth = capture("auth_attempt", "from more menu")
                report["screens"].append(auth)

                def act_email():
                    hit = tap_needles(["email", "sign up with email", "continue with email"])
                    if hit:
                        hit["kind"] = "tap"
                        hit["hypothesized_dev_key"] = None  # no email button in portal locators yet
                        hit["note"] = "Tap Sign up / Continue with Email (not swipe)"
                        return hit
                    return {"kind": "failed", "reason": "no email CTA"}

                if looks_like(auth, ["sign up", "log in", "email", "google", "facebook", "continue without"]):
                    observe_edge(
                        report,
                        1109,
                        "nav-path:edge-action:24",
                        "signup_before_email",
                        act_email,
                        "signup_after_email",
                        ["email", "password", "sign up", "create"],
                    )
                    back()
                    time.sleep(0.8)
                    auth2 = capture("signup_options_again", "back to options")
                    report["screens"].append(auth2)

                    def act_login_link():
                        hit = tap_needles(["log in", "login", "already have", "sign in"])
                        if hit:
                            hit["kind"] = "tap"
                            hit["hypothesized_dev_key"] = "dev:auth_signup_link_login"
                            return hit
                        return {"kind": "failed"}

                    observe_edge(
                        report,
                        1110,
                        "nav-path:edge-action:25",
                        "signup_before_login",
                        act_login_link,
                        "signup_after_login",
                        ["log in", "login", "email", "password", "forgot"],
                    )

        # Photo permissions → Sort Menu is likely a Figma-prototype-only edge; try gallery albums/sort
        for _ in range(5):
            back()
            time.sleep(0.4)
        ensure_home(report)
        if tap_needles(["quick print", "gallery"]):
            time.sleep(1.2)
            dismiss_permissions()
            # If permission screen appears, record grant button; sort menu is separate
            perm = capture("gallery_perm_or_grid", "gallery re-entry")
            report["screens"].append(perm)
            if looks_like(perm, ["permission", "allow", "access"]):
                def act_perm():
                    hit = tap_needles(["allow", "grant", "settings", "continue"])
                    if hit:
                        hit["kind"] = "tap"
                        hit["hypothesized_dev_key"] = "dev:gallery_btn_grant_permission"
                        hit["note"] = "Permission grant — Sort Menu is not a swipe from this screen on device"
                        return hit
                    return {"kind": "failed"}

                observe_edge(
                    report,
                    1111,
                    "nav-path:edge-action:55",
                    "perm_before",
                    act_perm,
                    "perm_after",
                    ["sort", "album", "photo", "gallery", "recent"],
                )
            else:
                # try albums / sort controls on gallery
                def act_sort():
                    hit = tap_needles(["sort", "albums", "album", "recent"])
                    if hit:
                        hit["kind"] = "tap"
                        key = "dev:gallery_btn_albums" if "album" in hit["label"].lower() else None
                        hit["hypothesized_dev_key"] = key
                        hit["note"] = "Gallery sort/albums control observed; Photo Permissions→Sort may be prototype-only"
                        return hit
                    return {"kind": "not_on_device", "note": "No permissions→sort path on this build"}

                observe_edge(
                    report,
                    1111,
                    "nav-path:edge-action:55",
                    "gallery_before_sort",
                    act_sort,
                    "gallery_after_sort",
                    ["sort", "album", "recent", "date"],
                )

        report["finished"] = datetime.now(timezone.utc).isoformat()
        (OUT / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("WROTE", OUT / "report.json")
        print("EDGES", json.dumps(report["edges"], indent=2)[:4000])
        return 0
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(str(exc))
        (OUT / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("FAILED", exc)
        return 1
    finally:
        try:
            quit_session()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    sys.exit(main())
