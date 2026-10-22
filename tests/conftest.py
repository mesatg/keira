import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from keira.dataset.scenes import dataset_scenes  # noqa: E402


@pytest.fixture
def candidates_fixture(tmp_path):
    d = tmp_path / "candidates"
    d.mkdir()
    manifest = {}
    for i, scene in enumerate(dataset_scenes()[:3], start=1):
        name = f"candidate_{i:02d}.png"
        (d / name).write_bytes(b"\x89PNG fake")
        manifest[name] = {"prompt": f"p{i}", "scene": scene.model_dump()}
    (d / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return d
