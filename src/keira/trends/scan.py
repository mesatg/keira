"""Weekly trend scan: collect from Apify, score, analyse the top ideas, all within the weekly budget."""
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

from keira.claude_gateway import ClaudeError
from keira.config import (
    APIFY_ACTORS,
    APIFY_LIMITS,
    APIFY_RUN_START_USD,
    APIFY_UNIT_USD,
    PRICES_USD,
    TREND_ANALYZE_TOP,
    TREND_COUNTRIES,
    TREND_IG_HASHTAGS,
    TREND_WEEKLY_LIMIT_USD,
)
from keira.schedule import LA
from keira.store import _atomic_write
from keira.trends.analyze import AnalyzedSample, analyze_idea, persona_text
from keira.trends.apify import ApifyError
from keira.trends.media import MediaError, download, extract_frames, transcript
from keira.trends.models import SampleVideo, TrendIdea, TrendReport
from keira.trends.report import load_report, new_token, save_report, trends_dir
from keira.trends.score import build_ideas
from keira.trends.sources import from_instagram, from_tiktok_samples, from_tiktok_trends

SCAN_FAILED_NOTE = "⚠️ Bu haftanın trend taraması başarısız: {reason}"
ANALYSIS_EST_USD = 0.08
TREND_KINDS = {"trends", "trends_analysis", "trends_transcribe"}
ANALYSIS_FAILED = "inceleme yapılamadı"
FRAMES_PER_SAMPLE = 5
# trend type -> APIFY_LIMITS key for its maxResults
TIKTOK_KINDS = {"hashtag": "tiktok_hashtags", "sound": "tiktok_sounds", "video": "tiktok_videos"}


def estimate_usd() -> float:
    samples = TREND_ANALYZE_TOP * APIFY_LIMITS["samples_per_idea"]
    rows = sum(APIFY_LIMITS[k] for k in TIKTOK_KINDS.values()) * len(TREND_COUNTRIES)
    runs = len(TIKTOK_KINDS) * len(TREND_COUNTRIES) + len(TREND_IG_HASHTAGS) + TREND_ANALYZE_TOP
    return (
        rows * APIFY_UNIT_USD["tiktok_trends"]
        + APIFY_LIMITS["ig_per_hashtag"] * len(TREND_IG_HASHTAGS) * APIFY_UNIT_USD["ig_hashtag"]
        + samples * APIFY_UNIT_USD["tiktok_videos"]
        + TREND_ANALYZE_TOP * ANALYSIS_EST_USD
        + samples * PRICES_USD["trends_transcribe"]
        + runs * APIFY_RUN_START_USD
    )


def _ledger_path(data_dir: Path) -> Path:
    return Path(data_dir) / "ledger.jsonl"


def trend_spend(ledger_path: Path, since: datetime) -> float:
    """Sum of the trend kinds' usd in the ledger with ts >= since."""
    if not ledger_path.exists():
        return 0.0
    total = 0.0
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("kind") not in TREND_KINDS:
                continue
            ts = datetime.fromisoformat(row["ts"])
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            if ts >= since:
                total += float(row["usd"])
        except (ValueError, TypeError, KeyError):
            continue
    return total


def _remaining(data_dir: Path, since: datetime) -> float:
    return TREND_WEEKLY_LIMIT_USD - trend_spend(_ledger_path(data_dir), since)


def _save_raw(data_dir: Path, week: str, label: str, items: list[dict]) -> None:
    # ":" is not allowed in Windows file names (and would create an NTFS stream)
    name = label.replace(":", "_") + ".json"
    _atomic_write(trends_dir(data_dir, week) / "raw" / name, json.dumps(items, ensure_ascii=False))


def _run(apify, data_dir: Path, report: TrendReport, actor_key: str, run_input: dict, label: str) -> list[dict]:
    """One Apify run capped at the remaining weekly budget; raises ApifyError when none is left."""
    max_usd = _remaining(data_dir, report.started_at)
    if max_usd <= 0:
        raise ApifyError("weekly trend budget used up")
    items = apify.run_actor(APIFY_ACTORS[actor_key], run_input, max_usd=max_usd, label=label)
    _save_raw(data_dir, report.week, label, items)
    return items


def _sample_input(idea: TrendIdea) -> dict:
    n = APIFY_LIMITS["samples_per_idea"]
    run_input: dict
    if idea.kind == "hashtag":
        run_input = {"hashtags": [idea.signals[0].key]}
    elif idea.kind == "video":
        urls = list(dict.fromkeys(v.url for s in idea.signals for v in s.sample_videos))
        run_input = {"postURLs": urls[:n]}
    else:  # sound: the sample actor has no sound input, search by its title
        run_input = {"searchQueries": [idea.title]}
    return {**run_input, "resultsPerPage": n, "shouldDownloadVideos": True}


def _downloadable(idea: TrendIdea) -> list[SampleVideo]:
    seen: set[str] = set()
    out = []
    for s in idea.signals:
        for v in s.sample_videos:
            if v.download_url and v.url not in seen:
                seen.add(v.url)
                out.append(v)
    return out[: APIFY_LIMITS["samples_per_idea"]]


def analyze_one(
    report: TrendReport,
    idea: TrendIdea,
    *,
    data_dir: Path,
    apify,
    claude,
    fal,
    persona: str | None = None,
) -> None:
    """Samples, frames, transcripts and analysis for one idea, in place.
    Any Apify, media or Claude failure leaves analysis_note = "inceleme yapılamadı"."""
    week_dir = trends_dir(data_dir, report.week)
    tmp = week_dir / "tmp" / idea.id
    frames_dir = week_dir / "frames" / idea.id
    try:
        samples = _downloadable(idea)
        if not samples:
            items = _run(apify, data_dir, report, "tiktok_videos", _sample_input(idea), f"samples:{idea.id}")
            fetched = [v for v in from_tiktok_samples(items) if v.download_url]
            samples = fetched[: APIFY_LIMITS["samples_per_idea"]]

        shutil.rmtree(frames_dir, ignore_errors=True)
        frames_dir.mkdir(parents=True, exist_ok=True)
        analysed: list[AnalyzedSample] = []
        names: list[str] = []
        for i, sample in enumerate(samples):
            video = tmp / f"video_{i}.mp4"
            try:
                download(sample.download_url, video)
                extracted = extract_frames(video, tmp / f"s{i}", FRAMES_PER_SAMPLE)
                text = transcript(sample, video, fal)
            except MediaError:
                continue  # skip this sample; the others may still work
            finally:
                video.unlink(missing_ok=True)
            final = []
            for frame in extracted:
                name = f"frame_{len(names)}.jpg"
                frame.replace(frames_dir / name)
                names.append(name)
                final.append(frames_dir / name)
            analysed.append(AnalyzedSample(sample=sample, frames=final, transcript=text))
        idea.frame_names = names
        if not analysed:
            raise MediaError("no usable sample video")
        idea.analysis = analyze_idea(idea, analysed, claude, persona if persona is not None else persona_text())
        idea.analysis_note = None
    except (ApifyError, MediaError, ClaudeError):
        idea.analysis = None
        idea.analysis_note = ANALYSIS_FAILED
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _collect(report: TrendReport, data_dir: Path, apify, now_utc: datetime) -> tuple[list, bool, bool]:
    """Returns (signals, any_tiktok_ok, ig_available); failed labels become report notes."""
    signals = []
    tiktok_ok = False
    for cc in TREND_COUNTRIES:
        failed = []
        for kind, limit_key in TIKTOK_KINDS.items():
            run_input = {"trendType": kind, "countryCode": cc, "period": 7, "maxResults": APIFY_LIMITS[limit_key]}
            try:
                items = _run(apify, data_dir, report, "tiktok_trends", run_input, f"tiktok:{cc}:{kind}")
            except ApifyError:
                failed.append(kind)
                continue
            tiktok_ok = True
            signals += from_tiktok_trends(items, cc, now_utc)
        if len(failed) == len(TIKTOK_KINDS):
            report.notes.append(f"{cc} verisi alınamadı")
        else:
            report.notes += [f"{cc} {kind} verisi alınamadı" for kind in failed]

    ig_available = False
    for tag in TREND_IG_HASHTAGS:
        run_input = {"hashtags": [tag], "resultsType": "reels", "resultsLimit": APIFY_LIMITS["ig_per_hashtag"]}
        try:
            items = _run(apify, data_dir, report, "ig_hashtag", run_input, f"ig:{tag}")
        except ApifyError:
            report.notes.append(f"Instagram #{tag} verisi alınamadı")
            continue
        ig_available = True
        signals += from_instagram(items, tag, now_utc)
    return signals, tiktok_ok, ig_available


def _finish(report: TrendReport, data_dir: Path, status: str, failure: str | None = None) -> TrendReport:
    report.status = status
    report.failure = failure
    report.spent_usd = round(trend_spend(_ledger_path(data_dir), report.started_at), 4)
    report.finished_at = datetime.now(UTC)
    save_report(data_dir, report)
    return report


def scan_week(
    week: str,
    now_utc: datetime,
    *,
    data_dir: Path,
    apify,
    claude,
    fal,
    guard,
    force: bool = False,
) -> TrendReport:
    existing = load_report(data_dir, week)
    if existing is not None and not force:
        if existing.status in ("done", "partial"):
            return existing
        if existing.status == "failed" and existing.attempts >= 2:
            return existing

    report = TrendReport(
        week=week,
        token=existing.token if existing is not None else new_token(),
        status="running",
        started_at=now_utc,
        finished_at=None,
        attempts=(existing.attempts if existing is not None else 0) + 1,
        notes=[],
        ideas=[],
        spent_usd=0.0,
    )

    estimate = estimate_usd()
    if estimate > TREND_WEEKLY_LIMIT_USD:
        return _finish(
            report, data_dir, "failed",
            f"tahmini maliyet {estimate:.2f} $ haftalık {TREND_WEEKLY_LIMIT_USD:g} $ limitini aşıyor",
        )
    if not guard.can_spend(now_utc.astimezone(LA).date(), estimate, "trends"):
        return _finish(report, data_dir, "failed", "günlük/aylık bütçe limiti")

    save_report(data_dir, report)
    try:
        signals, tiktok_ok, ig_available = _collect(report, data_dir, apify, now_utc)
        if not tiktok_ok:
            return _finish(report, data_dir, "failed", "Apify verisi alınamadı")
        report.ideas = build_ideas(signals, ig_available=ig_available)
        save_report(data_dir, report)

        persona = persona_text() if report.ideas else ""
        ledger = _ledger_path(data_dir)
        for k, idea in enumerate(report.ideas[:TREND_ANALYZE_TOP]):
            if trend_spend(ledger, report.started_at) + ANALYSIS_EST_USD > TREND_WEEKLY_LIMIT_USD:
                report.notes.append(f"bütçe limiti: {k} trend incelendi")
                break
            analyze_one(report, idea, data_dir=data_dir, apify=apify, claude=claude, fal=fal, persona=persona)
            save_report(data_dir, report)
        return _finish(report, data_dir, "partial" if report.notes else "done")
    except Exception as e:  # noqa: BLE001 - any surprise ends as a saved failed report
        return _finish(report, data_dir, "failed", type(e).__name__)
