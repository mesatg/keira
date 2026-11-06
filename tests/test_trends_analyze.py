import base64
from datetime import UTC, datetime
from pathlib import Path

import pytest

from keira.claude_gateway import ClaudeError
from keira.trends.analyze import SYSTEM, analyze_idea, persona_text
from keira.trends.models import (
    AudioNote,
    ProductionNote,
    SampleVideo,
    TrendAnalysis,
    TrendIdea,
    TrendSignal,
)
from fakes import FakeClaude


def _analysis() -> TrendAnalysis:
    return TrendAnalysis(
        summary="s",
        hook="h",
        structure="st",
        why_it_works="w",
        kei_version="k",
        audio=AudioNote(name="a", kind="music", language_bound=False),
        production=ProductionNote(difficulty="easy", technique="i2v", est_trial_usd=1.5),
        kei_fit="medium",
    )


def _idea() -> TrendIdea:
    signal = TrendSignal(
        platform="tiktok",
        country="US",
        kind="hashtag",
        key="grwm",
        title="GRWM",
        views=1_234_567,
        likes=100,
        comments=5,
        shares=2,
        posts_7d=None,
        growth_7d=0.2,
        sample_videos=[
            SampleVideo(
                url="https://x/v1",
                download_url=None,
                views=10,
                likes=1,
                comments=0,
                shares=0,
                caption="sample caption one",
            )
        ],
        seen_at=datetime(2026, 11, 1, tzinfo=UTC),
    )
    return TrendIdea(
        id="i1",
        title="GRWM",
        kind="hashtag",
        signals=[signal],
        countries=["US"],
        regions=["us"],
        platforms=["tiktok"],
        score=70.0,
        score_parts={"spread": 10.0},
        lifecycle="rising",
    )


def _frames(tmp_path: Path, n: int) -> list[Path]:
    out = []
    for i in range(n):
        p = tmp_path / f"f{i}.jpg"
        p.write_bytes(b"jpg" + bytes([i]))
        out.append(p)
    return out


def test_analyze_sends_frames_and_numbers(tmp_path):
    claude = FakeClaude([_analysis()])
    result = analyze_idea(_idea(), _frames(tmp_path, 10), ["hello transcript"], claude, "persona here")
    assert result == _analysis()
    call = claude.calls[0]
    assert call["kind"] == "trends_analysis"
    assert call["schema"] is TrendAnalysis
    assert call["effort"] == "medium"
    assert call["system"] == SYSTEM
    blocks = call["content"]
    images = [b for b in blocks if b["type"] == "image"]
    assert len(images) == 10
    assert images[0]["source"]["media_type"] == "image/jpeg"
    assert base64.standard_b64decode(images[0]["source"]["data"]) == b"jpg\x00"
    text = blocks[0]["text"]
    assert blocks[0]["type"] == "text"
    assert "US" in text
    assert "1234567" in text.replace(",", "").replace(" ", "")
    assert "sample caption one" in text
    assert "hello transcript" in text
    assert "persona here" in text


def test_analyze_caps_frames_at_15(tmp_path):
    claude = FakeClaude([_analysis()])
    analyze_idea(_idea(), _frames(tmp_path, 20), [], claude, "p")
    images = [b for b in claude.calls[0]["content"] if b["type"] == "image"]
    assert len(images) == 15
    assert base64.standard_b64decode(images[14]["source"]["data"]) == b"jpg\x0e"


def test_analyze_retries_once_then_raises(tmp_path):
    claude = FakeClaude([ClaudeError("x"), ClaudeError("y")])
    with pytest.raises(ClaudeError, match="y"):
        analyze_idea(_idea(), _frames(tmp_path, 1), [None], claude, "p")
    assert len(claude.calls) == 2


def test_analyze_retry_succeeds(tmp_path):
    claude = FakeClaude([ClaudeError("x"), _analysis()])
    assert analyze_idea(_idea(), _frames(tmp_path, 1), [None], claude, "p") == _analysis()
    assert len(claude.calls) == 2


def test_system_prompt_rules():
    for word in ("hook", "motion_transfer", "i2v", "t2v", "kei_fit", "Koreatown", "Silver Lake"):
        assert word in SYSTEM


def test_persona_text_uses_real_character():
    text = persona_text()
    assert "LA" in text or "Los Angeles" in text
    assert "Keira" in text
    assert len(text) < 1200
