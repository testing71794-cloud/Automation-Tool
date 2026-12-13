"""P2 authorized ADB walk: Splash/onboarding → Sign Up Options (Android).

Device: ZA222RFQ75 / com.caglobal.hp.sprocket
Evidence: data/device_evidence/p2_nav_walk_20261208/
Does NOT approve QA — companion approve_p2_nav_from_walk.py consumes report.json.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "device_evidence" / "p2_nav_walk_20261208"
PKG = "com.caglobal.hp.sprocket"
UDID = "ZA222RFQ75"
ADB = ["adb", "-s", UDID]
BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")

OUT.mkdir(parents=True, exist_ok=True)


def run(args: list[str], timeout: int = 60) -> str:
    p = subprocess.run(ADB + args, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"adb {args} -> {p.returncode}: {(p.stderr or p.stdout)[:400]}")
    return p.stdout or ""


def run_ok(args: list[str], timeout: int = 60) -> str:
    p = subprocess.run(ADB + args, capture_output=True, text=True, timeout=timeout)
    return (p.stdout or "") + (p.stderr or "")


def wait_device() -> None:
    subprocess.run(["adb", "wait-for-device"], timeout=120, check=False)
    time.sleep(0.4)


def dump_xml() -> str:
    wait_device()
    remote = "/sdcard/p2_uidump.xml"
    run_ok(["shell", "rm", "-f", remote])
    last = ""
    for _ in range(6):
        wait_device()
        out = run_ok(["shell", "uiautomator", "dump", remote], timeout=45)
        last = out
        if "dumped" in out.lower():
            break
        time.sleep(1.0)
    local = OUT / "_uidump.xml"
    wait_device()
    p = subprocess.run(ADB + ["pull", remote, str(local)], capture_output=True, text=True, timeout=60)
    if p.returncode != 0 or not local.exists():
        raise RuntimeError(f"pull dump failed: {p.stderr or last}")
    return local.read_text(encoding="utf-8", errors="replace")


def screenshot(path: Path) -> None:
    wait_device()
    remote = "/sdcard/p2_shot.png"
    run_ok(["shell", "screencap", "-p", remote])
    wait_device()
    subprocess.run(ADB + ["pull", remote, str(path)], capture_output=True, text=True, timeout=60)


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
    return (e["content_desc"] or e["text"] or "").strip()


def screen_sig(els: list[dict]) -> str:
    bits = [label(e)[:50] for e in els if e["package"] == PKG and label(e)]
    return hashlib.sha1("|".join(bits[:40]).encode("utf-8")).hexdigest()[:12]


def headlines(els: list[dict]) -> list[str]:
    out = []
    for e in els:
        if e["package"] != PKG:
            continue
        t = label(e)
        if t and len(t) > 2:
            out.append(t)
    return out[:25]


def tap_xy(x: int, y: int) -> None:
    wait_device()
    run(["shell", "input", "tap", str(x), str(y)])


def swipe_left() -> None:
    wait_device()
    run(["shell", "input", "swipe", "900", "1200", "180", "1200", "350"])
    time.sleep(1.2)


def find_tap(els: list[dict], *needles: str) -> dict | None:
    low = [n.lower() for n in needles]
    for e in els:
        if e["package"] != PKG or not e["enabled"]:
            continue
        lab = label(e).lower()
        if not lab:
            continue
        if any(n in lab for n in low):
            return e
    return None


def center(b: tuple[int, int, int, int]) -> tuple[int, int]:
    return (b[0] + b[2]) // 2, (b[1] + b[3]) // 2


def capture(tag: str, note: str = "") -> dict:
    xml = dump_xml()
    els = parse(xml)
    sig = screen_sig(els)
    name = f"{tag}_{sig}"
    (OUT / f"{name}.xml").write_text(xml, encoding="utf-8")
    png = OUT / f"{name}.png"
    screenshot(png)
    texts = headlines(els)
    clickable = []
    for e in els:
        if e["package"] != PKG or not e["clickable"] or not e["enabled"]:
            continue
        lab = label(e)
        if not lab:
            continue
        clickable.append({"label": lab, "bounds": list(e["bounds"]), "resource_id": e["resource_id"]})
    rec = {
        "tag": tag,
        "sig": sig,
        "note": note,
        "texts": texts,
        "clickable": clickable,
        "xml": f"{name}.xml",
        "png": f"{name}.png",
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    print(f"[{tag}] sig={sig} texts={texts[:6]} clickable={[c['label'] for c in clickable[:8]]}")
    return rec


def main() -> None:
    report: dict = {
        "started": datetime.now(timezone.utc).isoformat(),
        "device": UDID,
        "package": PKG,
        "observations": [],
        "edges": [],
        "steps": [],
    }

    # Ensure app foreground (do not force-stop — preserve onboarding state if already mid-flow)
    wait_device()
    run_ok(["shell", "monkey", "-p", PKG, "-c", "android.intent.category.LAUNCHER", "1"])
    time.sleep(2.5)

    cur = capture("step0_current", "entry capture before walk")
    report["steps"].append(cur)

    # Identify onboarding by "Swipe to continue" / Welcome / dots
    blob = " | ".join(cur["texts"]).lower()
    on_onboarding = "swipe to continue" in blob or "welcome to sprocket" in blob or "onboarding" in blob

    if on_onboarding:
        report["observations"].append(
            {
                "kind": "onboarding_advance",
                "mechanism": "swipe_left",
                "evidence": "UI shows 'Swipe to continue.' — no Next button on step 1",
                "screen_texts": cur["texts"][:8],
            }
        )

    # Swipe through up to 5 carousel pages looking for Get Started / Sign up / Log in
    prev_sig = cur["sig"]
    for i in range(5):
        blob = " | ".join(cur["texts"]).lower()
        click_labs = [c["label"].lower() for c in cur["clickable"]]
        joined_click = " | ".join(click_labs)

        # Stop conditions: Sign up options / Get Started / Log in options
        if any(
            x in blob or x in joined_click
            for x in (
                "sign up with email",
                "sign up with google",
                "get started",
                "continue with email",
                "log in with email",
            )
        ):
            report["observations"].append(
                {
                    "kind": "auth_entry_reached",
                    "step_index": i,
                    "texts": cur["texts"][:12],
                    "clickable": [c["label"] for c in cur["clickable"][:12]],
                }
            )
            break

        # Prefer tapping Get Started / Continue if present
        btn = find_tap(parse((OUT / cur["xml"]).read_text(encoding="utf-8")), "get started", "continue", "next")
        if btn and "swipe to continue" not in label(btn).lower():
            x, y = center(btn["bounds"])
            tap_xy(x, y)
            time.sleep(1.5)
            nxt = capture(f"step{i+1}_after_tap", f"tapped {label(btn)}")
            report["steps"].append(nxt)
            report["edges"].append(
                {
                    "from_sig": prev_sig,
                    "to_sig": nxt["sig"],
                    "action": "tap",
                    "label": label(btn),
                    "from_texts": cur["texts"][:6],
                    "to_texts": nxt["texts"][:6],
                }
            )
            prev_sig = nxt["sig"]
            cur = nxt
            continue

        # Default: swipe left (observed CTA)
        swipe_left()
        nxt = capture(f"step{i+1}_after_swipe_left", "swipe left to advance onboarding")
        report["steps"].append(nxt)
        report["edges"].append(
            {
                "from_sig": prev_sig,
                "to_sig": nxt["sig"],
                "action": "swipe_left",
                "from_texts": cur["texts"][:6],
                "to_texts": nxt["texts"][:6],
                "changed": prev_sig != nxt["sig"],
            }
        )
        if prev_sig == nxt["sig"]:
            report["observations"].append({"kind": "swipe_no_change", "at": i, "sig": prev_sig})
        prev_sig = nxt["sig"]
        cur = nxt

        # If Get Started appeared after swipe, tap it
        els = parse((OUT / cur["xml"]).read_text(encoding="utf-8"))
        gs = find_tap(els, "get started")
        if gs:
            x, y = center(gs["bounds"])
            tap_xy(x, y)
            time.sleep(1.5)
            after = capture(f"step{i+1}_after_get_started", "tapped Get Started")
            report["steps"].append(after)
            report["edges"].append(
                {
                    "from_sig": prev_sig,
                    "to_sig": after["sig"],
                    "action": "tap",
                    "label": "Get Started",
                    "from_texts": cur["texts"][:6],
                    "to_texts": after["texts"][:6],
                }
            )
            report["observations"].append(
                {
                    "kind": "get_started_tap",
                    "from_texts": cur["texts"][:8],
                    "to_texts": after["texts"][:12],
                    "clickable": [c["label"] for c in after["clickable"][:12]],
                }
            )
            cur = after
            prev_sig = after["sig"]
            break

    # If on Sign Up Options, tap Sign up with Email to confirm path into form
    els = parse((OUT / cur["xml"]).read_text(encoding="utf-8"))
    email = find_tap(els, "sign up with email", "continue with email")
    if email:
        x, y = center(email["bounds"])
        tap_xy(x, y)
        time.sleep(1.5)
        form = capture("signup_email_form", f"tapped {label(email)}")
        report["steps"].append(form)
        report["edges"].append(
            {
                "from_sig": prev_sig,
                "to_sig": form["sig"],
                "action": "tap",
                "label": label(email),
                "from_texts": cur["texts"][:6],
                "to_texts": form["texts"][:8],
            }
        )
        report["observations"].append(
            {
                "kind": "signup_email_path",
                "label": label(email),
                "to_texts": form["texts"][:12],
            }
        )
        # Back to options, then try Log in link if present
        wait_device()
        run(["shell", "input", "keyevent", "4"])
        time.sleep(1.0)
        back_opts = capture("back_to_signup_options", "back from email form")
        report["steps"].append(back_opts)
        els2 = parse((OUT / back_opts["xml"]).read_text(encoding="utf-8"))
        login = find_tap(els2, "log in", "already have an account", "sign in")
        if login and "log in" in label(login).lower():
            x, y = center(login["bounds"])
            tap_xy(x, y)
            time.sleep(1.5)
            login_scr = capture("login_options", f"tapped {label(login)}")
            report["steps"].append(login_scr)
            report["edges"].append(
                {
                    "from_sig": back_opts["sig"],
                    "to_sig": login_scr["sig"],
                    "action": "tap",
                    "label": label(login),
                    "from_texts": back_opts["texts"][:6],
                    "to_texts": login_scr["texts"][:8],
                }
            )
            report["observations"].append(
                {
                    "kind": "login_options_path",
                    "label": label(login),
                    "to_texts": login_scr["texts"][:12],
                    "clickable": [c["label"] for c in login_scr["clickable"][:12]],
                }
            )

    report["finished"] = datetime.now(timezone.utc).isoformat()
    path = OUT / "report.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Wrote {path}")
    print("observations:", json.dumps(report["observations"], indent=2))


if __name__ == "__main__":
    main()
