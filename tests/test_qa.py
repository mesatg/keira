import base64
from datetime import time

import pytest
from fakes import FakeClaude

from keira.character import Scene
from keira.content import PlannedItem, QAResult
from keira.qa import QA_SYSTEM, check_image, only_mirror_issue


def item() -> PlannedItem:
    return PlannedItem(
        id="story_1", kind="story", la_time=time(8, 30), overlay_text="hi",
        scene=Scene(setting="sunny Koreatown street", outfit="denim jacket",
                    lighting="soft morning light", framing="medium shot", expression="half-smile"),
    )


def result(**kw) -> QAResult:
    base = dict(passed=True, same_person=True, beauty_mark="left_cheek", issues=[])
    base.update(kw)
    return QAResult(**base)


def test_check_image_builds_two_images_then_text(tmp_path):
    ref = tmp_path / "ref.webp"
    cand = tmp_path / "cand.png"
    ref.write_bytes(b"REFBYTES")
    cand.write_bytes(b"CANDBYTES")
    expected = result()
    claude = FakeClaude([expected])

    out = check_image(claude, ref, cand, item())

    assert out is expected
    call = claude.calls[0]
    assert call["kind"] == "qa"
    assert call["effort"] == "medium"
    assert call["schema"] is QAResult
    assert call["system"] == QA_SYSTEM
    blocks = call["content"]
    assert [b["type"] for b in blocks] == ["image", "image", "text"]
    assert blocks[0]["source"] == {
        "type": "base64", "media_type": "image/webp",
        "data": base64.standard_b64encode(b"REFBYTES").decode("ascii"),
    }
    assert blocks[1]["source"]["media_type"] == "image/png"
    assert blocks[1]["source"]["data"] == base64.standard_b64encode(b"CANDBYTES").decode("ascii")
    assert "sunny Koreatown street" in blocks[2]["text"]
    assert "denim jacket" in blocks[2]["text"]
    assert "- earrings: thin silver hoop earrings" in blocks[2]["text"]


def test_candidate_media_type_by_suffix(tmp_path):
    ref = tmp_path / "ref.webp"
    ref.write_bytes(b"r")
    for name, mt in [("a.jpg", "image/jpeg"), ("a.jpeg", "image/jpeg"), ("a.webp", "image/webp")]:
        c = tmp_path / name
        c.write_bytes(b"c")
        claude = FakeClaude([result()])
        check_image(claude, ref, c, item())
        assert claude.calls[0]["content"][1]["source"]["media_type"] == mt


def test_unknown_suffix_rejected(tmp_path):
    ref = tmp_path / "ref.webp"
    ref.write_bytes(b"r")
    c = tmp_path / "a.gif"
    c.write_bytes(b"c")
    with pytest.raises(ValueError):
        check_image(FakeClaude([result()]), ref, c, item())


def test_system_prompt_mentions_key_rules():
    assert "no defined beauty mark" in QA_SYSTEM and "left cheek" not in QA_SYSTEM.lower()
    assert "passed" in QA_SYSTEM
    for word in ("text", "not_visible", "ear cuff"):
        assert word in QA_SYSTEM


def test_beauty_mark_side_never_fails(tmp_path):
    ref = tmp_path / "ref.webp"
    cand = tmp_path / "cand.png"
    ref.write_bytes(b"r")
    cand.write_bytes(b"c")
    claude = FakeClaude([result(passed=True, beauty_mark="right_cheek", issues=[])])
    out = check_image(claude, ref, cand, item())
    assert out.passed is True and out.issues == []


@pytest.mark.parametrize(
    "r,expected",
    [
        (result(passed=False, beauty_mark="right_cheek", issues=["beauty mark on wrong cheek"]), True),
        (result(passed=False, beauty_mark="left_cheek", issues=["beauty mark on wrong cheek"]), False),
        (result(passed=False, beauty_mark="not_visible", issues=["beauty mark missing"]), False),
        (result(passed=False, same_person=False, beauty_mark="right_cheek", issues=["beauty mark flipped"]), False),
        (result(passed=False, beauty_mark="right_cheek", issues=[]), False),
        (result(passed=False, beauty_mark="right_cheek", issues=["beauty mark flipped", "extra finger"]), False),
        (result(passed=False, beauty_mark="right_cheek", issues=["extra finger"]), False),
    ],
)
def test_only_mirror_issue(r, expected):
    assert only_mirror_issue(r) is expected


def test_not_same_person_forces_fail(tmp_path):
    ref = tmp_path / "ref.webp"
    cand = tmp_path / "cand.png"
    ref.write_bytes(b"R")
    cand.write_bytes(b"C")
    liar = result(passed=True, same_person=False)
    r = check_image(FakeClaude([liar]), ref, cand, item())
    assert r.passed is False and any("different person" in i for i in r.issues)


def test_small_moles_are_fine_only_conspicuous_spots_fail():
    assert "small natural moles" in QA_SYSTEM
    assert "extra mole" not in QA_SYSTEM
    assert "mole too prominent" in QA_SYSTEM


def test_extra_mole_is_not_a_mirror_fix():
    r = result(passed=False, beauty_mark="right_cheek", issues=["extra mole"])
    assert only_mirror_issue(r) is False


def pov_item() -> PlannedItem:
    it = item()
    return it.model_copy(update={"scene": it.scene.model_copy(update={"keira_visible": False})})


def test_scene_text_says_keira_visible(tmp_path):
    ref = tmp_path / "r.png"
    ref.write_bytes(b"r")
    for it, expect in [(item(), "Keira visible: yes"), (pov_item(), "Keira visible: no")]:
        claude = FakeClaude([result()])
        check_image(claude, ref, ref, it)
        assert expect in claude.calls[0]["content"][2]["text"]


def test_pov_result_not_forced_to_fail(tmp_path):
    ref = tmp_path / "r.png"
    ref.write_bytes(b"r")
    claude = FakeClaude([result(same_person=False, beauty_mark="right_cheek")])
    out = check_image(claude, ref, ref, pov_item())
    assert out.passed is True
    assert out.issues == []


def test_visible_result_still_forced_to_fail(tmp_path):
    ref = tmp_path / "r.png"
    ref.write_bytes(b"r")
    out = check_image(FakeClaude([result(same_person=False)]), ref, ref, item())
    assert out.passed is False and "different person" in out.issues


def test_qa_system_lenient_and_pov_rules():
    assert "earring color" in QA_SYSTEM
    assert "unexpected face" in QA_SYSTEM


def test_pov_unexpected_face_forces_fail(tmp_path):
    ref = tmp_path / "r.png"
    ref.write_bytes(b"r")
    claude = FakeClaude([result(passed=True, issues=["unexpected face"])])
    assert check_image(claude, ref, ref, pov_item()).passed is False


def test_qa_allows_normal_revealing_outfits():
    assert "is NOT a failure" in QA_SYSTEM and "sports bra" in QA_SYSTEM
    assert "cleavage-focused" not in QA_SYSTEM


def test_qa_checks_body_build():
    assert "slim body build" in QA_SYSTEM


def test_qa_checks_hand_anatomy_carefully():
    assert "two right hands" in QA_SYSTEM and "Count the fingers" in QA_SYSTEM
    assert "hand anatomy unclear" in QA_SYSTEM


def test_qa_allows_meaningful_text_but_not_brands():
    assert "background text makes a photo realistic and is fine" in QA_SYSTEM
    assert "draws the eye" in QA_SYSTEM
    assert "brand visible" in QA_SYSTEM and "garbled text" in QA_SYSTEM


def test_not_a_selfie_fails_a_selfie_item(tmp_path):
    ref, cand = tmp_path / "ref.webp", tmp_path / "cand.png"
    ref.write_bytes(b"r")
    cand.write_bytes(b"c")
    it = item()
    it.scene.framing = "selfie at arm's length"
    out = check_image(FakeClaude([result(passed=True, issues=["not a selfie"])]), ref, cand, it)
    assert out.passed is False
    assert "not a selfie" in QA_SYSTEM


@pytest.mark.parametrize("issue", ["gesture missing", "pointless hand", "mirror not visible"])
def test_hand_and_mirror_issues_force_fail(tmp_path, issue):
    ref, cand = tmp_path / "ref.webp", tmp_path / "cand.png"
    ref.write_bytes(b"r")
    cand.write_bytes(b"c")
    out = check_image(FakeClaude([result(passed=True, issues=[issue])]), ref, cand, item())
    assert out.passed is False and issue in QA_SYSTEM


def test_character_and_prompts_no_longer_carry_a_beauty_mark():
    from keira.character import load_character
    from keira.reels.quality import FINAL_SYSTEM, SCENE_SYSTEM

    assert not any("beauty mark" in t for t in load_character().fixed_traits)
    assert "beauty mark" not in SCENE_SYSTEM and "beauty mark" not in FINAL_SYSTEM
