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


@pytest.fixture(autouse=True)
def _trend_limit_for_tests(monkeypatch):
    """Budget tests were written against a 5 $ weekly trend limit; pin it so they keep testing the rules.

    The real value lives in config.TREND_WEEKLY_LIMIT_USD (see test_trend_weekly_limit_value)."""
    from keira import config
    from keira.trends import scan

    monkeypatch.setattr(config, "TREND_WEEKLY_LIMIT_USD", 5.0)
    monkeypatch.setattr(scan, "TREND_WEEKLY_LIMIT_USD", 5.0)


@pytest.fixture
def only_keyframe_in_base(monkeypatch):
    """Leaves the base catalog with flux only, so a test can bring its own kling_i2v, lipsync and voice tools."""
    from keira.reels import catalog

    monkeypatch.setattr(catalog, "BASE_TOOLS", [t for t in catalog.BASE_TOOLS if t.name == "flux_keyframe"])
