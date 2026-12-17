"""Explicit source-version migration; keep the original dataset and reviews intact."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil

from .dataset import DATA, ROOT, sha256, validate

PLAN_PATHS = {"docs/orchestration/clarifier-improvement-plan.md",
              "docs/orchestration/clarifier-model-evaluation-plan.md"}


def migrate(source, destination, *, reviewer, reason):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if destination.exists() or source in destination.parents:
        raise ValueError("new sibling/output directory required; never overwrite dataset")
    if not reviewer.strip() or not reason.strip():
        raise ValueError("explicit source review required")
    old = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    for path, expected in old["files_sha256"].items():
        if sha256(source / path) != expected:
            raise ValueError("dataset file changed: " + path + "; preserve/review separately")
    changes = {}
    for path, previous in old["sources_sha256"].items():
        current = sha256(ROOT / path)
        if current != previous:
            if path not in PLAN_PATHS:
                raise ValueError("unexpected source drift: " + path)
            changes[path] = {"previous": previous, "current": current}
    if not changes:
        raise ValueError("no plan source drift to migrate")
    if old.get("human_approved_count", 0):
        raise ValueError("approved labels need explicit re-review before migration")
    # Do not rewrite labels or claim a human approval. Preserve provenance and bytes.
    shutil.copytree(source, destination)
    (destination / "manifest.previous.json").write_bytes((source / "manifest.json").read_bytes())
    new = dict(old)
    new["version"] = "0.1.1"
    new["source_migration"] = {"from_version": old["version"], "changes": changes,
                               "reviewer": reviewer, "reason": reason,
                               "at": datetime.now(timezone.utc).isoformat(),
                               "labels_changed": False}
    new["sources_sha256"] = {**old["sources_sha256"], **{k: v["current"] for k, v in changes.items()}}
    (destination / "manifest.json").write_text(json.dumps(new, ensure_ascii=False, indent=2)+"\n",
                                                encoding="utf-8")
    return validate(destination)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", type=Path, default=DATA)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--reviewer", required=True)
    ap.add_argument("--reason", required=True)
    args = ap.parse_args()
    print(json.dumps(migrate(args.source, args.out, reviewer=args.reviewer, reason=args.reason),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
