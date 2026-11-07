"""Weekly trend scan: collect from Apify, score, analyse the top ideas, all within the weekly budget."""
import contextlib
import json
import shutil
from datetime import UTC, datetime, timedelta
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
NO_SAMPLES = "örnek video bulunamadı"
FRAMES_PER_SAMPLE = 5
# A "running" report older than this was left by a crashed process: it counts as a failed attempt.
# Under 3 h so the 07:00 retry always rescans after a 04:00 run that was killed.
STALE_RUNNING = timedelta(hours=2)
# trend type -> APIFY_LIMITS key for its maxResults
TIKTOK_KINDS = {"hashtag": "tiktok_hashtags", "sound": "tiktok_sounds", "video": "tiktok_videos"}


def _sample_unit_usd() -> float:
    """One sample video: its result row plus the download add-on."""
    return APIFY_UNIT_USD["tiktok_videos"] + APIFY_UNIT_USD["tiktok_video_download"]


def estimate_usd() -> float:
    samples = TREND_ANALYZE_TOP * APIFY_LIMITS["samples_per_idea"]
    rows = sum(APIFY_LIMITS[k] for k in TIKTOK_KINDS.values()) * len(TREND_COUNTRIES)
    runs = len(TIKTOK_KINDS) * len(TREND_COUNTRIES) + len(TREND_IG_HASHTAGS) + TREND_ANALYZE_TOP
    return (
        rows * APIFY_UNIT_USD["tiktok_trends"]
        + APIFY_LIMITS["ig_per_hashtag"] * len(TREND_IG_HASHTAGS) * APIFY_UNIT_USD["ig_hashtag"]
        + samples * _sample_unit_usd()
        + TREND_ANALYZE_TOP * ANALYSIS_EST_USD
        + samples * PRICES_USD["trends_transcribe"]
        + runs * APIFY_RUN_START_USD
    )


def idea_reserve_usd(idea: TrendIdea) -> float:
    """Budget kept free before analysing one idea (worst case, with a margin on Claude)."""
    n = APIFY_LIMITS["samples_per_idea"]
    fetch = 0.0 if _downloadable(idea) else APIFY_RUN_START_USD + n * _sample_unit_usd()
    return fetch + n * PRICES_USD["trends_transcribe"] + 2 * ANALYSIS_EST_USD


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


def _week_since(report: TrendReport) -> datetime:
    return report.week_started_at or report.started_at


def _week_spend(data_dir: Path, report: TrendReport) -> float:
    return trend_spend(_ledger_path(data_dir), _week_since(report))


def _save_raw(data_dir: Path, week: str, label: str, items: list[dict]) -> None:
    # ":" is not allowed in Windows file names (and would create an NTFS stream)
    name = label.replace(":", "_") + ".json"
    _atomic_write(trends_dir(data_dir, week) / "raw" / name, json.dumps(items, ensure_ascii=False))


def _run(apify, data_dir: Path, report: TrendReport, actor_key: str, run_input: dict, label: str) -> list[dict]:
    """One Apify run capped at the week's remaining budget; raises ApifyError when none is left."""
    max_usd = TREND_WEEKLY_LIMIT_USD - _week_spend(data_dir, report)
    if max_usd <= 0:
        raise ApifyError("weekly trend budget used up")
    unit = APIFY_UNIT_USD[actor_key]
    if actor_key == "tiktok_videos":
        unit += APIFY_UNIT_USD["tiktok_video_download"]
    items = apify.run_actor(APIFY_ACTORS[actor_key], run_input, max_usd=max_usd, label=label, unit_usd=unit)
    _save_raw(data_dir, report.week, label, items)
    return items


def _sample_input(idea: TrendIdea) -> dict | None:
    """clockworks input for this idea's samples, or None when there is nothing to fetch by."""
    n = APIFY_LIMITS["samples_per_idea"]
    if idea.kind == "hashtag":
        tiktok = [s for s in idea.signals if s.platform == "tiktok" and s.kind == "hashtag"]
        signal = (tiktok or idea.signals)[0]
        tag = signal.title.strip().lstrip("#").strip()  # display title keeps accents ("Été")
        if not tag:
            return None
        run_input: dict = {"hashtags": [tag]}
    else:  # sounds and videos: fetch by the TikTok video URLs the trends actor gave
        urls = list(
            dict.fromkeys(v.url for s in idea.signals if s.platform == "tiktok" for v in s.sample_videos)
        )
        if not urls:
            return None
        run_input = {"postURLs": urls[:n]}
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

    New frames are built in a temp dir and replace frames/<idea_id>/ only after the analysis
    succeeds. On any Apify, media, file or Claude failure a previous analysis (with its frames)
    is kept; with no previous analysis, analysis_note explains why there is none."""
    week_dir = trends_dir(data_dir, report.week)
    tmp = week_dir / "tmp" / idea.id
    new_frames = tmp / "frames"
    frames_dir = week_dir / "frames" / idea.id
    try:
        samples = _downloadable(idea)
        if not samples:
            run_input = _sample_input(idea)
            if run_input is None:
                _failed(idea, NO_SAMPLES)
                return
            items = _run(apify, data_dir, report, "tiktok_videos", run_input, f"samples:{idea.id}")
            fetched = [v for v in from_tiktok_samples(items) if v.download_url]
            samples = fetched[: APIFY_LIMITS["samples_per_idea"]]

        shutil.rmtree(new_frames, ignore_errors=True)
        new_frames.mkdir(parents=True, exist_ok=True)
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
                frame.replace(new_frames / name)
                names.append(name)
                final.append(new_frames / name)
            analysed.append(AnalyzedSample(sample=sample, frames=final, transcript=text))
        if not analysed:
            raise MediaError("no usable sample video")
        analysis = analyze_idea(idea, analysed, claude, persona if persona is not None else persona_text())
        shutil.rmtree(frames_dir, ignore_errors=True)
        frames_dir.parent.mkdir(parents=True, exist_ok=True)
        new_frames.replace(frames_dir)
        idea.analysis = analysis
        idea.frame_names = names
        idea.analysis_note = None
    except (ApifyError, MediaError, ClaudeError, OSError):
        _failed(idea, ANALYSIS_FAILED)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        with contextlib.suppress(OSError):
            tmp.parent.rmdir()  # only when no other idea is using it


def _failed(idea: TrendIdea, note: str) -> None:
    """A failed (re-)analysis keeps any previous analysis; only a first attempt gets the note."""
    if idea.analysis is None:
        idea.analysis_note = note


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


def _save(data_dir: Path, report: TrendReport) -> None:
    """save_report that keeps an announce_pending flag the 10:00 announcement set on disk meanwhile."""
    if not report.announce_pending:
        current = load_report(data_dir, report.week)
        report.announce_pending = current is not None and current.announce_pending
    save_report(data_dir, report)


def _finish(report: TrendReport, data_dir: Path, status: str, failure: str | None = None) -> TrendReport:
    report.status = status
    report.failure = failure
    report.spent_usd = round(trend_spend(_ledger_path(data_dir), report.started_at), 4)
    report.finished_at = datetime.now(UTC)
    _save(data_dir, report)
    return report


def _keep(good: TrendReport, data_dir: Path, note: str) -> TrendReport:
    """A forced rerun did not produce a report: keep the previous good one, with a note."""
    good.notes.append(note)
    _save(data_dir, good)
    return good


def _refusal(now_utc: datetime, guard) -> str | None:
    estimate = estimate_usd()
    if estimate > TREND_WEEKLY_LIMIT_USD:
        return f"tahmini maliyet {estimate:.2f} $ haftalık {TREND_WEEKLY_LIMIT_USD:g} $ limitini aşıyor"
    if not guard.can_spend(now_utc.astimezone(LA).date(), estimate, "trends"):
        return "aylık bütçe limiti"
    return None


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
        # attempts == 0: the announcement's placeholder, not a scan; it is scanned like a fresh week
        if existing.status == "running" and existing.attempts > 0:
            if now_utc - existing.started_at <= STALE_RUNNING:
                return existing  # another scan is in progress
            existing.status, existing.failure = "failed", "tarama yarıda kaldı"
            if existing.attempts >= 2:
                _save(data_dir, existing)
                return existing
        if existing.status in ("done", "partial"):
            return existing
        if existing.status == "failed" and existing.attempts >= 2:
            return existing
    good = existing if existing is not None and existing.status in ("done", "partial") else None

    refusal = _refusal(now_utc, guard)
    if refusal is not None and good is not None:
        return _keep(good, data_dir, f"yeniden tarama yapılmadı: {refusal}")

    report = TrendReport(
        week=week,
        token=existing.token if existing is not None else new_token(),
        status="running",
        started_at=now_utc,
        week_started_at=_week_since(existing) if existing is not None and existing.attempts > 0 else now_utc,
        finished_at=None,
        attempts=(existing.attempts if existing is not None else 0) + 1,
        notes=[],
        ideas=[],
        spent_usd=0.0,
        announced_at=good.announced_at if good is not None else None,
        announce_pending=existing.announce_pending if existing is not None else False,
    )
    if refusal is not None:
        return _finish(report, data_dir, "failed", refusal)

    _save(data_dir, report)
    try:
        persona = persona_text()  # before any paid call
        signals, tiktok_ok, ig_available = _collect(report, data_dir, apify, now_utc)
        if not tiktok_ok:
            if good is not None:
                return _keep(good, data_dir, "yeniden tarama başarısız: Apify verisi alınamadı")
            return _finish(report, data_dir, "failed", "Apify verisi alınamadı")
        report.ideas = build_ideas(signals, ig_available=ig_available)
        _save(data_dir, report)

        for k, idea in enumerate(report.ideas[:TREND_ANALYZE_TOP]):
            if _week_spend(data_dir, report) + idea_reserve_usd(idea) > TREND_WEEKLY_LIMIT_USD:
                report.notes.append(f"bütçe limiti: {k} trend incelendi")
                break
            analyze_one(report, idea, data_dir=data_dir, apify=apify, claude=claude, fal=fal, persona=persona)
            _save(data_dir, report)
        return _finish(report, data_dir, "partial" if report.notes else "done")
    except Exception as e:  # noqa: BLE001 - any surprise ends as a saved failed report
        if good is not None:
            return _keep(good, data_dir, f"yeniden tarama başarısız: {type(e).__name__}")
        return _finish(report, data_dir, "failed", type(e).__name__)
