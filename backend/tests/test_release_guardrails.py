from __future__ import annotations
import importlib.util
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.middleware.browser_origin import BrowserOriginMiddleware
from app.services.generation_evidence import enforce_candidate_evidence
from app.services.runtime_evidence_gate import required_keys
from app.services.test_coverage_inventory import build_coverage_report
from app.services.worker_registry import effective_device_status

ROOT = Path(__file__).resolve().parents[2]

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def test_speculative_actions_not_executable():
    candidate = {"category":"functional","actions":[{"kind":"tap","locator_key":"delete"}]}
    enforce_candidate_evidence(candidate)
    assert candidate["actions"] == []
    assert candidate["clarification_required"]
    assert candidate["metadata"]["generation_evidence"] == "unconfirmed_behavior"
    assert candidate["automation_feasible"].startswith("No")

def test_ui_keeps_verified_action_free_assertions():
    candidate = {"category":"ui","assertions":[{"kind":"visible","locator_key":"title"}]}
    enforce_candidate_evidence(candidate)
    assert "clarification_required" not in candidate

def test_required_locator_keys_include_navigation_and_assertions():
    assert required_keys({"required_locator_keys":["one"],"navigation_path":[{"locator_key":"two"}],
        "actions":[{"locator_key":"three"}],"assertions":[{"locator_key":"four"}]}) == {"one","two","three","four"}

def test_proposed_is_not_covered():
    inv={"items":[{"item_id":"ui:1:el:2","category":"ui","status":"pending"}]}
    rep=build_coverage_report(inv,[{"inventory_item_id":"ui:1:el:2"}])
    assert rep["covered"] == [] and rep["proposed"] == ["ui:1:el:2"]
    assert rep["dimension_metrics"]["ui"]["pct"] == 0

def test_browser_origin_guard():
    app=FastAPI()
    app.add_middleware(BrowserOriginMiddleware,trusted_origins="https://portal.example.com")
    @app.post("/write")
    def write():
        return {"ok":True}
    client=TestClient(app)
    assert client.post("/write",headers={"origin":"https://evil.example","cookie":"session=abc"}).status_code == 403
    assert client.post("/write",headers={"origin":"https://portal.example.com","cookie":"session=abc"}).status_code == 200
    assert client.post("/write",headers={"cookie":"session=abc"}).status_code == 403
    assert client.post("/write",headers={"authorization":"Bearer example"}).status_code == 200

def test_heartbeat_omits_inventory_on_adb_failure(monkeypatch):
    agent=load("release_worker_agent",ROOT/"worker"/"agent.py")
    monkeypatch.setattr(agent,"probe_adb",lambda _:None)
    monkeypatch.setattr(agent,"probe_appium",lambda _:True)
    payload=agent.heartbeat_payload("adb","http://127.0.0.1:4723")
    assert "devices" not in payload and payload["status"]=="degraded"

def test_agent_parser():
    agent=load("release_worker_agent2",ROOT/"worker"/"agent.py")
    devices=agent.parse_adb_devices("List of devices attached\nA device model:Pixel_8\nB unauthorized\n")
    assert [d["status"] for d in devices] == ["available","unavailable"]

def test_backup(tmp_path):
    mod=load("release_backup",ROOT/"scripts"/"backup_sqlite.py")
    source=tmp_path/"db.sqlite"
    with sqlite3.connect(source) as db:
        db.execute("create table t(x)")
        db.execute("insert into t values (1)")
    target=tmp_path/"backup.sqlite"
    info=mod.backup(source,target)
    assert info["integrity_check"]=="ok"
    with sqlite3.connect(target) as db:
        assert db.execute("select x from t").fetchone()==(1,)
