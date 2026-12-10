"""Regression tests for ZERO-AI recursive Figma layer-name QA ID extraction & persistence."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import Base
from app.models import Element, Locator, Project, Screen
from app.services.figma_api_parse import (
    classify_locator_scope,
    layer_name_automation_id,
    normalize_figma_rest_file,
)
from app.services.figma_ingest import ingest_figma_export
from app.services.figma_locator_sync import extract_exact_figma_locator
from app.services.figma_readiness import build_figma_readiness_report


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    db = Session()
    try:
        yield db
    finally:
        db.close()


def _sample_figma_rest_payload() -> dict:
    return {
        "name": "Mobile Auth Flow",
        "version": "999001",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "1:0",
                    "name": "Auth Screens",
                    "type": "CANVAS",
                    "children": [
                        {
                            "id": "10:1",
                            "name": "ON_03C · Log In with Email",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 390, "height": 844},
                            "children": [
                                {
                                    "id": "10:2",
                                    "name": "Screen viewport",
                                    "type": "FRAME",
                                    "children": [
                                        {
                                            "id": "10:3",
                                            "name": "auth_login_email_screen",
                                            "type": "INSTANCE",
                                            "componentId": "comp:login",
                                            "children": [
                                                {
                                                    "id": "10:4",
                                                    "name": "status_bar",
                                                    "type": "FRAME",
                                                    "children": [],
                                                },
                                                {
                                                    "id": "10:5",
                                                    "name": "auth_login_form_container",
                                                    "type": "FRAME",
                                                    "children": [
                                                        {
                                                            "id": "10:6",
                                                            "name": "auth_login_field_password",
                                                            "type": "INSTANCE",
                                                            "children": [
                                                                {
                                                                    "id": "10:7",
                                                                    "name": "auth_login_toggle_password_visibility",
                                                                    "type": "VECTOR",
                                                                    "children": [],
                                                                }
                                                            ],
                                                        },
                                                        {
                                                            "id": "10:8",
                                                            "name": "auth_login_link_forgot_password",
                                                            "type": "TEXT",
                                                            "characters": "Forgot password?",
                                                        },
                                                    ],
                                                },
                                                {
                                                    "id": "10:9",
                                                    "name": "frame_1",
                                                    "type": "FRAME",
                                                    "children": [],
                                                },
                                            ],
                                        }
                                    ],
                                }
                            ],
                        },
                        {
                            "id": "20:1",
                            "name": "ON_02B · Sign Up Options · Android",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 500, "y": 0, "width": 390, "height": 844},
                            "children": [
                                {
                                    "id": "20:2",
                                    "name": "auth_signup_options_screen",
                                    "type": "INSTANCE",
                                    "children": [
                                        {
                                            "id": "20:3",
                                            "name": "auth_signup_field_email",
                                            "type": "FRAME",
                                            "children": [],
                                        },
                                        {
                                            "id": "20:4",
                                            "name": "auth_signup_btn_submit",
                                            "type": "INSTANCE",
                                            "children": [
                                                {
                                                    "id": "20:5",
                                                    "name": "Label",
                                                    "type": "TEXT",
                                                    "characters": "Sign Up",
                                                }
                                            ],
                                        },
                                    ],
                                }
                            ],
                        },
                    ],
                }
            ],
        },
    }


def test_layer_name_id_detection_and_scope_classification():
    assert layer_name_automation_id("auth_login_field_password") == "auth_login_field_password"
    assert layer_name_automation_id("auth_login_toggle_password_visibility") == "auth_login_toggle_password_visibility"
    assert layer_name_automation_id("auth_login_link_forgot_password") == "auth_login_link_forgot_password"
    assert layer_name_automation_id("auth_signup_options_screen") == "auth_signup_options_screen"
    assert layer_name_automation_id("auth_signup_field_email") == "auth_signup_field_email"
    assert layer_name_automation_id("auth_signup_btn_submit") == "auth_signup_btn_submit"
    # Reject generic Figma auto-names & titles
    assert layer_name_automation_id("frame_1") is None
    assert layer_name_automation_id("status_bar") is None
    assert layer_name_automation_id("home_indicator") is None
    assert layer_name_automation_id("ON_03C · Log In with Email") is None
    assert layer_name_automation_id("10:6") is None

    assert classify_locator_scope("auth_signup_options_screen") == "screen_id"
    assert classify_locator_scope("auth_login_form_container") == "container_id"
    assert classify_locator_scope("auth_login_field_password") == "element_id"
    assert classify_locator_scope("auth_signup_btn_submit") == "element_id"


def test_recursive_traversal_continues_after_parent_id_and_extracts_all_node_types():
    export = normalize_figma_rest_file(_sample_figma_rest_payload(), file_key="FILEKEY123")
    screens = {s["name"]: s for s in export["analysis"]["screens"]}
    assert len(screens) == 2

    login_comps = {c["locatorId"]: c for c in screens["ON_03C · Log In with Email"]["components"] if c.get("locatorId")}
    assert set(login_comps.keys()) == {
        "auth_login_email_screen",
        "auth_login_form_container",
        "auth_login_field_password",
        "auth_login_toggle_password_visibility",
        "auth_login_link_forgot_password",
    }
    assert login_comps["auth_login_email_screen"]["locatorScope"] == "screen_id"
    assert login_comps["auth_login_form_container"]["locatorScope"] == "container_id"
    assert login_comps["auth_login_field_password"]["role"] == "input"
    assert login_comps["auth_login_toggle_password_visibility"]["role"] == "toggle"
    assert login_comps["auth_login_link_forgot_password"]["role"] == "link"
    assert login_comps["auth_login_link_forgot_password"]["text"] == "Forgot password?"

    signup_comps = {c["locatorId"]: c for c in screens["ON_02B · Sign Up Options · Android"]["components"] if c.get("locatorId")}
    assert set(signup_comps.keys()) == {
        "auth_signup_options_screen",
        "auth_signup_field_email",
        "auth_signup_btn_submit",
    }
    assert signup_comps["auth_signup_btn_submit"]["text"] == "Sign Up"
    assert export["analysis"]["summary"]["uniqueLocatorIds"] == 8


def test_ingest_reimport_no_duplicates_and_preserves_verified_locators(db_session, tmp_path):
    p = Project(name="Layer ID Test", slug="layer-id-test")
    db_session.add(p)
    db_session.commit()

    raw_file = tmp_path / "figma_auth.json"
    raw_file.write_text(json.dumps(_sample_figma_rest_payload()), encoding="utf-8")

    r1 = ingest_figma_export(db_session, p.id, project_slug=p.slug, path=raw_file)
    assert r1["screens_upserted"] == 2
    locs_1 = db_session.query(Locator).filter_by(project_id=p.id).all()
    vals_1 = {l.value for l in locs_1}
    assert {
        "auth_login_email_screen",
        "auth_login_form_container",
        "auth_login_field_password",
        "auth_login_toggle_password_visibility",
        "auth_login_link_forgot_password",
        "auth_signup_options_screen",
        "auth_signup_field_email",
        "auth_signup_btn_submit",
    }.issubset(vals_1)
    # All newly extracted locators must be runtime-unverified (figma_extracted)
    assert all(l.verification_status == "figma_extracted" for l in locs_1)
    readiness_before = build_figma_readiness_report(db_session, p.id)
    assert readiness_before["summary"]["locators_total"] == len(locs_1)
    assert readiness_before["summary"]["locators_runtime_verified"] == 0
    assert readiness_before["automation_ready"] is False

    # Mark one locator runtime-verified, then re-import -> must NOT duplicate or downgrade verified
    verified_row = next(l for l in locs_1 if l.value == "auth_signup_btn_submit")
    verified_row.verification_status = "verified"
    db_session.commit()

    ingest_figma_export(db_session, p.id, project_slug=p.slug, path=raw_file)
    locs_2 = db_session.query(Locator).filter_by(project_id=p.id).all()
    assert len(locs_2) == len(locs_1)
    v_after = next(l for l in locs_2 if l.value == "auth_signup_btn_submit")
    assert v_after.verification_status == "verified"

    readiness = build_figma_readiness_report(db_session, p.id)
    assert readiness["summary"]["locators_total"] == len(locs_2)
    assert readiness["summary"]["locators_runtime_verified"] == 1
    assert readiness["summary"]["locators_screen_ids"] == 2
    assert readiness["summary"]["locators_container_ids"] == 1
    assert readiness["summary"]["locators_element_ids"] == 5
