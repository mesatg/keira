import base64
import re
from dataclasses import dataclass
from pathlib import Path

from keira.character import load_character
from keira.claude_gateway import ClaudeError
from keira.trends.models import SampleVideo, TrendAnalysis, TrendIdea

MAX_FRAMES = 15
MAX_CAPTION = 300


@dataclass(frozen=True)
class AnalyzedSample:
    sample: SampleVideo
    frames: list[Path]
    transcript: str | None

SYSTEM = """You analyse one trending short-video idea for Keira, a virtual Instagram creator, and report through the structured fields.
You receive a text block (title, countries, platforms, numbers, sample captions, transcripts, Keira's persona) followed by frames taken in order from the sample videos.

Fill the fields like this:
- summary: describe what the video does.
- hook: the first 1-2 seconds, what grabs the viewer.
- structure: duration, scene count, cut pace and the on-screen text pattern.
- audio: the sound's name, whether it is speech or music (or mixed or none), and whether it is tied to one language (language_bound).
- why_it_works: explain why this trend works.
- kei_version: one concrete scenario in which Keira, a 24-year-old Korean woman in LA posting in English (labelled AI), does the meme itself, the way the trend's own videos do it: the same action, the same kind of setting, the same joke and beats. If everyone in the trend plays basketball, she plays basketball. Do not move the meme into her fashion, studio or vintage-shop life and do not add her usual props or places (iced americano, film camera, the Silver Lake shop, Koreatown) unless the trend itself is about them. She is simply the person doing the meme.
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


def _text(idea: TrendIdea, samples: list[AnalyzedSample], persona: str) -> str:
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
    lines.append("Analysed sample videos (frames follow in this order):")
    for i, a in enumerate(samples, 1):
        v = a.sample
        lines.append(
            f"{i}. {v.url}: views {_num(v.views)}, likes {_num(v.likes)}, comments {_num(v.comments)}, "
            f"shares {_num(v.shares)}"
        )
        lines.append(f"   caption: {v.caption[:MAX_CAPTION]}")
        lines.append(f"   transcript: {a.transcript or 'no transcript'}")
    return "\n".join(lines)


def analyze_idea(
    idea: TrendIdea,
    samples: list[AnalyzedSample],
    claude,
    persona: str,
) -> TrendAnalysis:
    content = [{"type": "text", "text": _text(idea, samples, persona)}]
    frames = [f for a in samples for f in a.frames if f.exists()]
    content += [_image_block(p) for p in frames[:MAX_FRAMES]]
    for attempt in range(2):
        try:
            return claude.parse("trends_analysis", system=SYSTEM, content=content, schema=TrendAnalysis, effort="medium")
        except ClaudeError:
            if attempt == 1:
                raise
