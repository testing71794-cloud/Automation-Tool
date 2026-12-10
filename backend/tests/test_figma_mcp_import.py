"""Figma MCP frame import: design-context parsing, exact-name matching, supplement ingest, figref:missing linking."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from app.database import Base, SessionLocal, engine, init_db
from app.models import Element, FigmaVersion, Locator, Project, QAClarification, Screen
from app.services import figma_ingest
from app.services import figma_mcp_import as fmi
from app.services import figma_reference_docs as frd
from tests.test_helpers import ensure_test_admin

CODE = '''const img = `${p}/a.svg`;

function OkButton({ className }: { className?: string }) {
  return (
    <div className={className || "x"} data-node-id="9:1" data-name="Primary">
      <p className="t" data-node-id="9:2">OK</p>
    </div>
  );
}

function Ad04TransmitError({ className }: { className?: string }) {
  return (
    <div className={className || "a"} data-node-id="2245:36906" data-name="AD_04_Transmit Error">
      <p className="b" data-node-id="2245:29249">
        AD_04_Transmit Error
      </p>
      <div className="c" data-node-id="I2216:9575;2220:10131" data-name="Pop Up" style={{ backgroundImage: "url(\\"data:image/svg+xml;utf8,<svg viewBox='0 0 1 1'></svg>\\")" }}>
        <img alt="" src={img} />
        <div className="d" data-node-id="I2216:9575;2220:10150">
          <p className="e">Data transmission error! Please try printing again.</p>
        </div>
        <OkButton className="y" />
      </div>
    </div>
  );
}

export default function Content() {
  return (
    <div data-node-id="2215:28034" data-name="Content">
      <Ad04TransmitError className="z" />
    </div>
  );
}
SUPER CRITICAL: trailing instructions that must not become text
'''


def setup_module() -> None:
    assert "portal_test.db" in str(engine.url), "Tests must never run against data/portal.db"
    Base.metadata.drop_all(bind=engine)
    init_db()
    ensure_test_admin()


def test_design_context_frames_keep_node_ids_and_exact_text() -> None:
    fr = fmi.design_context_frames(CODE, ["2245:36906"])["2245:36906"]
    assert fr["name"] == "AD_04_Transmit Error"
    els = {e["id"]: e for e in fr["elements"]}
    assert els["2245:29249"]["text"] == "AD_04_Transmit Error"
    assert els["I2216:9575;2220:10150"]["text"] == "Data transmission error! Please try printing again."
    assert els["9:2"]["text"] == "OK" and els["9:2"]["via_component"] == "OkButton"
    assert not any("/p>" in (e.get("text") or "") or "SUPER" in (e.get("text") or "") for e in fr["elements"])


def test_match_frames_exact_normalized_near_and_missing() -> None:
    nodes = [
        {"id": "1:1", "type": "instance", "name": "DE_07D_Switch Unsuccessful", "source_file": "b"},
        {"id": "1:2", "type": "symbol", "name": "DE_07D_Switch Unsuccessful", "source_file": "a"},
        {"id": "1:3", "type": "symbol", "name": "DE_02K_Update Downloading", "source_file": "a"},
        {"id": "1:4", "type": "symbol", "name": "DE_02J_Update Downloading", "source_file": "a"},
    ]
    m = fmi.match_frames(["DE_07D_SwitchUnsuccessful", "DE_02K_Update Installing", "DE_02J_Update Downloading", "DE_08A_Update Available"],
                         nodes, page_rank={"a": 0, "b": 1})
    assert m["DE_07D_SwitchUnsuccessful"]["match"] == "normalized" and m["DE_07D_SwitchUnsuccessful"]["node"]["id"] == "1:2"
    assert m["DE_07D_SwitchUnsuccessful"]["other_node_ids"] == ["1:1"]
    assert m["DE_02K_Update Installing"]["status"] == "near_match"
    assert m["DE_02J_Update Downloading"]["match"] == "exact"
    assert m["DE_08A_Update Available"]["status"] == "not_found"


def _export(path, screens: list[dict]) -> None:
    path.write_text(json.dumps({"format": fmi.FORMAT, "fileKey": "FKEYFKEYFKEYFKEYFKEYFK", "exportedAt": "2026-12-07T18:46:00+05:30",
                                "screens": screens}), encoding="utf-8")


def test_supplement_ingest_adds_new_screens_only_and_never_becomes_primary(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(figma_ingest, "_archive_export", lambda slug, source, h: source)
    primary = tmp_path / "primary.json"
    _export(primary, [{"id": "5:1", "name": "MS_01A_Home", "components": [{"id": "5:2", "name": "Title", "type": "text"}]}])
    with SessionLocal() as db:
        p = Project(name=f"Mcp-{uuid.uuid4().hex[:5]}", slug=f"mcp-{uuid.uuid4().hex[:6]}")
        db.add(p)
        db.commit()
        figma_ingest.ingest_figma_export(db, p.id, project_slug=p.slug, path=primary, seed_nav_flows=False)
        node = {"id": "2245:36906", "type": "symbol", "name": "AD_04_Transmit Error", "parents": [("2215:28034", "Content")]}
        frames = fmi.design_context_frames(CODE, ["2245:36906"])
        new = fmi.screen_entry(node=node, file_key="FKEYFKEYFKEYFKEYFKEYFK", section="Android Errors", fetched_at="2026-12-07",
                               page="Error Pop Ups", elements=frames["2245:36906"]["elements"], content_source="get_design_context")
        supp = tmp_path / "supp.json"
        _export(supp, [{"id": "5:1", "name": "RENAMED", "components": []}, new])
        res = figma_ingest.ingest_figma_export(db, p.id, project_slug=p.slug, path=supp, supplement="figma_mcp:Android_Errors")
        assert res["screens_upserted"] == 1 and res["screens_skipped_existing"] == ["5:1"]
        home = db.scalar(select(Screen).where(Screen.project_id == p.id, Screen.figma_node_id == "5:1"))
        assert home.name == "MS_01A_Home"
        ad = db.scalar(select(Screen).where(Screen.project_id == p.id, Screen.figma_node_id == "2245:36906"))
        assert json.loads(ad.fingerprint)["provenance"]["source"] == "figma_mcp"
        keys = {e.element_key: e for e in db.scalars(select(Element).where(Element.screen_id == ad.id)).all()}
        assert keys["I2216:9575;2220:10150"].expected_copy.startswith("Data transmission error!")
        assert db.scalars(select(Locator).where(Locator.project_id == p.id, Locator.screen_id == ad.id)).all() == []
        v = db.get(FigmaVersion, res["figma_version_id"])
        assert v.notes.startswith(figma_ingest.SUPPLEMENT_NOTE_PREFIX)
        assert figma_ingest.resolve_export_path(None, db=db, project_id=p.id)[0] == primary
        # A frame imported frame-only by a supplement receives its elements from a later supplement.
        later = tmp_path / "later.json"
        richer = {**new, "components": new["components"] + [{"id": "I2216:9575;9:9", "name": "Extra", "type": "text"}]}
        _export(later, [{"id": "5:1", "name": "RENAMED", "components": []}, richer])
        res2 = figma_ingest.ingest_figma_export(db, p.id, project_slug=p.slug, path=later, supplement="figma_mcp:Android_Errors")
        assert res2["screens_skipped_existing"] == ["5:1"] and res2["screens_upserted"] == 1
        assert db.scalar(select(Element).where(Element.screen_id == ad.id, Element.element_key == "I2216:9575;9:9")) is not None
        assert db.get(Screen, home.id).name == "MS_01A_Home"


def test_link_imported_frames_closes_only_fully_imported_documents() -> None:
    with SessionLocal() as db:
        p = Project(name=f"Link-{uuid.uuid4().hex[:5]}", slug=f"link-{uuid.uuid4().hex[:6]}")
        db.add(p)
        db.flush()
        rows = {}
        for doc, codes in (("Android Errors", ["AD_04", "AD_16"]), ("DE Devices", ["DE_00A", "DE_08A"])):
            q = QAClarification(project_id=p.id, question_key=f"figref:missing:{frd._safe(doc)}", status="open", category="missing_screen",
                                module=doc, priority="high", question="Provide Figma JSON", reason="r",
                                evidence_json=json.dumps({"missing": [{"code": c, "title": c} for c in codes], "no_element_data": []}),
                                history_json="[]")
            db.add(q)
            rows[doc] = q
        db.commit()
        report = {
            "by_document": [{"document": "Android Errors", "missing": [], "no_element_data": []},
                            {"document": "DE Devices", "missing": [{"code": "DE_08A"}], "no_element_data": []}],
            "mapping": {"AD_04": {"title": "AD_04_Transmit Error", "status": "mapped", "screen_id": 1, "candidates": []},
                        "AD_16": {"title": "AD_16_Incorrect Paper Type", "status": "ambiguous", "screen_id": None,
                                  "candidates": [{"screen_id": 2}, {"screen_id": 3}]},
                        "DE_00A": {"title": "DE_00A_Bluetooth Screen", "status": "mapped", "screen_id": 4, "candidates": []},
                        "DE_08A": {"title": "DE_08A_Update Available", "status": "missing", "screen_id": None, "candidates": []}},
        }
        src = {"via": "Figma MCP", "file_key": "FKEY", "fetched_at": datetime.now(timezone.utc).isoformat()}
        res = frd.link_imported_frames(db, p.id, report, source=src, actor="test")
        assert res["closed"] == [rows["Android Errors"].id]
        assert res["partial"] == [{"id": rows["DE Devices"].id, "linked": 1, "remaining": 1}]
        a = db.get(QAClarification, rows["Android Errors"].id)
        assert a.status == "approved" and json.loads(a.answer_meta_json)["resolution_source"] == "Figma"
        d = db.get(QAClarification, rows["DE Devices"].id)
        assert d.status == "open" and json.loads(d.evidence_json)["figma_import_links"][0]["still_missing"] == ["DE_08A"]
        # The apply refresh keeps the link record on open questions.
        frd._upsert_qa(db, p.id, d.question_key, evidence_json=json.dumps({"missing": [{"code": "DE_08A"}]}))
        assert json.loads(db.get(QAClarification, d.id).evidence_json)["figma_import_links"]
