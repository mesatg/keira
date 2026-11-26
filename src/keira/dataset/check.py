"""Automatic first pass over training candidates: the same QA the stories use, saved in the manifest."""

import json
from datetime import time
from pathlib import Path

from keira.character import Scene
from keira.content import PlannedItem
from keira.qa import check_image


def check_candidates(claude, reference: Path, candidates_dir: Path) -> dict[str, list[str]]:
    """QA every candidate not checked yet; returns {name: issues} for the ones that failed."""
    manifest_path = candidates_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    failed: dict[str, list[str]] = {}
    for name, entry in manifest.items():
        if "qa" not in entry:
            item = PlannedItem(id="post_1", kind="feed", la_time=time(12), scene=Scene(**entry["scene"]))
            result = check_image(claude, reference, candidates_dir / name, item)
            entry["qa"] = {"passed": result.passed, "issues": result.issues}
            tmp = manifest_path.with_name(manifest_path.name + ".tmp")
            tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(manifest_path)
        if not entry["qa"]["passed"]:
            failed[name] = entry["qa"]["issues"]
    return failed
