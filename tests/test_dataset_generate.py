import json

from fakes import FakeGateway

from keira.character import load_character
from keira.dataset.generate import generate_candidates
from keira.dataset.scenes import dataset_scenes

OK = {"images": [{"url": "u"}], "has_nsfw_concepts": [False]}


def test_dataset_scenes_shape():
    s = dataset_scenes()
    assert len(s) == 36 and len({(x.framing, x.lighting) for x in s}) == 36
    assert s == dataset_scenes()


def test_generate_candidates_saves_and_manifests(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": f"u{i}"}], "has_nsfw_concepts": [False]} for i in range(3)])
    r = generate_candidates(gw, load_character(), tmp_path, dataset_scenes()[:3], "https://ref")
    assert [p.name for p in r.saved] == ["candidate_01.png", "candidate_02.png", "candidate_03.png"]
    assert gw.calls[0][0] == "reference_edit" and gw.calls[0][1]["image_url"] == "https://ref"
    assert set(json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))) == {p.name for p in r.saved}


def test_generate_candidates_skips_existing(tmp_path):
    (tmp_path / "candidate_01.png").write_bytes(b"old")
    gw = FakeGateway(results=[dict(OK)])
    r = generate_candidates(gw, load_character(), tmp_path, dataset_scenes()[:2], "https://ref")
    assert len(gw.calls) == 1 and [p.name for p in r.skipped] == ["candidate_01.png"]


def test_generate_candidates_drops_nsfw(tmp_path):
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [True]}])
    r = generate_candidates(gw, load_character(), tmp_path, dataset_scenes()[:1], "https://ref")
    assert r.saved == [] and r.failed == [(1, "nsfw")] and not (tmp_path / "candidate_01.png").exists()
    assert list(tmp_path.glob("*.part")) == []


def test_generate_candidates_continues_after_error(tmp_path):
    gw = FakeGateway(results=[dict(OK)] * 2, fail_on_call=1)
    r = generate_candidates(gw, load_character(), tmp_path, dataset_scenes()[:2], "https://ref")
    assert len(r.failed) == 1 and len(r.saved) == 1


def test_interrupted_download_leaves_no_final_file(tmp_path):
    class Boom(FakeGateway):
        def download(self, url, dest):
            dest.write_bytes(b"partial")
            raise RuntimeError("interrupted")

    gw = Boom(results=[dict(OK)])
    try:
        generate_candidates(gw, load_character(), tmp_path, dataset_scenes()[:1], "https://ref")
    except RuntimeError:
        pass
    assert not (tmp_path / "candidate_01.png").exists()
