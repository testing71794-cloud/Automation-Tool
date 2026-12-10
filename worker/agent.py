"""Outbound-only registered Windows lab heartbeat agent. No remote command execution."""
from __future__ import annotations
import argparse, json, logging, os, random, re, subprocess, time, urllib.request
from pathlib import Path
from urllib.parse import urlsplit

LOG = logging.getLogger("lab-agent")

def validate_base(url: str, *, local: bool = False) -> str:
    u = urlsplit(url)
    if u.username or u.password or u.query or u.fragment:
        raise ValueError("Invalid portal URL")
    if u.scheme != "https" and not (local and u.scheme == "http" and u.hostname in {"localhost","127.0.0.1"}):
        raise ValueError("HTTPS is required except for explicitly authorized localhost")
    return url.rstrip("/")

def json_request(url, payload=None, token=None, secret=None, timeout=10):
    headers = {"Accept": "application/json"}
    if payload is not None: headers["Content-Type"] = "application/json"
    if token: headers["Authorization"] = "Bearer " + token
    if secret: headers["X-Worker-Registration-Secret"] = secret
    req = urllib.request.Request(url, data=None if payload is None else json.dumps(payload).encode(), headers=headers)
    # Do not forward credentials across redirects.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs): return None
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as resp:
        raw = resp.read(1024*1024 + 1)
        if len(raw) > 1024*1024: raise ValueError("Oversized response")
        return json.loads(raw)

def parse_adb_devices(raw: str) -> list[dict]:
    devices = []
    for line in raw.splitlines():
        cols = line.strip().split()
        if len(cols)<2 or cols[1] not in {"device","offline","unauthorized","recovery","sideload"}:
            continue
        model = next((v[6:].replace("_"," ") for v in cols[2:] if v.startswith("model:")), None)
        devices.append({"udid":cols[0],"platform":"android","device_name":model,
                        "status":"available" if cols[1]=="device" else "unavailable",
                        "capabilities":{"adb_state":cols[1]}})
    return devices

def probe_adb(adb: str) -> list[dict] | None:
    try:
        result = subprocess.run([adb,"devices","-l"],capture_output=True,text=True,timeout=8,check=True)
        return parse_adb_devices(result.stdout)
    except (OSError, subprocess.SubprocessError):
        return None

def probe_appium(base: str) -> bool:
    try:
        u = urlsplit(base)
        if u.hostname not in {"localhost","127.0.0.1","::1"}: return False
        return json_request(base.rstrip("/")+"/status", timeout=4).get("value",{}).get("ready") is True
    except (OSError, ValueError, AttributeError):
        return False

def heartbeat_payload(adb, appium):
    devices = probe_adb(adb)
    appium_ok = probe_appium(appium)
    online = devices is not None and appium_ok
    payload = {"status":"online" if online else "degraded",
               "capabilities":{"adb_available":devices is not None,"appium_reachable":appium_ok,
                               "agent_mode":"connectivity_monitor_only"}}
    if devices is not None: payload["devices"] = devices
    return payload

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--register", action="store_true")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    base = validate_base(cfg["portal_api_base"], local=bool(cfg.get("allow_local_http")))
    token_file = args.config.with_name("worker_credentials.json")
    if args.register:
        if token_file.exists(): raise SystemExit("Worker already registered; revoke/reset explicitly on the portal.")
        secret = os.environ.get("WORKER_REGISTRATION_SECRET")
        if not secret: raise SystemExit("Set WORKER_REGISTRATION_SECRET for one-time registration.")
        data = json_request(base+"/workers/register", {"display_name":cfg["display_name"],
                            "project_ids":cfg.get("project_ids",[]), "devices":[]},secret=secret)
        # Directory ACL must restrict access to the dedicated service account/administrators.
        with token_file.open("x",encoding="utf-8") as fp:
            json.dump({"worker_id":data["worker_id"],"auth_token":data["auth_token"]},fp)
        return
    creds=json.loads(token_file.read_text(encoding="utf-8"))
    wid=creds["worker_id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,36}",wid): raise SystemExit("Invalid worker ID")
    delay=5
    while True:
        try:
            json_request(base+"/workers/"+wid+"/heartbeat",
                         heartbeat_payload(cfg.get("adb_path","adb"),cfg.get("appium_url","http://127.0.0.1:4723")),
                         token=creds["auth_token"])
            delay=5
            if args.once: return
            time.sleep(20)
        except (OSError, ValueError, KeyError) as exc:
            LOG.warning("Heartbeat failed (%s); retrying",type(exc).__name__)
            if args.once: raise SystemExit(1)
            time.sleep(delay+random.random())
            delay=min(60, delay*2)

if __name__=="__main__":
    logging.basicConfig(level=logging.INFO)
    main()
