import json

from fakes import FakeClaude, FakeGateway

from keira.character import load_character
from keira.content import QAResult
from keira.dataset.check import check_candidates
from keira.dataset.contact_sheet import build_contact_sheet
from keira.dataset.generate import V3_PREFIX, generate_candidates
from keira.dataset.select import apply_selection
from keira.dataset.v3_scenes import EXPRESSIONS, FRAMINGS, GESTURES, OUTFITS, SETTINGS, V3_COUNT, v3_scenes


def _qa(passed: bool, issues=()) -> QAResult:
    return QAResult(passed=passed, same_person=passed, beauty_mark="not_visible", issues=list(issues))


def test_v3_scenes_cover_every_list_and_stay_unique():
    scenes = v3_scenes()
    assert len(scenes) == V3_COUNT and len({s.expression for s in scenes}) == V3_COUNT
    joined = " | ".join(f"{s.expression} {s.framing} {s.outfit} {s.setting}" for s in scenes)
    for options in (EXPRESSIONS, GESTURES, FRAMINGS, OUTFITS, [place for place, _ in SETTINGS]):
        assert all(o in joined for o in options)


def test_v3_prefix_asks_for_clear_skin_and_new_pose(tmp_path):
    assert "no beauty marks" in V3_PREFIX and "new pose, expression" in V3_PREFIX
    gw = FakeGateway(results=[{"images": [{"url": "u"}], "has_nsfw_concepts": [False]}])
    generate_candidates(gw, load_character(), tmp_path, v3_scenes()[:1], "https://ref", prefix=V3_PREFIX)
    assert gw.calls[0][1]["prompt"].startswith(V3_PREFIX)


def _candidates(tmp_path, n=2):
    gw = FakeGateway(results=[{"images": [{"url": f"u{i}"}], "has_nsfw_concepts": [False]} for i in range(n)])
    generate_candidates(gw, load_character(), tmp_path, v3_scenes()[:n], "https://ref", prefix=V3_PREFIX)
    return tmp_path


def test_check_marks_manifest_and_skips_checked(tmp_path):
    cand = _candidates(tmp_path)
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"r")
    failed = check_candidates(FakeClaude([_qa(True), _qa(False, ["different person"])]), ref, cand)
    assert failed == {"candidate_02.png": ["different person"]}
    manifest = json.loads((cand / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["candidate_01.png"]["qa"]["passed"] is True
    again = FakeClaude([])
    assert check_candidates(again, ref, cand) == failed and again.calls == []
    sheet = build_contact_sheet(cand).read_text(encoding="utf-8")
    assert "QA ok" in sheet and "QA: different person" in sheet


def test_v3_captions_only_describe_what_changes(tmp_path):
    cand = _candidates(tmp_path / "c")
    apply_selection(cand, [1], tmp_path / "train", load_character(), v3=True)
    caption = (tmp_path / "train" / "keira_01.txt").read_text(encoding="utf-8")
    scene = v3_scenes()[0]
    assert caption.startswith("photo of k3ira woman, ") and scene.expression in caption and scene.outfit in caption
    for trait in load_character().fixed_traits:
        assert trait not in caption


def test_gym_scenes_follow_the_first_72_and_cover_leggings_and_gym():
    from keira.dataset.v3_scenes import GYM_COUNT, GYM_OUTFITS, all_v3_scenes, gym_scenes

    scenes = gym_scenes()
    assert all_v3_scenes()[V3_COUNT:V3_COUNT + GYM_COUNT] == scenes
    assert {s.outfit for s in scenes} == set(GYM_OUTFITS) and sum("leggings" in s.outfit for s in scenes) >= 12


def test_fitted_scenes_follow_the_gym_batch():
    from keira.dataset.v3_scenes import FITTED_COUNT, GYM_COUNT, all_v3_scenes, fitted_scenes

    assert len(all_v3_scenes()) == V3_COUNT + GYM_COUNT + FITTED_COUNT
    assert all_v3_scenes()[-FITTED_COUNT:] == fitted_scenes()
    assert all("leggings" in s.outfit and ("snug" in s.outfit or "skin-tight" in s.outfit) for s in fitted_scenes())
