import pytest

from keira.character import load_character
from keira.dataset.contact_sheet import build_contact_sheet
from keira.dataset.select import apply_selection, parse_selection


def test_parse_selection_ranges():
    assert parse_selection("1,4, 7-9", set(range(1, 37))) == [1, 4, 7, 8, 9]


def test_select_rejects_bad_numbers():
    with pytest.raises(ValueError) as e:
        parse_selection("3,3,99,abc", set(range(1, 37)))
    msg = str(e.value)
    assert "99" in msg and "abc" in msg and "3" in msg


def test_apply_selection_writes_captions(tmp_path, candidates_fixture):
    apply_selection(candidates_fixture, [1, 3], tmp_path / "train", load_character())
    names = sorted(p.name for p in (tmp_path / "train").iterdir())
    assert names == ["keira_01.png", "keira_01.txt", "keira_03.png", "keira_03.txt"]
    assert (tmp_path / "train/keira_01.txt").read_text(encoding="utf-8").startswith(
        "photo of k3ira woman"
    )


def test_apply_selection_missing_leaves_train_untouched(tmp_path, candidates_fixture):
    train = tmp_path / "train"
    train.mkdir()
    (train / "old.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="7"):
        apply_selection(candidates_fixture, [1, 7], train, load_character())
    assert [p.name for p in train.iterdir()] == ["old.txt"]


def test_apply_selection_clears_stale_files(tmp_path, candidates_fixture):
    train = tmp_path / "train"
    train.mkdir()
    (train / "old.txt").write_text("x", encoding="utf-8")
    apply_selection(candidates_fixture, [2], train, load_character())
    assert sorted(p.name for p in train.iterdir()) == ["keira_02.png", "keira_02.txt"]


def test_contact_sheet_lists_all_candidates(candidates_fixture):
    html = build_contact_sheet(candidates_fixture).read_text(encoding="utf-8")
    assert html.count("<img") == 3 and "candidate_02.png" in html
    assert 'charset="utf-8"' in html


def test_contact_sheet_skips_missing_png_and_uses_candidate_number(candidates_fixture):
    (candidates_fixture / "candidate_01.png").unlink()
    html = build_contact_sheet(candidates_fixture).read_text(encoding="utf-8")
    assert html.count("<img") == 2
    assert "candidate_01.png" not in html
    assert '<div class="num">2</div>' in html
