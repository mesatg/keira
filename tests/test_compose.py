import random

import pytest

from PIL import Image, ImageChops

from keira.compose import to_feed, to_story, mirror, wrap_overlay


def _raw(tmp_path, size, name="raw.png", fmt="PNG"):
    rng = random.Random(1)
    img = Image.new("RGB", size)
    img.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(size[0] * size[1])])
    p = tmp_path / name
    img.save(p, fmt)
    return p


def _open(p):
    return Image.open(p).convert("RGB")


def test_story_and_feed_sizes(tmp_path):
    assert Image.open(to_story(_raw(tmp_path, (576, 1024)), tmp_path / "s.png", None)).size == (1080, 1920)
    assert Image.open(to_feed(_raw(tmp_path, (768, 1024)), tmp_path / "f.png")).size == (1080, 1350)


def test_accepts_webp_input(tmp_path):
    raw = _raw(tmp_path, (576, 1024), "r.webp", "WEBP")
    assert Image.open(to_story(raw, tmp_path / "s.png", None)).size == (1080, 1920)


def test_overlay_changes_only_lower_half(tmp_path):
    raw = _raw(tmp_path, (576, 1024))
    base = _open(to_story(raw, tmp_path / "a.png", None))
    over = _open(to_story(raw, tmp_path / "b.png", "hello from LA"))
    bbox = ImageChops.difference(base, over).getbbox()
    assert bbox is not None
    assert bbox[1] > 1920 * 0.5


@pytest.mark.parametrize("position,lo,hi", [("top", 0.05, 0.32), ("center", 0.36, 0.64), ("bottom", 0.62, 0.95)])
def test_overlay_position_bands(tmp_path, position, lo, hi):
    raw = _raw(tmp_path, (576, 1024))
    base = _open(to_story(raw, tmp_path / "a.png", None))
    over = _open(to_story(raw, tmp_path / f"{position}.png", "hello", position))
    bbox = ImageChops.difference(base, over).getbbox()
    assert bbox is not None
    assert bbox[1] >= 1920 * lo and bbox[3] <= 1920 * hi


def test_no_overlay_is_plain_resize(tmp_path):
    raw = _raw(tmp_path, (576, 1024))
    a = _open(to_story(raw, tmp_path / "a.png", None))
    b = _open(to_story(raw, tmp_path / "b.png", ""))
    assert ImageChops.difference(a, b).getbbox() is None


def test_long_overlay_wraps_without_error(tmp_path):
    text = "x" * 9 + (" " + "word" * 2) * 7
    assert len(text) >= 70
    assert len(wrap_overlay(text)) >= 3
    to_story(_raw(tmp_path, (576, 1024)), tmp_path / "s.png", text)
    assert not list(tmp_path.glob("*.part"))


def test_mirror_twice_restores(tmp_path):
    p = to_feed(_raw(tmp_path, (768, 1024)), tmp_path / "f.png")
    orig = _open(p)
    mirror(p)
    assert ImageChops.difference(_open(p), orig).getbbox() is not None
    mirror(p)
    assert ImageChops.difference(_open(p), orig).getbbox() is None


def test_overlay_drops_emoji_the_font_cannot_draw():
    from keira.compose import renderable
    assert renderable("rainy friday ☔") == "rainy friday"
    assert renderable("goth era unlocked 🖤 lol") == "goth era unlocked lol"
    assert renderable("café – çok iyi") == "café – çok iyi"
