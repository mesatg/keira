import base64
import re
from pathlib import Path

from keira.character import load_character
from keira.claude_gateway import ClaudeError
from keira.trends.models import TrendAnalysis, TrendIdea

MAX_FRAMES = 15

SYSTEM = """You analyse one trending short-video idea for Keira, a virtual Instagram creator, and report through the structured fields.
You receive a text block (title, countries, platforms, numbers, sample captions, transcripts, Keira's persona) followed by frames taken in order from the sample videos.

Fill the fields like this:
- summary: describe what the video does.
- hook: the first 1-2 seconds, what grabs the viewer.
- structure: duration, scene count, cut pace and the on-screen text pattern.
- audio: the sound's name, whether it is speech or music (or mixed or none), and whether it is tied to one language (language_bound).
- why_it_works: explain why this trend works.
- kei_version: one concrete scenario for Keira, a 24-year-old Korean fashion student in LA, posting in English, labelled AI. Set it in her own world: her Koreatown studio, the Silver Lake vintage shop, LA streets.
- production: choose the technique. motion_transfer for dance or choreography, i2v when a still of her can be animated, t2v otherwise. Give the difficulty and estimate the trial cost in USD (est_trial_usd).
- kei_fit: low, medium or high. This is advisory only; never refuse or skip a trend because of poor fit, always fill every field."""


def _first_sentences(text: str, n: int) -> str:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return " ".join(parts[:n])


def persona_text() -> str:
    """Short English summary of Keira for the trend analysis prompt."""
    c = load_character()
    p = c.persona
    lines = [
        f"{c.name} ({c.full_name}), {c.age}, Korean.",
        p.get("story", ""),
        f"Niche: {p['niche']}." if p.get("niche") else "",
        _first_sentences(p.get("personality", ""), 2),
        _first_sentences(p.get("style", ""), 1),
        _first_sentences(p.get("friends", ""), 1),
        p.get("transparency", ""),
    ]
    return " ".join(line for line in lines if line)


def _image_block(path: Path) -> dict:
    data = base64.standard_b64encode(path.read_bytes()).decode("ascii")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


def _num(n: int | None) -> str:
    return "n/a" if n is None else str(n)


def _text(idea: TrendIdea, transcripts: list[str | None], persona: str) -> str:
    lines = [
        f"Trend: {idea.title} ({idea.kind}), lifecycle: {idea.lifecycle}",
        f"Countries: {', '.join(idea.countries)}",
        f"Platforms: {', '.join(idea.platforms)}",
        "",
        "Keira persona:",
        persona,
        "",
        "Signals:",
    ]
    for s in idea.signals:
        growth = "n/a" if s.growth_7d is None else f"{s.growth_7d:+.0%}"
        lines.append(
            f"- {s.platform} {s.country or '-'} {s.kind} {s.key}: views {_num(s.views)}, likes {_num(s.likes)}, "
            f"comments {_num(s.comments)}, shares {_num(s.shares)}, posts 7d {_num(s.posts_7d)}, growth 7d {growth}"
        )
    lines.append("")
    lines.append("Sample videos:")
    samples = [v for s in idea.signals for v in s.sample_videos]
    for i, v in enumerate(samples):
        lines.append(f"- {v.url}: views {_num(v.views)}, likes {_num(v.likes)}, caption: {v.caption}")
        transcript = transcripts[i] if i < len(transcripts) else None
        if transcript:
            lines.append(f"  transcript: {transcript}")
    return "\n".join(lines)


def analyze_idea(
    idea: TrendIdea,
    frames: list[Path],
    transcripts: list[str | None],
    claude,
    persona: str,
) -> TrendAnalysis:
    content = [{"type": "text", "text": _text(idea, transcripts, persona)}]
    content += [_image_block(p) for p in frames[:MAX_FRAMES]]
    try:
        return claude.parse("trends_analysis", system=SYSTEM, content=content, schema=TrendAnalysis, effort="medium")
    except ClaudeError:
        return claude.parse("trends_analysis", system=SYSTEM, content=content, schema=TrendAnalysis, effort="medium")
