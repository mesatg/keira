import textwrap
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from keira.config import ROOT

FONT_FILE = ROOT / "assets/fonts/Poppins-SemiBold.ttf"
STORY_SIZE = (1080, 1920)
FEED_SIZE = (1080, 1350)
FONT_SIZE = 54
WRAP_CHARS = 22
STROKE = 3
LINE_SPACING = 1.2
TEXT_CENTER_Y = {"top": 0.22, "center": 0.50, "bottom": 0.72}


def _cover(raw: Path, size: tuple[int, int]) -> Image.Image:
    with Image.open(raw) as img:
        return ImageOps.fit(img.convert("RGB"), size, Image.Resampling.LANCZOS, centering=(0.5, 0.5))


JPEG_QUALITY = 92


def _save_atomic(img: Image.Image, out: Path, fmt: str, **options) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    try:
        img.save(tmp, format=fmt, **options)
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)


def _save_png(img: Image.Image, out: Path, *, jpeg: bool = False) -> Path:
    _save_atomic(img, out, "PNG")
    if jpeg:  # Instagram's image_url accepts JPEG only
        _save_atomic(img.convert("RGB"), out.with_suffix(".jpg"), "JPEG", quality=JPEG_QUALITY)
    return out


def ensure_jpeg(png: Path) -> Path:
    """The JPEG twin of a final PNG, created from it when missing (days composed before JPEGs existed)."""
    jpg = png.with_suffix(".jpg")
    if not jpg.exists():
        with Image.open(png) as img:
            _save_atomic(img.convert("RGB"), jpg, "JPEG", quality=JPEG_QUALITY)
    return jpg


def renderable(text: str) -> str:
    """Drop emoji and symbols the overlay font has no glyph for (they render as boxes)."""
    kept = "".join(ch for ch in text if ord(ch) < 0x2000 or ch in "–—‘’“”…")
    return " ".join(kept.split())


def wrap_overlay(text: str) -> list[str]:
    return textwrap.wrap(renderable(text), width=WRAP_CHARS)


def _draw_overlay(img: Image.Image, text: str, position: str = "bottom") -> None:
    lines = wrap_overlay(text)
    if not lines:
        return
    font = ImageFont.truetype(str(FONT_FILE), FONT_SIZE)
    draw = ImageDraw.Draw(img)
    step = FONT_SIZE * LINE_SPACING
    top = img.height * TEXT_CENTER_Y[position] - step * len(lines) / 2
    for i, line in enumerate(lines):
        draw.text(
            (img.width / 2, top + step * (i + 0.5)),
            line,
            font=font,
            fill=(255, 255, 255),
            anchor="mm",
            stroke_width=STROKE,
            stroke_fill=(0, 0, 0),
        )


def _smear(img: Image.Image, dx: int, dy: int, steps: int) -> Image.Image:
    """Average copies shifted along (dx, dy): a camera-shake streak."""
    out = img
    for k in range(1, steps):
        shifted = ImageChops.offset(img, round(dx * k / steps), round(dy * k / steps))
        out = Image.blend(out, shifted, 1 / (k + 1))
    # offset wraps around: cut the wrapped edge strip and scale back up
    w, h = img.size
    return out.crop((abs(dx), abs(dy), w, h)).resize(img.size, Image.Resampling.LANCZOS)


def _noise(img: Image.Image, amount: float) -> Image.Image:
    grain = Image.effect_noise(img.size, 40).convert("RGB")
    return Image.blend(img, grain, amount)


def roughen(img: Image.Image, capture: str) -> Image.Image:
    """Make a clean render look like an everyday phone photo: soft, shaky, grainy or washed out."""
    if capture == "soft_focus":
        return img.filter(ImageFilter.GaussianBlur(1.4))
    if capture == "motion_blur":
        return _smear(img, 18, 4, 9)
    if capture == "shaky":
        tilted = img.rotate(1.6, resample=Image.Resampling.BICUBIC)
        w, h = img.size
        tilted = ImageOps.fit(tilted.crop((w // 40, h // 40, w - w // 40, h - h // 40)), img.size)
        return _smear(tilted, 7, 9, 5)
    if capture == "grainy_low_light":
        dim = ImageEnhance.Color(ImageEnhance.Brightness(img).enhance(0.78)).enhance(0.85)
        return _noise(dim.filter(ImageFilter.GaussianBlur(0.8)), 0.14)
    if capture == "washed_out":
        flat = ImageEnhance.Contrast(img).enhance(0.75)
        flat = ImageEnhance.Brightness(flat).enhance(1.1)
        return ImageEnhance.Color(flat).enhance(0.8).filter(ImageFilter.GaussianBlur(0.9))
    return img


def to_story(
    raw: Path, out: Path, overlay_text: str | None, position: str = "bottom", capture: str = "clean"
) -> Path:
    img = roughen(_cover(raw, STORY_SIZE), capture)
    if overlay_text:  # drawn after roughen: the text stays crisp like an app overlay
        _draw_overlay(img, overlay_text, position)
    return _save_png(img, out, jpeg=True)


def to_feed(raw: Path, out: Path, capture: str = "clean") -> Path:
    return _save_png(roughen(_cover(raw, FEED_SIZE), capture), out, jpeg=True)


TEASER_CARD_W = 840
TEASER_CARD_CENTER_Y = 1045


def to_post_teaser(post: Path, out: Path, text: str) -> Path:
    """A story announcing a new post: the post photo as a rounded card over a dark blurred copy of itself."""
    bg = _cover(post, STORY_SIZE).filter(ImageFilter.GaussianBlur(40))
    bg = ImageEnhance.Brightness(bg).enhance(0.55)
    with Image.open(post) as img:
        card = img.convert("RGB")
        card = card.resize((TEASER_CARD_W, round(card.height * TEASER_CARD_W / card.width)), Image.Resampling.LANCZOS)
    mask = Image.new("L", card.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, card.width - 1, card.height - 1), radius=36, fill=255)
    x, y = (STORY_SIZE[0] - card.width) // 2, TEASER_CARD_CENTER_Y - card.height // 2
    shadow = Image.new("L", STORY_SIZE, 0)
    ImageDraw.Draw(shadow).rounded_rectangle((x, y + 12, x + card.width, y + card.height + 12), radius=36, fill=140)
    bg.paste(Image.new("RGB", STORY_SIZE, (0, 0, 0)), (0, 0), shadow.filter(ImageFilter.GaussianBlur(18)))
    bg.paste(card, (x, y), mask)
    _draw_overlay(bg, text, "top")
    return _save_png(bg, out, jpeg=True)


def mirror(path: Path) -> Path:
    with Image.open(path) as img:
        flipped = ImageOps.mirror(img.convert("RGB"))
    return _save_png(flipped, path)
