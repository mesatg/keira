import base64
from datetime import UTC, datetime
from pathlib import Path

import pytest

from keira.claude_gateway import ClaudeError
from keira.trends.analyze import SYSTEM, AnalyzedSample, analyze_idea, persona_text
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


def _sample(url="https://x/s", views=10, caption="c", frames=(), transcript=None) -> AnalyzedSample:
    return AnalyzedSample(
        SampleVideo(url=url, download_url=None, views=views, likes=1, comments=0, shares=0, caption=caption),
        list(frames),
        transcript,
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
    result = analyze_idea(_idea(), [_sample(caption="sample caption one", frames=_frames(tmp_path, 10), transcript="hello transcript")], claude, "persona here")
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
    analyze_idea(_idea(), [_sample(frames=_frames(tmp_path, 10)), _sample(frames=_frames(tmp_path, 10))], claude, "p")
    images = [b for b in claude.calls[0]["content"] if b["type"] == "image"]
    assert len(images) == 15
    assert base64.standard_b64decode(images[14]["source"]["data"]) == b"jpg\x04"


def test_analyze_retries_once_then_raises(tmp_path):
    claude = FakeClaude([ClaudeError("x"), ClaudeError("y")])
    with pytest.raises(ClaudeError, match="y"):
        analyze_idea(_idea(), [_sample(frames=_frames(tmp_path, 1))], claude, "p")
    assert len(claude.calls) == 2


def test_analyze_retry_succeeds(tmp_path):
    claude = FakeClaude([ClaudeError("x"), _analysis()])
    assert analyze_idea(_idea(), [_sample(frames=_frames(tmp_path, 1))], claude, "p") == _analysis()
    assert len(claude.calls) == 2


def test_transcripts_pair_with_their_own_samples(tmp_path):
    idea = _idea()
    extra = idea.signals[0].model_copy(
        update={"sample_videos": [idea.signals[0].sample_videos[0].model_copy(update={"url": "https://x/first", "views": 1})]}
    )
    idea.signals.append(extra)
    claude = FakeClaude([_analysis()])
    samples = [
        _sample(url="https://x/b", views=777, caption="cap B", transcript="said B"),
        _sample(url="https://x/c", views=888, caption="cap C", transcript=None),
    ]
    analyze_idea(idea, samples, claude, "p")
    text = claude.calls[0]["content"][0]["text"]
    assert "https://x/first" not in text.split("Analysed sample videos")[1]
    b = text.index("https://x/b")
    c = text.index("https://x/c")
    block_b, block_c = text[b:c], text[c:]
    assert "views 777" in block_b and "cap B" in block_b and "said B" in block_b
    assert "views 888" in block_c and "cap C" in block_c and "no transcript" in block_c


def test_missing_frame_is_skipped(tmp_path):
    frames = _frames(tmp_path, 2) + [tmp_path / "gone.jpg"]
    claude = FakeClaude([_analysis()])
    analyze_idea(_idea(), [_sample(frames=frames)], claude, "p")
    assert len([b for b in claude.calls[0]["content"] if b["type"] == "image"]) == 2


def test_long_caption_truncated(tmp_path):
    claude = FakeClaude([_analysis()])
    analyze_idea(_idea(), [_sample(caption="x" * 1000)], claude, "p")
    text = claude.calls[0]["content"][0]["text"]
    assert "x" * 300 in text and "x" * 301 not in text


def test_system_prompt_rules():
    for word in ("hook", "motion_transfer", "i2v", "t2v", "kei_fit", "Koreatown", "Silver Lake"):
        assert word in SYSTEM


def test_persona_text_uses_real_character():
    text = persona_text()
    assert "LA" in text or "Los Angeles" in text
    assert "Keira" in text
    assert len(text) < 1200


def test_kei_version_copies_the_meme_instead_of_her_world():
    from keira.trends.analyze import SYSTEM

    assert "does the meme itself" in SYSTEM and "she plays basketball" in SYSTEM
    assert "Set it in her own world" not in SYSTEM
