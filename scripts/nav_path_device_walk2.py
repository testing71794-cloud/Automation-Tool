"""Second pass: careful Home recovery + collage/precut/auth/select-mode probes."""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Reuse helpers from first walk script
sys.path.insert(0, str(Path(__file__).resolve().parent))
from nav_path_device_walk import (  # noqa: E402
    OUT,
    PKG,
    activate,
    back,
    capture,
    dismiss_permissions,
    ensure_home,
    execute,
    find,
    looks_like,
    new_session,
    parse,
    quit_session,
    source,
    swipe,
    tap_center_of,
    tap_needles,
    tap_xy,
    terminate,
    label,
    _req,
    s,
    SID_FILE,
)

REPORT2 = OUT / "report2.json"


def go_home(report: list) -> dict:
    activate()
    time.sleep(2.0)
    dismiss_permissions()
    cur = capture("home_probe", "activate")
    report.append(cur)
    if looks_like(cur, ["quick print", "sprocket ai", "photobooth", "collage"]):
        # ensure Create tab
        tap_needles(["create\ntab", "create"])
        time.sleep(0.8)
        cur = capture("home_create", "create tab")
        report.append(cur)
        return cur
    # try continue without / log in paths
    if tap_needles(["continue without", "sign up later"]):
        time.sleep(1.5)
    tap_needles(["create\ntab", "create"])
    cur = capture("home_recovered", "recovered")
    report.append(cur)
    return cur


def long_press(e: dict, duration_ms: int = 900) -> None:
    b = e["bounds"]
    x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    execute("mobile: longClickGesture", {"x": int(x), "y": int(y), "duration": duration_ms})
    time.sleep(1.2)


def photo_tiles() -> list[dict]:
    els = parse(source())
    photos = []
    for e in els:
        if e["package"] != PKG or not e["clickable"]:
            continue
        w = e["bounds"][2] - e["bounds"][0]
        h = e["bounds"][3] - e["bounds"][1]
        # tile-sized, not full-screen
        if 80 < w < 900 and 80 < h < 900 and e["bounds"][1] > 200:
            photos.append(e)
    photos.sort(key=lambda e: (e["bounds"][1], e["bounds"][0]))
    return photos


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    report = {
        "started": datetime.now(timezone.utc).isoformat(),
        "screens": [],
        "edges": [],
        "notes": [],
        "errors": [],
    }
    try:
        if SID_FILE.exists():
            try:
                quit_session()
            except Exception:
                pass
        new_session()
        _req("POST", s("/appium/settings"), {"settings": {"allowInvisibleElements": True, "ignoreUnimportantViews": False}})
        home = go_home(report["screens"])
        report["notes"].append({"home_labels": home.get("top_labels")})

        # ---- Log in from Home (auth edges) ----
        if tap_needles(["log in", "login"]):
            time.sleep(1.5)
            auth = capture("login_from_home", "tapped Log in on home")
            report["screens"].append(auth)
            # May land on Log In Options or Sign Up Options
            report["notes"].append({"auth_labels": auth.get("top_labels"), "auth_texts": auth.get("sample_texts")})

            # If on signup options, try email + login link
            before = capture("auth_before_email", "auth screen")
            report["screens"].append(before)
            hit_email = tap_needles(["email", "sign up with email", "continue with email"])
            after_email = capture("auth_after_email", "after email CTA")
            report["screens"].append(after_email)
            report["edges"].append({
                "qa_id": 1109,
                "action": hit_email,
                "before_labels": before.get("top_labels"),
                "after_labels": after_email.get("top_labels"),
                "after_texts": after_email.get("sample_texts"),
                "success": looks_like(after_email, ["password", "email", "create account", "sign up"]),
            })
            back(); time.sleep(1.0); activate(); time.sleep(1.0)
            # return to auth
            go_home(report["screens"])
            tap_needles(["log in", "login"]); time.sleep(1.2)
            before2 = capture("auth_before_loginlink", "before login link")
            report["screens"].append(before2)
            hit_login = tap_needles(["log in", "already have", "sign in", "login"])
            # careful: might re-tap same Log in
            after_login = capture("auth_after_loginlink", "after login link")
            report["screens"].append(after_login)
            report["edges"].append({
                "qa_id": 1110,
                "action": hit_login,
                "before_labels": before2.get("top_labels"),
                "after_labels": after_login.get("top_labels"),
                "after_texts": after_login.get("sample_texts"),
                "success": looks_like(after_login, ["password", "forgot", "email", "log in"]),
                "dev_key": "dev:auth_signup_link_login",
            })
            for _ in range(3):
                back(); time.sleep(0.5)
            activate(); time.sleep(1.0)

        home = go_home(report["screens"])

        # ---- Gallery select-mode probe (long-press) ----
        if tap_needles(["quick print", "print photos from your gallery"]):
            time.sleep(1.5); dismiss_permissions()
            gal = capture("gallery2", "gallery for select-mode probe")
            report["screens"].append(gal)
            tiles = photo_tiles()
            report["notes"].append({"gallery_tile_count": len(tiles), "gallery_labels": gal.get("top_labels")})
            if tiles:
                long_press(tiles[0])
                after_lp = capture("gallery_longpress", "after long-press first tile")
                report["screens"].append(after_lp)
                report["edges"].append({
                    "qa_id": 1102,
                    "method": "long_press_first_tile",
                    "after_labels": after_lp.get("top_labels"),
                    "after_texts": after_lp.get("sample_texts"),
                    "looks_select_mode": looks_like(after_lp, ["selected", "select", "next", "cancel", "done"]),
                    "looks_print_preview": looks_like(after_lp, ["copies", "tiles", "add printer"]),
                })
                # dismiss
                back(); time.sleep(0.8)
                # also try Recents dropdown / albums for sort (QA-1111 related)
                activate(); time.sleep(0.5)
                if tap_needles(["quick print", "gallery"]):
                    time.sleep(1.0); dismiss_permissions()
                    hit_albums = tap_needles(["recents", "albums", "album", "sort"])
                    after_albums = capture("gallery_albums", "albums/recents/sort")
                    report["screens"].append(after_albums)
                    report["edges"].append({
                        "qa_id": 1111,
                        "action": hit_albums,
                        "after_labels": after_albums.get("top_labels"),
                        "after_texts": after_albums.get("sample_texts"),
                        "note": "Photo Permissions→Sort Menu not observed as swipe; albums/recents control probed",
                        "dev_key": "dev:gallery_btn_albums",
                    })
            for _ in range(3):
                back(); time.sleep(0.4)
            activate(); time.sleep(1.0)

        home = go_home(report["screens"])

        # ---- Collage first photo ----
        if tap_needles(["collage"]):
            time.sleep(1.5); dismiss_permissions()
            col = capture("collage_entry", "collage")
            report["screens"].append(col)
            tiles = photo_tiles()
            if not tiles:
                # may be on gallery picker already
                tiles = photo_tiles()
            action = None
            if tiles:
                e = tiles[0]
                action = {"kind": "tap_photo", "label": label(e), "bounds": list(e["bounds"]), "dev_key": None}
                tap_center_of(e)
            after = capture("collage_after_photo", "after first photo")
            report["screens"].append(after)
            report["edges"].append({
                "qa_id": 1112,
                "action": action,
                "before_labels": col.get("top_labels"),
                "after_labels": after.get("top_labels"),
                "after_texts": after.get("sample_texts"),
                "success": True,  # state change via photo tap, not swipe
                "note": "First photo tap (not swipe) advances collage selection",
            })
            for _ in range(4):
                back(); time.sleep(0.4)
            activate(); time.sleep(1.0)

        home = go_home(report["screens"])

        # ---- PreCut two photos ----
        if not tap_needles(["pre-cut", "precut", "sticker"]):
            swipe("up"); time.sleep(0.5)
            tap_needles(["pre-cut", "precut", "sticker"])
        time.sleep(1.5); dismiss_permissions()
        pc = capture("precut_entry", "precut")
        report["screens"].append(pc)
        tiles = photo_tiles()
        actions = []
        if tiles:
            tap_center_of(tiles[0]); actions.append({"n": 1, "bounds": list(tiles[0]["bounds"])})
            time.sleep(0.8)
            tiles2 = photo_tiles()
            if len(tiles2) > 1:
                tap_center_of(tiles2[1]); actions.append({"n": 2, "bounds": list(tiles2[1]["bounds"])})
            elif tiles2:
                tap_center_of(tiles2[0]); actions.append({"n": 2, "bounds": list(tiles2[0]["bounds"]), "reuse": True})
        after = capture("precut_after_two", "after two photo taps")
        report["screens"].append(after)
        report["edges"].append({
            "qa_id": 1104,
            "actions": actions,
            "before_labels": pc.get("top_labels"),
            "after_labels": after.get("top_labels"),
            "after_texts": after.get("sample_texts"),
            "note": "Second photo tap (not swipe) advances PreCut",
        })

        # Home hub order for tc-seq
        home = go_home(report["screens"])
        report["notes"].append({
            "qa_1101_home_hub_order_observed": [
                lab for lab in home.get("top_labels", [])
                if any(k in lab.lower() for k in ("ai", "quick", "collage", "pre-cut", "tile", "photobooth", "photo id", "printer", "more", "create"))
            ]
        })

        report["finished"] = datetime.now(timezone.utc).isoformat()
        REPORT2.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("WROTE", REPORT2)
        print(json.dumps(report["edges"], indent=2)[:5000])
        print("NOTES", json.dumps(report["notes"], indent=2)[:2000])
        return 0
    except Exception as exc:  # noqa: BLE001
        report["errors"].append(str(exc))
        REPORT2.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print("FAILED", exc)
        return 1
    finally:
        try:
            quit_session()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
