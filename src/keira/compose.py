import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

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


def to_story(raw: Path, out: Path, overlay_text: str | None, position: str = "bottom") -> Path:
    img = _cover(raw, STORY_SIZE)
    if overlay_text:
        _draw_overlay(img, overlay_text, position)
    return _save_png(img, out, jpeg=True)


def to_feed(raw: Path, out: Path) -> Path:
    return _save_png(_cover(raw, FEED_SIZE), out, jpeg=True)


def mirror(path: Path) -> Path:
    with Image.open(path) as img:
        flipped = ImageOps.mirror(img.convert("RGB"))
    return _save_png(flipped, path)
