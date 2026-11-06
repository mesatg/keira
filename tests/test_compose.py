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


@pytest.mark.parametrize("capture", ["soft_focus", "motion_blur", "shaky", "grainy_low_light", "washed_out"])
def test_amateur_capture_changes_image_keeps_size(tmp_path, capture):
    raw = _raw(tmp_path, (576, 1024))
    clean = _open(to_story(raw, tmp_path / "clean.png", None))
    rough = _open(to_story(raw, tmp_path / "rough.png", None, capture=capture))
    assert rough.size == clean.size
    assert ImageChops.difference(clean, rough).getbbox() is not None
    assert (tmp_path / "rough.jpg").exists()


def test_clean_capture_is_default(tmp_path):
    raw = _raw(tmp_path, (576, 1024))
    a = _open(to_story(raw, tmp_path / "a.png", None))
    b = _open(to_story(raw, tmp_path / "b.png", None, capture="clean"))
    assert ImageChops.difference(a, b).getbbox() is None


def test_feed_takes_capture_too(tmp_path):
    raw = _raw(tmp_path, (832, 1040))
    clean = _open(to_feed(raw, tmp_path / "clean.png"))
    rough = _open(to_feed(raw, tmp_path / "rough.png", capture="soft_focus"))
    assert ImageChops.difference(clean, rough).getbbox() is not None


def test_overlay_text_stays_crisp_on_blurred_photo(tmp_path):
    raw = _raw(tmp_path, (576, 1024))
    plain = _open(to_story(raw, tmp_path / "plain.png", None, capture="soft_focus"))
    texted = _open(to_story(raw, tmp_path / "texted.png", "hi from LA", capture="soft_focus"))
    # pure white text pixels survive: the overlay is drawn after the blur
    box = ImageChops.difference(plain, texted).getbbox()
    assert box is not None
    assert (255, 255, 255) in set(texted.crop(box).getdata())


def test_post_teaser_is_a_story_with_the_post_as_a_card(tmp_path):
    from keira.compose import to_post_teaser

    post = tmp_path / "post_1.png"
    Image.new("RGB", (1080, 1350), (200, 30, 30)).save(post)
    out = to_post_teaser(post, tmp_path / "teaser.png", "new post")
    img = Image.open(out)
    assert img.size == (1080, 1920)
    assert img.getpixel((540, 1100))[:3] == (200, 30, 30)  # the post card, sharp, in the middle
    assert img.getpixel((20, 20))[0] < 200  # darkened blurred background around it
    assert (tmp_path / "teaser.jpg").exists()
