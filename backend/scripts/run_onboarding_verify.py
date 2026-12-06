from __future__ import annotations

import json
import time
from pathlib import Path

import httpx


API = "http://127.0.0.1:8000/api"
CASE_IDS = ["SENSE-UI-0003", "SENSE-UI-0004", "SENSE-UI-0005", "SENSE-UI-0006"]
BODY = {
    "platform": "android",
    "case_ids": CASE_IDS,
    "device_udid": "ZA222RFQ75",
    "appium_url": "http://127.0.0.1:4723",
    "app_package": "com.caglobal.hp.sprocket",
    "app_activity": "com.hp.impulse.sprocket.SplashScreen",
}


def main() -> None:
    client = httpx.Client(timeout=60.0)
    health = client.get(f"{API}/health").json()
    print("HEALTH", health)
    devices = client.get(f"{API}/devices", params={"platform": "android", "app_package": BODY["app_package"]}).json()
    print("DEVICES", json.dumps(devices, indent=2))
    pf = client.post(f"{API}/execution/preflight", json=BODY).json()
    print("PREFLIGHT_OK", pf["ok"])
    for c in pf["checks"]:
        print(f"  [{('OK' if c['ok'] else 'FAIL')}] {c['name']}: {c['detail']}")

    started = client.post(f"{API}/execution/start", json=BODY)
    print("START_STATUS", started.status_code, started.text[:500])
    started.raise_for_status()
    execution = started.json()
    run_id = execution["run_id"]
    print("RUN", run_id)

    for _ in range(240):
        detail = client.get(f"{API}/execution/{run_id}").json()
        status = detail["execution"]["status"]
        print(
            "PROGRESS",
            status,
            detail["execution"]["passed"],
            detail["execution"]["failed"],
            detail["execution"]["blocked"],
            detail["execution"]["error_infra"],
            detail.get("progress", {}).get("current_case"),
        )
        if status not in {"queued", "running"}:
            out = Path(__file__).resolve().parents[2] / "data" / "reports" / f"verify_{run_id}.json"
            out.write_text(json.dumps(detail, indent=2, default=str), encoding="utf-8")
            print("DONE", out)
            for r in detail["results"]:
                print(r["case_id"], r["status"], r.get("failure_kind"), (r.get("message") or "")[:180])
            for cid in CASE_IDS:
                tc = client.get(f"{API}/test-cases/{cid}").json()
                print("CASE_STATUS", cid, tc["android_status"])
            return
        time.sleep(2)
    detail = client.get(f"{API}/execution/{run_id}").json()
    out = Path(__file__).resolve().parents[2] / "data" / "reports" / f"verify_{run_id}_timeout.json"
    out.write_text(json.dumps(detail, indent=2, default=str), encoding="utf-8")
    raise TimeoutError(f"Execution did not finish in time; snapshot at {out}")


if __name__ == "__main__":
    main()
