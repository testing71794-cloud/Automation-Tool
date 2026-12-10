"""Consistent SQLite snapshot (online backup API, integrity checked; never overwrites source)."""
from pathlib import Path
import argparse, sqlite3, hashlib, json
from datetime import datetime, timezone

def backup(source: Path, target: Path) -> dict:
    if not source.is_file() or source.resolve() == target.resolve() or target.exists():
        raise ValueError("Source must exist and target must be a new file")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True,timeout=15) as src, sqlite3.connect(target) as dst:
            src.backup(dst, pages=256, sleep=.1)
            if dst.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
                raise RuntimeError("Backup integrity check failed")
    except Exception:
        target.unlink(missing_ok=True)
        raise
    with target.open("rb") as fp:
        digest=hashlib.file_digest(fp,"sha256").hexdigest()
    return {"file":str(target),"sha256":digest,"integrity_check":"ok",
            "utc":datetime.now(timezone.utc).isoformat()}

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("source",type=Path);p.add_argument("target",type=Path)
    a=p.parse_args()
    print(json.dumps(backup(a.source,a.target),indent=2))
