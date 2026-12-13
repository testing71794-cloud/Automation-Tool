"""Import Figma frames fetched via the Figma MCP (saved raw responses) into a project as a supplement export.

Deterministic, zero AI, no live Figma calls (works only from the saved raw MCP responses listed in the spec).
Steps: SQLite backup (backup API) → snapshot → one versioned export JSON per reference document (SHA-256) →
supplement ingest (new node ids only; existing screens untouched; never the project's primary export) →
link frames to open ``figref:missing:*`` questions → QA for near matches / candidate frames → reference apply
(NAV-PATH-001 + TC-SEQ-001 gates) → snapshot. Usage:
    python scripts/import_figma_mcp_frames.py --spec scripts/figma_mcp_specs/hp-sprocket-sense-20261207.json [--dry-run]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from sqlalchemy import select  # noqa: E402

from app.database import SessionLocal, engine  # noqa: E402
from app.migrations import _backup  # noqa: E402
from app.models import Project, QAClarification  # noqa: E402
from app.services import figma_mcp_import as fmi  # noqa: E402
from app.services.figma_ingest import ingest_figma_export  # noqa: E402
from app.services.figma_reference_docs import (  # noqa: E402
    QA_KEY_PREFIX,
    _dumps,
    _loads,
    _upsert_qa,
    apply_reference_docs,
    build_reference_report,
    link_imported_frames,
)
from ingest_figma_reference_docs import snapshot  # noqa: E402


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _wanted(db, pid: int, key_suffix: str) -> list[str]:
    q = db.scalar(select(QAClarification).where(QAClarification.project_id == pid,
                                                QAClarification.question_key == f"{QA_KEY_PREFIX}:missing:{key_suffix}"))
    if q is None:
        return []
    ev = _loads(q.evidence_json, {})
    return [x["title"] for x in (ev.get("missing") or []) + (ev.get("no_element_data") or [])]


def build_exports(spec: dict, db, pid: int) -> dict[str, dict]:
    raw = ROOT / spec["raw_dir"]
    nodes: list[dict] = []
    for name, meta in spec["metadata_files"].items():
        for n in fmi.parse_metadata((raw / name).read_text(encoding="utf-8")):
            n["source_file"] = name
            n["page"] = meta["page"]
            nodes.append(n)
    by_id: dict[str, dict] = {}
    for n in nodes:  # the deepest layer tree for an id wins (frame-level dumps list symbols without children)
        old = by_id.get(n["id"])
        if old is None or len(n["children"]) > len(old["children"]):
            if old is not None and not n["parents"]:
                n = {**n, "parents": old["parents"], "page": old["page"]}
            by_id[n["id"]] = n
    page_rank = {name: meta["rank"] for name, meta in spec["metadata_files"].items()}
    dc: dict[str, dict] = {}
    for name in spec["design_context_files"]:
        for fid, fr in fmi.design_context_frames((raw / name).read_text(encoding="utf-8")).items():
            dc.setdefault(fid, fr | {"raw_file": name})
    raw_files = [{"file": p.name, "sha256": _sha(p), "bytes": p.stat().st_size} for p in sorted(raw.iterdir()) if p.is_file()]
    file_key, fetched_at = spec["file_key"], spec["fetched_at"]

    def entry(node: dict, section: str, title: str | None, match: str | None, others: list[str], platform: str | None) -> dict:
        if node["id"] in dc:
            els, src = dc[node["id"]]["elements"], "get_design_context"
        else:
            els = fmi.metadata_elements(nodes_for_tree, node["id"])
            src = "get_metadata (layer names only, no text)" if els else "get_metadata (frame only, children not fetched)"
        return fmi.screen_entry(node=node, file_key=file_key, section=section, fetched_at=fetched_at, page=node.get("page"),
                                elements=els, content_source=src, matched_title=title, match=match, other_node_ids=others,
                                platform=platform)

    nodes_for_tree = list(by_id.values())
    exports: dict[str, dict] = {}
    for key, cfg in spec["documents"].items():
        wanted = _wanted(db, pid, key)
        found = fmi.match_frames(wanted, nodes, page_rank=page_rank)
        screens: list[dict] = []
        if cfg.get("import_all_frames_under"):
            for cid in cfg["import_all_frames_under"]:
                for fid in by_id[cid]["children"]:
                    n = by_id[fid]
                    title = n["name"] if n["name"] in wanted else None
                    others = [x["id"] for x in nodes if x["name"] == n["name"] and x["id"] != fid and x["type"] == "symbol"]
                    screens.append(entry(n, cfg["section"], title, "exact" if title else None, others, cfg.get("platform")))
        elif cfg.get("match_names"):
            for title, m in found.items():
                if m["status"] == "found":
                    n = by_id.get(m["node"]["id"], m["node"])
                    screens.append(entry(n, cfg["section"], title, m["match"], m["other_node_ids"], None))
        exports[key] = {
            "format": fmi.FORMAT, "format_version": 1, "source": "Figma MCP", "via": spec["via"],
            "fileKey": file_key, "exportedAt": fetched_at, "fetched_at": fetched_at, "project_slug": spec["project_slug"],
            "reference_document_key": f"{QA_KEY_PREFIX}:missing:{key}", "section": cfg["section"],
            "figma_section_node_id": cfg.get("section_node_id"), "candidate_only": bool(cfg.get("candidate_only")),
            "locators": "none created — elements are keyed by Figma node id; no tid:/test IDs in the fetched layers",
            "prototype_reactions": "not available from get_design_context/get_metadata (none stored)",
            "raw_files": raw_files,
            "match_summary": {s: [t for t, m in found.items() if m["status"] == s] for s in ("found", "near_match", "not_found")},
            "near_matches": {t: m["candidates"] for t, m in found.items() if m["status"] == "near_match"},
            "candidates": {t: {"node_id": m["node"]["id"], "type": m["node"]["type"], "name": m["node"]["name"], "page": m["node"].get("page"),
                               "other_node_ids": m["other_node_ids"]} for t, m in found.items() if m["status"] == "found"},
            "screens": [] if cfg.get("candidate_only") else screens,
        }
    return exports


def ensure_followup_questions(db, pid: int, exports: dict[str, dict], spec: dict) -> dict:
    created: list[int] = []
    existing: list[int] = []
    for key, ex in exports.items():
        for title, cands in ex["near_matches"].items():
            code = title.split("_", 2)[0] + "_" + title.split("_", 2)[1]
            opts = [{"label": f"{c['name']} (Figma node {c['id']}, {c['type']}, file {ex['fileKey']})", "value": c["id"]} for c in cands]
            opts.append({"label": "None of these — frame is not in this Figma file", "value": "none"})
            row, new = _upsert_qa(
                db, pid, f"{QA_KEY_PREFIX}:nearmatch:{code}", module=title[:256], category="screen_mapping", screen_id=None,
                requirement_ref=f"Figma export frame {title}"[:256], priority="medium",
                question=(f"The Figma export frame '{title}' has no Figma frame with that exact name in file {ex['fileKey']}. "
                          f"Same frame code in Figma: {', '.join(o['label'] for o in opts[:-1])}. Is it the same frame?"),
                reason="Frame names are matched exactly; a different name with the same code is never imported silently.",
                evidence_json=_dumps({"source": "Figma MCP", "file_key": ex["fileKey"], "fetched_at": ex["fetched_at"],
                                      "reference_document_key": ex["reference_document_key"], "export_title": title, "figma_candidates": cands}),
                options_json=_dumps(opts), impacted_json=_dumps({"nav_flow_ids": [], "case_ids": [], "script_ids": []}),
            )
            (created if new else existing).append(row.id)
        if ex["candidate_only"] and ex["candidates"]:
            lines = [f"{t} → node {c['node_id']} ({c['type']}, {c['page']})" for t, c in ex["candidates"].items()]
            blocked = ", ".join(spec.get("blocked_file_keys", {}))
            row, new = _upsert_qa(
                db, pid, f"{QA_KEY_PREFIX}:candidate:{key}", module=ex["section"][:256], category="screen_mapping", screen_id=None,
                requirement_ref=f"Figma export {ex['section']}"[:256], priority="high",
                question=(f"The {len(lines)} '{ex['section']}' frames in this project were imported from file {blocked} without child "
                          f"nodes, and that file is not accessible to the Figma MCP. File {ex['fileKey']} has frames with the same "
                          f"names but different node ids: {'; '.join(lines)}. Should these be used as the element source for the "
                          "existing screens?"),
                reason="Same name in another Figma file is not proof of the same design; existing screen node ids are never remapped without QA.",
                evidence_json=_dumps({"source": "Figma MCP", "file_key": ex["fileKey"], "fetched_at": ex["fetched_at"],
                                      "blocked_file_keys": spec.get("blocked_file_keys"), "candidates": ex["candidates"]}),
                options_json=_dumps([{"label": f"Yes — fetch and use the {ex['fileKey']} frames", "value": "use_candidates"},
                                     {"label": "No — provide the original file's frames", "value": "original_file"}]),
                impacted_json=_dumps({"nav_flow_ids": [], "case_ids": [], "script_ids": []}),
            )
            (created if new else existing).append(row.id)
    db.commit()
    return {"created_ids": created, "existing_ids": existing}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--actor", default="system:figma-mcp-import")
    ap.add_argument("--dry-run", action="store_true", help="build and summarise the exports; write nothing")
    args = ap.parse_args()
    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    pid = int(spec["project_id"])
    out: dict = {"spec": str(args.spec), "dry_run": args.dry_run}
    with SessionLocal() as db:
        if db.get(Project, pid) is None:
            raise SystemExit(f"Project {pid} not found")
        exports = build_exports(spec, db, pid)
        out["exports"] = {k: {"screens": len(v["screens"]),
                              "with_elements": sum(1 for s in v["screens"] if s["components"]),
                              "with_text": sum(1 for s in v["screens"] if any(c.get("expectedBehavior") for c in s["components"])),
                              **{s: v["match_summary"][s] for s in ("near_match", "not_found")},
                              "found": len(v["match_summary"]["found"])} for k, v in exports.items()}
        if args.dry_run:
            print(json.dumps(out, indent=1, ensure_ascii=False))
            return
        raw = engine.raw_connection()
        try:
            out["backup"] = str(_backup(raw.driver_connection, engine.url.database, "pre-figma-mcp-import"))
        finally:
            raw.close()
        out["before"] = snapshot(db, pid)
        out_dir = ROOT / spec["out_dir"]
        manifest: list[dict] = []
        out["ingest"] = {}
        for key, ex in exports.items():
            w = fmi.write_versioned(out_dir, f"{key}.figma_mcp", ex)
            manifest.append({"document_key": key, "section": ex["section"], **w, "screens": [s["id"] for s in ex["screens"]]})
            if ex["screens"]:
                res = ingest_figma_export(db, pid, project_slug=spec["project_slug"], path=w["path"], supplement=f"figma_mcp:{key}")
                out["ingest"][key] = {k: res[k] for k in ("figma_version_id", "screens_upserted", "screens_skipped_existing",
                                                          "elements_upserted", "file_key", "source_hash")}
                out["ingest"][key]["locators"] = res["locators"]
        (out_dir / "manifest.json").write_text(json.dumps({"fetched_at": spec["fetched_at"], "file_key": spec["file_key"],
                                                           "via": spec["via"], "mcp_calls": spec["mcp_calls"],
                                                           "blocked_file_keys": spec.get("blocked_file_keys"),
                                                           "files": manifest}, indent=1, ensure_ascii=False), encoding="utf-8")
        report = build_reference_report(db, pid)
        source = {"via": "Figma MCP", "file_key": spec["file_key"], "fetched_at": spec["fetched_at"],
                  "exports": [{"file": Path(m["path"]).name, "sha256": m["sha256"]} for m in manifest]}
        out["qa_links"] = link_imported_frames(db, pid, report, source=source, actor=args.actor)
        out["qa_followups"] = ensure_followup_questions(db, pid, exports, spec)
        apply = apply_reference_docs(db, pid, actor=args.actor)
        out["apply"] = {k: v for k, v in apply.items() if k != "report"}
        out["report_counts"] = apply["report"]["counts"]
        out["after"] = snapshot(db, pid)
    dest = args.out or ROOT / "logs" / f"figma_mcp_import_{spec['fetched_at'][:10].replace('-', '')}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("backup", "before", "after", "exports", "qa_links", "qa_followups", "report_counts")},
                     indent=1, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
