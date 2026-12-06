from __future__ import annotations

import httpx


def main() -> None:
    udid = "ZA222RFQ75"
    base = "http://127.0.0.1:4723"
    with httpx.Client(timeout=5.0) as client:
        sessions = (client.get(f"{base}/sessions").json().get("value") or [])
        for session in sessions:
            caps = session.get("capabilities") or {}
            if caps.get("udid") == udid or caps.get("appium:udid") == udid:
                sid = session["id"]
                resp = client.delete(f"{base}/session/{sid}")
                print("deleted", sid, resp.status_code)
        print("remaining", client.get(f"{base}/sessions").json())


if __name__ == "__main__":
    main()
