import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fakes import FakeApify, FakeClaude, FakeGateway

from keira.budget import BudgetGuard
from keira.claude_gateway import ClaudeError
from keira.config import TREND_COUNTRIES, TREND_IG_HASHTAGS
from keira.trends import scan
from keira.trends.apify import ApifyError
from keira.trends.media import MediaError
from keira.trends.models import (
    AudioNote,
    ProductionNote,
    SampleVideo,
    TrendAnalysis,
    TrendReport,
)
from keira.trends.report import load_report, save_report, trends_dir
from keira.trends.score import _make_id

WEEK = "2026-11-08"
KINDS = ("hashtag", "sound", "video")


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


def _hashtag(tag: str, cc: str, views: int) -> dict:
    return {
        "type": "hashtag",
        "name": f"#{tag}",
        "countryCode": cc,
        "period": 7,
        "videoViews": views,
        "publishedVideoCount": 100,
        "momentumPct": 30,
    }


def _sample(n: int) -> dict:
    return {
        "webVideoUrl": f"https://www.tiktok.com/@u/video/{n}",
        "mediaUrls": [f"https://api.apify.com/v2/key-value-stores/x/records/{n}.mp4"],
        "playCount": 1000,
        "diggCount": 100,
        "commentCount": 5,
        "shareCount": 3,
        "text": "caption",
    }


def _responses(n_tags: int = 3) -> dict:
    """Every country returns the same n_tags hashtags; sounds, videos and IG are empty.
    Each hashtag idea gets three downloadable samples."""
    tags = [f"tag{i}" for i in range(n_tags)]
    responses: dict = {}
    for cc in TREND_COUNTRIES:
        responses[f"tiktok:{cc}:hashtag"] = [_hashtag(t, cc, 1000 * (n_tags - i)) for i, t in enumerate(tags)]
        responses[f"tiktok:{cc}:sound"] = []
        responses[f"tiktok:{cc}:video"] = []
    for tag in TREND_IG_HASHTAGS:
        responses[f"ig:{tag}"] = []
    for t in tags:
        responses[f"samples:hashtag-{t}"] = [_sample(k) for k in range(3)]
    return responses


@pytest.fixture(autouse=True)
def cheap_prices(monkeypatch):
    """Today's real prices put the estimate over 5 $; most tests need a scan that starts."""
    monkeypatch.setattr(scan, "APIFY_UNIT_USD", {"tiktok_trends": 0.0001, "tiktok_videos": 0.0001, "tiktok_video_download": 0.0001, "ig_hashtag": 0.0001})
    monkeypatch.setattr(scan, "APIFY_RUN_START_USD", 0.001)


@pytest.fixture(autouse=True)
def fake_media(monkeypatch):
    def download(url: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"video")
        return dest

    def extract_frames(video: Path, out_dir: Path, n: int = 5) -> list[Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for i in range(n):
            p = out_dir / f"frame_{i}.jpg"
            p.write_bytes(b"jpg")
            paths.append(p)
        return paths

    monkeypatch.setattr(scan, "download", download)
    monkeypatch.setattr(scan, "extract_frames", extract_frames)
    monkeypatch.setattr(scan, "persona_text", lambda: "Keira persona")


def _now() -> datetime:
    return datetime.now(UTC) - timedelta(seconds=1)


def _run(tmp_path, apify, *, claude=None, force=False, now=None):
    claude = claude or FakeClaude([_analysis() for _ in range(30)])
    fal = FakeGateway([{"text": "spoken words"} for _ in range(200)])
    guard = BudgetGuard(tmp_path / "ledger.jsonl")
    report = scan.scan_week(
        WEEK, now or _now(), data_dir=tmp_path, apify=apify, claude=claude, fal=fal, guard=guard, force=force
    )
    return report, claude


def _apify(tmp_path, responses=None, usd=0.01):
    return FakeApify(responses if responses is not None else _responses(), usd=usd, ledger_path=tmp_path / "ledger.jsonl")


def _ledger(tmp_path, rows):
    with (tmp_path / "ledger.jsonl").open("a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def test_full_scan_writes_done_report(tmp_path):
    apify = _apify(tmp_path, _responses(20))
    report, claude = _run(tmp_path, apify)

    assert report.status == "done", report.notes
    assert report.notes == [] and report.failure is None
    assert report.attempts == 1 and report.finished_at is not None
    assert len(report.ideas) == 20
    scores = [i.score for i in report.ideas]
    assert scores == sorted(scores, reverse=True)
    analysed = [i for i in report.ideas if i.analysis is not None]
    assert len(analysed) == 18 and report.ideas[18].analysis is None
    assert len(claude.calls) == 18
    # 39 TikTok + 10 IG + 18 sample runs at 0.01 $
    assert report.spent_usd == pytest.approx(0.67)
    assert load_report(tmp_path, WEEK) == report

    first = apify.calls[0]
    assert first["label"] == "tiktok:US:hashtag"
    assert first["actor"] == "automation-lab/tiktok-trends-scraper"
    assert first["run_input"] == {"trendType": "hashtag", "countryCode": "US", "period": 7, "maxResults": 20}
    assert first["max_usd"] == pytest.approx(5.0)
    by_label = {c["label"]: c for c in apify.calls}
    assert by_label["tiktok:JP:sound"]["run_input"]["maxResults"] == 15
    assert by_label["tiktok:JP:video"]["run_input"]["maxResults"] == 15
    assert by_label["ig:ootd"]["run_input"] == {"hashtags": ["ootd"], "resultsType": "reels", "resultsLimit": 30}
    top = report.ideas[0]
    sample_call = by_label[f"samples:{top.id}"]
    assert sample_call["actor"] == "clockworks/tiktok-scraper"
    assert sample_call["run_input"] == {"hashtags": [top.title.lstrip("#")], "resultsPerPage": 3, "shouldDownloadVideos": True}

    root = trends_dir(tmp_path, WEEK)
    assert json.loads((root / "raw" / "tiktok_US_hashtag.json").read_text(encoding="utf-8"))[0]["name"] == "#tag0"
    assert (root / "raw" / f"samples_{top.id}.json").exists()
    assert top.frame_names == [f"frame_{k}.jpg" for k in range(15)]
    assert sorted(p.name for p in (root / "frames" / top.id).iterdir()) == sorted(top.frame_names)
    assert not list(root.rglob("*.mp4"))  # videos are temporary


def test_failed_country_adds_note_and_partial(tmp_path):
    responses = _responses()
    for kind in KINDS:
        responses[f"tiktok:JP:{kind}"] = ApifyError("boom")
    responses["tiktok:KR:sound"] = ApifyError("boom")
    report, _ = _run(tmp_path, _apify(tmp_path, responses))

    assert report.status == "partial"
    assert report.notes == ["KR sound verisi alınamadı", "JP verisi alınamadı"]  # TREND_COUNTRIES order
    assert "JP" not in report.ideas[0].countries


def test_all_tiktok_failed_is_failed(tmp_path):
    responses = _responses()
    for cc in TREND_COUNTRIES:
        for kind in KINDS:
            responses[f"tiktok:{cc}:{kind}"] = ApifyError("boom")
    report, claude = _run(tmp_path, _apify(tmp_path, responses))

    assert report.status == "failed"
    assert report.failure == "Apify verisi alınamadı"
    assert claude.calls == []
    assert load_report(tmp_path, WEEK).status == "failed"


def test_ig_down_keeps_report_with_neutral_platform(tmp_path):
    responses = _responses()
    for tag in TREND_IG_HASHTAGS:
        responses[f"ig:{tag}"] = ApifyError("down")
    report, _ = _run(tmp_path, _apify(tmp_path, responses))

    assert report.status == "partial"
    assert "Instagram #grwm verisi alınamadı" in report.notes
    assert len(report.ideas) == 3
    assert all(i.score_parts["platform"] == 10.0 for i in report.ideas)  # neutral, not 0


def test_estimate_over_limit_makes_no_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(scan, "APIFY_UNIT_USD", {"tiktok_trends": 1.0, "tiktok_videos": 1.0, "tiktok_video_download": 1.0, "ig_hashtag": 1.0})
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)

    assert apify.calls == []
    assert report.status == "failed"
    assert report.failure.startswith("tahmini maliyet ") and report.failure.endswith(" $ haftalık 5 $ limitini aşıyor")
    assert load_report(tmp_path, WEEK).failure == report.failure


def test_estimate_uses_current_constants(tmp_path, monkeypatch):
    # Undo the cheap_prices fixture: today's config values give 16.13 $ (TikTok rows 9.75 + IG 0.78
    # + 54 samples x (0.003 + 0.002 download) 0.27 + Claude 1.44 + transcripts 0.54 + 67 run starts 3.35).
    from keira import config

    monkeypatch.setattr(scan, "APIFY_UNIT_USD", config.APIFY_UNIT_USD)
    monkeypatch.setattr(scan, "APIFY_RUN_START_USD", config.APIFY_RUN_START_USD)
    assert scan.estimate_usd() == pytest.approx(16.13)
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)
    assert apify.calls == []
    assert report.failure == "tahmini maliyet 16.13 $ haftalık 5 $ limitini aşıyor"


def test_cheap_estimate_lets_scan_start(tmp_path):
    assert scan.estimate_usd() < 5.0
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)
    assert apify.calls and report.status == "done"


def test_production_daily_spend_does_not_block_scan(tmp_path):
    now = _now()
    _ledger(tmp_path, [{"ts": now.isoformat(), "service": "fal", "kind": "video", "usd": 4.9}])
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify, now=now)

    assert apify.calls and report.status == "done"


def test_monthly_limit_refusal_is_failed_not_crash(tmp_path):
    now = _now()
    _ledger(tmp_path, [{"ts": now.isoformat(), "service": "fal", "kind": "video", "usd": 99.9}])
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify, now=now)

    assert apify.calls == []
    assert report.status == "failed"
    assert report.failure == "aylık bütçe limiti"


def test_done_report_is_not_rescanned(tmp_path):
    apify = _apify(tmp_path)
    first, _ = _run(tmp_path, apify)
    n = len(apify.calls)
    second, _ = _run(tmp_path, apify)

    assert len(apify.calls) == n
    assert second == first


def test_partial_report_is_not_rescanned(tmp_path):
    responses = _responses()
    responses["tiktok:JP:sound"] = ApifyError("boom")
    apify = _apify(tmp_path, responses)
    first, _ = _run(tmp_path, apify)
    n = len(apify.calls)
    _run(tmp_path, apify)
    assert first.status == "partial" and len(apify.calls) == n


def _failed_report(tmp_path, attempts: int) -> None:
    save_report(
        tmp_path,
        TrendReport(
            week=WEEK, token="tok", status="failed", started_at=_now(), finished_at=None,
            attempts=attempts, notes=[], ideas=[], spent_usd=0.0, failure="x",
        ),
    )


def test_failed_report_retries_once_then_stops(tmp_path):
    _failed_report(tmp_path, attempts=1)
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)
    assert apify.calls and report.status == "done"
    assert report.attempts == 2 and report.token == "tok"

    _failed_report(tmp_path, attempts=2)
    apify2 = _apify(tmp_path)
    report2, _ = _run(tmp_path, apify2)
    assert apify2.calls == []
    assert report2.status == "failed" and report2.attempts == 2


def test_force_rescans(tmp_path):
    apify = _apify(tmp_path)
    first, _ = _run(tmp_path, apify)
    n = len(apify.calls)
    second, _ = _run(tmp_path, apify, force=True)

    assert len(apify.calls) == 2 * n
    assert second.status == "done" and second.attempts == 2
    assert second.token == first.token


class LedgerClaude(FakeClaude):
    """Each analysis call costs usd in the ledger, like the real ClaudeGateway."""

    def __init__(self, ledger: Path, usd: float):
        super().__init__([_analysis() for _ in range(30)])
        self.ledger, self.usd = ledger, usd

    def parse(self, kind, **kwargs):
        with self.ledger.open("a", encoding="utf-8") as f:
            row = {"ts": datetime.now(UTC).isoformat(), "kind": kind, "usd": self.usd}
            f.write(json.dumps(row) + "\n")
        return super().parse(kind, **kwargs)


def test_budget_stops_analysis_midway(tmp_path):
    claude = LedgerClaude(tmp_path / "ledger.jsonl", usd=1.45)
    report, _ = _run(tmp_path, _apify(tmp_path, _responses(6)), claude=claude)

    # collection 0.49 $; each idea 1.46 $ -> 4.87 $ after 3 ideas. The per-idea reserve
    # (0.001 start + 3 x 0.0002 samples + 3 x 0.01 transcripts + 2 x 0.08 = 0.1916 $) stops the 4th;
    # reserving only ANALYSIS_EST_USD (4.87 + 0.08 = 4.95 $) would have analysed it.
    assert scan.idea_reserve_usd(report.ideas[3]) == pytest.approx(0.1916)
    assert report.status == "partial"
    assert report.notes == ["bütçe limiti: 3 trend incelendi"]
    assert len(claude.calls) == 3
    assert sum(1 for i in report.ideas if i.analysis is not None) == 3
    assert report.spent_usd == pytest.approx(0.49 + 3 * 1.46)


def test_analysis_failure_marks_idea_and_continues(tmp_path):
    claude = FakeClaude([ClaudeError("bad"), ClaudeError("bad again"), _analysis(), _analysis()])
    report, _ = _run(tmp_path, _apify(tmp_path), claude=claude)

    assert report.status == "done"  # a per-idea failure is shown on the idea, not as a report note
    first, second, third = report.ideas
    assert first.analysis is None and first.analysis_note == "inceleme yapılamadı"
    assert second.analysis is not None and third.analysis is not None


def test_media_failure_marks_idea_and_continues(tmp_path, monkeypatch):
    def broken(url: str, dest: Path) -> Path:
        raise MediaError("too large")

    monkeypatch.setattr(scan, "download", broken)
    report, claude = _run(tmp_path, _apify(tmp_path))

    assert claude.calls == []
    assert all(i.analysis_note == "inceleme yapılamadı" for i in report.ideas)
    assert not (trends_dir(tmp_path, WEEK) / "tmp").exists()


def test_samples_fetch_failure_marks_idea(tmp_path):
    responses = _responses()
    responses["samples:hashtag-tag0"] = ApifyError("boom")
    report, _ = _run(tmp_path, _apify(tmp_path, responses))
    idea = next(i for i in report.ideas if i.id == "hashtag-tag0")
    assert idea.analysis is None and idea.analysis_note == "inceleme yapılamadı"


def test_unexpected_exception_saves_failed(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise KeyError("x")

    monkeypatch.setattr(scan, "build_ideas", boom)
    report, _ = _run(tmp_path, _apify(tmp_path))
    assert report.status == "failed" and report.failure == "KeyError"
    assert load_report(tmp_path, WEEK).status == "failed"


def _with_samples(idea, n=2):
    idea.signals[0].sample_videos = [
        SampleVideo(url=f"https://v/{k}", download_url=f"https://cdn/{k}.mp4", views=1, likes=1, comments=0, shares=0)
        for k in range(n)
    ]


def test_failed_reanalysis_keeps_previous_analysis_and_frames(tmp_path):
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)
    idea = report.ideas[0]
    before = (idea.analysis, list(idea.frame_names), idea.analysis_note)
    assert before[0] is not None and before[1]
    frames = trends_dir(tmp_path, WEEK) / "frames" / idea.id
    on_disk = sorted(p.name for p in frames.iterdir())
    _with_samples(idea, n=1)  # the new attempt would make only 5 frames

    claude = FakeClaude([ClaudeError("bad"), ClaudeError("bad again")])
    scan.analyze_one(report, idea, data_dir=tmp_path, apify=apify, claude=claude, fal=FakeGateway([{"text": "t"}] * 5))

    assert (idea.analysis, idea.frame_names, idea.analysis_note) == before
    assert sorted(p.name for p in frames.iterdir()) == on_disk


def test_failed_first_analysis_sets_note(tmp_path):
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)
    idea = report.ideas[0]
    idea.analysis = None
    idea.frame_names = []
    _with_samples(idea)
    scan.analyze_one(report, idea, data_dir=tmp_path, apify=apify, claude=FakeClaude([ClaudeError("bad"), ClaudeError("bad again")]), fal=FakeGateway([{"text": "t"}] * 5))

    assert idea.analysis is None and idea.analysis_note == scan.ANALYSIS_FAILED and idea.frame_names == []


def test_analyze_one_uses_existing_download_urls(tmp_path):
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)
    idea = report.ideas[0]
    idea.signals[0].sample_videos = [
        SampleVideo(url=f"https://v/{k}", download_url=f"https://cdn/{k}.mp4", views=1, likes=1, comments=0, shares=0)
        for k in range(2)
    ]
    n = len(apify.calls)
    claude = FakeClaude([_analysis()])
    scan.analyze_one(report, idea, data_dir=tmp_path, apify=apify, claude=claude, fal=FakeGateway([{"text": "t"}] * 5))

    assert len(apify.calls) == n  # no sample fetch needed
    assert idea.analysis is not None and len(claude.calls) == 1
    assert idea.frame_names == [f"frame_{k}.jpg" for k in range(10)]
    assert sorted(p.name for p in (trends_dir(tmp_path, WEEK) / "frames" / idea.id).iterdir()) == sorted(idea.frame_names)


def _tiktok_only(items_by_cc: dict[str, dict[str, list[dict]]]) -> dict:
    """Responses with every label empty except the given per-country, per-kind items."""
    responses: dict = {}
    for cc in TREND_COUNTRIES:
        for kind in KINDS:
            responses[f"tiktok:{cc}:{kind}"] = items_by_cc.get(cc, {}).get(kind, [])
    for tag in TREND_IG_HASHTAGS:
        responses[f"ig:{tag}"] = []
    return responses


def test_accented_hashtag_samples_use_display_title(tmp_path):
    responses = _tiktok_only({"FR": {"hashtag": [_hashtag("Été", "FR", 1000)]}})
    responses["samples:hashtag-ete"] = [_sample(1)]
    apify = _apify(tmp_path, responses)
    report, _ = _run(tmp_path, apify)

    [call] = [c for c in apify.calls if c["label"] == "samples:hashtag-ete"]
    assert call["run_input"]["hashtags"] == ["Été"]
    assert report.ideas[0].analysis is not None


def _sound(cc: str, example: str | None) -> dict:
    item = {"type": "sound", "name": "Track Title", "countryCode": cc, "period": 7, "soundId": "777"}
    if example:
        item["exampleVideoUrl"] = example
    return item


def test_sound_samples_fetched_by_example_video_url(tmp_path):
    url = "https://www.tiktok.com/@u/video/42"
    responses = _tiktok_only({"US": {"sound": [_sound("US", url)]}})
    responses[f"samples:{_make_id('sound', 'sound:777')}"] = [_sample(1)]
    apify = _apify(tmp_path, responses)
    report, _ = _run(tmp_path, apify)

    [call] = [c for c in apify.calls if c["label"].startswith("samples:")]
    assert call["run_input"] == {"postURLs": [url], "resultsPerPage": 3, "shouldDownloadVideos": True}
    assert report.ideas[0].analysis is not None


def test_sound_without_video_url_is_skipped_without_paid_call(tmp_path):
    apify = _apify(tmp_path, _tiktok_only({"US": {"sound": [_sound("US", None)]}}))
    report, claude = _run(tmp_path, apify)

    assert not any(c["label"].startswith("samples:") for c in apify.calls)
    assert claude.calls == []
    [idea] = report.ideas
    assert idea.analysis is None and idea.analysis_note == "örnek video bulunamadı"


def test_retry_budget_counts_the_whole_week(tmp_path):
    # two days back: the 3 $ is on another LA day, so only the weekly limit binds
    first_start = _now() - timedelta(days=2)
    save_report(
        tmp_path,
        TrendReport(
            week=WEEK, token="tok", status="failed", started_at=first_start, finished_at=None,
            attempts=1, notes=[], ideas=[], spent_usd=3.0, failure="x",
        ),
    )
    _ledger(tmp_path, [{"ts": (first_start + timedelta(minutes=5)).isoformat(), "kind": "trends", "usd": 3.0}])
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)

    assert apify.calls[0]["max_usd"] == pytest.approx(2.0)
    assert report.week_started_at == first_start
    assert report.started_at > first_start


def test_week_started_at_set_on_first_attempt_and_kept_on_force(tmp_path):
    now = _now()
    first, _ = _run(tmp_path, _apify(tmp_path), now=now)
    assert first.week_started_at == now
    second, _ = _run(tmp_path, _apify(tmp_path), force=True, now=now + timedelta(seconds=1))
    assert second.week_started_at == now


def test_forced_rerun_refused_keeps_good_report(tmp_path, monkeypatch):
    apify = _apify(tmp_path)
    first, _ = _run(tmp_path, apify)
    n = len(apify.calls)
    expensive = {"tiktok_trends": 1.0, "tiktok_videos": 1.0, "tiktok_video_download": 1.0, "ig_hashtag": 1.0}
    monkeypatch.setattr(scan, "APIFY_UNIT_USD", expensive)
    second, _ = _run(tmp_path, apify, force=True)

    assert len(apify.calls) == n
    assert second.status == "done" and second.ideas == first.ideas and second.attempts == first.attempts
    assert second.notes[-1].startswith("yeniden tarama yapılmadı: tahmini maliyet ")
    assert load_report(tmp_path, WEEK) == second


def test_forced_rerun_monthly_limit_keeps_good_report(tmp_path):
    first, _ = _run(tmp_path, _apify(tmp_path))
    _ledger(tmp_path, [{"ts": _now().isoformat(), "service": "fal", "kind": "video", "usd": 99.9}])
    apify = _apify(tmp_path)
    second, _ = _run(tmp_path, apify, force=True)

    assert apify.calls == []
    assert second.ideas == first.ideas
    assert second.notes == ["yeniden tarama yapılmadı: aylık bütçe limiti"]


def test_forced_rerun_crash_restores_good_report(tmp_path, monkeypatch):
    first, _ = _run(tmp_path, _apify(tmp_path))

    def boom(*a, **k):
        raise KeyError("x")

    monkeypatch.setattr(scan, "build_ideas", boom)
    second, _ = _run(tmp_path, _apify(tmp_path), force=True)

    assert second.status == "done" and second.ideas == first.ideas
    assert second.notes == ["yeniden tarama başarısız: KeyError"]
    assert load_report(tmp_path, WEEK) == second


def test_forced_rerun_without_tiktok_restores_good_report(tmp_path):
    first, _ = _run(tmp_path, _apify(tmp_path))
    responses = _responses()
    for cc in TREND_COUNTRIES:
        for kind in KINDS:
            responses[f"tiktok:{cc}:{kind}"] = ApifyError("boom")
    second, _ = _run(tmp_path, _apify(tmp_path, responses), force=True)

    assert second.ideas == first.ideas
    assert second.notes == ["yeniden tarama başarısız: Apify verisi alınamadı"]


def test_file_error_marks_idea_and_continues(tmp_path, monkeypatch):
    def missing_frames(video: Path, out_dir: Path, n: int = 5) -> list[Path]:
        return [out_dir / "frame_0.jpg"]  # never written: moving it raises FileNotFoundError

    monkeypatch.setattr(scan, "extract_frames", missing_frames)
    report, claude = _run(tmp_path, _apify(tmp_path))

    assert report.status == "done"
    assert claude.calls == []
    assert all(i.analysis_note == "inceleme yapılamadı" for i in report.ideas)


def test_persona_failure_fails_before_paid_calls(tmp_path, monkeypatch):
    def broken() -> str:
        raise FileNotFoundError("character/keira.yaml")

    monkeypatch.setattr(scan, "persona_text", broken)
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)

    assert apify.calls == []
    assert report.status == "failed" and report.failure == "FileNotFoundError"


def _running_report(tmp_path, *, age: timedelta, attempts: int) -> None:
    save_report(
        tmp_path,
        TrendReport(
            week=WEEK, token="tok", status="running", started_at=_now() - age, finished_at=None,
            attempts=attempts, notes=[], ideas=[], spent_usd=0.0,
        ),
    )


def test_fresh_running_report_is_left_alone(tmp_path):
    _running_report(tmp_path, age=timedelta(minutes=30), attempts=1)
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)
    assert apify.calls == [] and report.status == "running"


def test_stale_running_report_counts_as_failed_attempt(tmp_path):
    _running_report(tmp_path, age=timedelta(hours=4), attempts=1)
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)
    assert apify.calls and report.status == "done" and report.attempts == 2


def test_killed_04_run_is_rescanned_by_07_retry(tmp_path):
    _running_report(tmp_path, age=timedelta(hours=3), attempts=1)
    started = load_report(tmp_path, WEEK).started_at
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify, now=started + timedelta(hours=3))  # exactly 04:00 -> 07:00
    assert apify.calls and report.status == "done" and report.attempts == 2


def test_stale_running_report_after_two_attempts_stops(tmp_path):
    _running_report(tmp_path, age=timedelta(hours=4), attempts=2)
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)
    assert apify.calls == []
    assert report.status == "failed" and report.attempts == 2
    assert load_report(tmp_path, WEEK).status == "failed"


def test_trend_weekly_limit_value():
    # The user allows a full scan at today's prices (about 16 $) as long as the 100 $ monthly limit holds.
    # conftest pins the limit to 5 $ for the rule tests, so read the real value from the source.
    import re

    from keira.config import ROOT

    text = (ROOT / "src" / "keira" / "config.py").read_text(encoding="utf-8")
    assert re.search(r"^TREND_WEEKLY_LIMIT_USD = 20\.0$", text, re.M)


class _GatewayAdapter:
    """Real ApifyGateway over MockTransport; the dataset of each run comes from `responses[label]`."""

    def __init__(self, gateway, responses):
        self.gateway, self.responses, self.calls, self.items = gateway, responses, [], []

    def run_actor(self, actor, run_input, *, max_usd, label, unit_usd=0.0):
        self.calls.append(label)
        self.items = self.responses[label]
        return self.gateway.run_actor(actor, run_input, max_usd=max_usd, label=label, unit_usd=unit_usd)


def test_run_without_reported_usage_does_not_starve_later_runs(tmp_path):
    import httpx

    from keira.config import Settings
    from keira.trends.apify import ApifyGateway

    posts = []
    adapter = None

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posts.append(request)
            data = {"id": f"r{len(posts)}", "status": "SUCCEEDED", "defaultDatasetId": "ds"}
            if len(posts) > 1:
                data["usageTotalUsd"] = 0.01  # only the first run reports no usage
            return httpx.Response(201, json={"data": data})
        return httpx.Response(200, json=adapter.items)

    settings = Settings(data_dir=tmp_path, apify_token="TOKEN", _env_file=None)
    gateway = ApifyGateway(settings, client=httpx.Client(transport=httpx.MockTransport(handler)))
    adapter = _GatewayAdapter(gateway, _responses())
    report, _ = _run(tmp_path, adapter)

    assert len(adapter.calls) > 10  # later runs were not refused for lack of budget
    assert report.status == "done", report.notes
    first = json.loads((tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert first["usd"] < 1.0  # the start fee plus per-result estimate, not the whole 5 $ remainder


def test_apify_storage_samples_download_with_the_apify_token(tmp_path, monkeypatch):
    """Apify key-value store records answer 403 without the token on restricted-access accounts."""
    apify = _apify(tmp_path)
    report, _ = _run(tmp_path, apify)
    idea = report.ideas[0]
    _with_samples(idea, n=2)
    for s in idea.signals:
        for k, v in enumerate(s.sample_videos):
            v.download_url = f"https://api.apify.com/v2/key-value-stores/s/records/v{k}.mp4" if k == 0 else "https://cdn.example/v.mp4"
    calls = []

    def download(url: str, dest: Path, headers=None) -> Path:
        calls.append((url, headers))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"video")
        return dest

    monkeypatch.setattr(scan, "download", download)
    apify.storage_headers = lambda url: {"Authorization": "Bearer t"} if url.startswith("https://api.apify.com/") else None
    scan.analyze_one(report, idea, data_dir=tmp_path, apify=apify, claude=FakeClaude([_analysis()]), fal=FakeGateway([{"text": "t"}] * 5))

    assert ("https://api.apify.com/v2/key-value-stores/s/records/v0.mp4", {"Authorization": "Bearer t"}) in calls
    assert all(h is None for u, h in calls if not u.startswith("https://api.apify.com/"))
