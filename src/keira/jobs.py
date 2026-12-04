import json
import logging
import os
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from apscheduler.schedulers.base import BaseScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from keira import approval, store
from keira import notify
from keira.config import TR_MORNING, TR_PRODUCE, TR_REMINDER, Settings
from keira.publisher import ensure_media_tokens, publish_due
from keira.schedule import LA, TR
from keira.trends.models import TrendIdea, TrendReport
from keira.trends.report import trend_week

log = logging.getLogger(__name__)

TOKEN_ALERT_WINDOW = timedelta(days=7)
MISFIRE_GRACE_S = 3600
JOB_NAMES = ("produce", "morning", "reminder", "publish", "refresh_ig_token", "story_insights", "trend_scan")
# Story insights vanish when the story expires (24h), so they are saved hourly while it is live.
STORY_METRICS = ("reach", "views", "replies", "shares", "total_interactions", "follows", "profile_visits", "navigation")


@dataclass
class Deps:
    """What the jobs need from the outside; the app builds real ones, tests pass fakes."""

    wa: object
    ig: object
    run_day: Callable[[date], object]
    run_regen: Callable[[date], object]
    scan: Callable[[str, datetime, bool], TrendReport] | None = None  # (week, now_utc, force)


# --- helpers --------------------------------------------------------------------------------


def _safe(label: str, action: Callable[[], object]) -> bool:
    try:
        action()
        return True
    except Exception:  # noqa: BLE001 - one failed message must not stop the others
        log.exception("%s failed", label)
        return False


# Utility template, body: "⚠️ Keira hesabındaki {{1}} işlemi tamamlanamadı. Sebep: {{2}}"
# (the "— Şükrü" signature line was removed from all three templates on 2026-12-05 at the user's request)
ALERT_TEMPLATE = "keira_alert"
_TEMPLATE_PARAM_MAX = 400


def _template_param(text: str) -> str:
    """Meta rejects template parameters with newlines, tabs or 4+ spaces in a row; keep it one bounded line."""
    flat = " ".join(text.split())
    return flat if len(flat) <= _TEMPLATE_PARAM_MAX else flat[: _TEMPLATE_PARAM_MAX - 1] + "…"


def _alert(wa, what: str, why: str) -> None:
    """Tell the user that `what` did not complete because of `why`, also outside WhatsApp's 24h window.

    Free-form text is only delivered within 24h of the user's last message, and Meta still accepts it
    outside that window, so a text-only alert can vanish without an error. The approved template goes
    first; plain text is the fallback when the template call itself fails.
    """
    if "efendim" not in why.lower():
        why = f"{why} efendim"  # Şükrü always addresses the user as efendim
    params = [_template_param(what), _template_param(why)]
    if not _safe("alert template", lambda: wa.send_template(ALERT_TEMPLATE, "tr", params)):
        _safe("alert", lambda: wa.send_text(f"⚠️ {what} tamamlanamadı: {why}"))


def describe_failure(e: Exception) -> str:
    """A short Turkish reason for an alert; names the causes the user can fix themselves."""
    detail = str(e).lower()
    if "credit balance is too low" in detail:
        return "Anthropic API kredisi bitti, console.anthropic.com'dan kredi yüklemeniz gerekiyor efendim"
    return type(e).__name__


def produce_target(now_utc: datetime) -> date:
    """The LA day being produced at TR 07:00: tomorrow in Los Angeles."""
    return now_utc.astimezone(LA).date() + timedelta(days=1)


def user_day(now_utc: datetime) -> date:
    """The day the user-facing messages (TR 10:00, 16:00) are about: today's date in Istanbul (see approval.user_day).

    That is the LA day that starts at midnight LA time just after (PDT) or before (PST) the
    message, so it stays correct across both LA DST regimes.
    """
    return approval.user_day(now_utc)


_ready_items = approval.ready_stories  # WhatsApp covers stories only: posts are handled in the Claude Code chat


def _count_line(data_dir: Path, d: date) -> str:
    plan = store.load_plan(data_dir, d)
    ready = _ready_items(data_dir, d)
    stories = sum(1 for i in plan.items if i.id in ready) if plan else 0
    return f"{stories} story"


_approval_buttons = approval.approval_buttons
_summary = approval.summary_text


# --- jobs -----------------------------------------------------------------------------------


def produce(settings: Settings, now_utc: datetime, *, run_day: Callable[[date], object], wa) -> None:
    d = produce_target(now_utc)
    try:
        run_day(d)
        ensure_media_tokens(settings.data_dir, d)
    except Exception as e:  # noqa: BLE001 - never crash the scheduler
        log.exception("produce failed for %s", d)
        _alert(wa, f"{d.isoformat()} story üretimi", describe_failure(e))


def morning(settings: Settings, wa, now_utc: datetime) -> None:
    d = user_day(now_utc)
    data_dir = settings.data_dir
    if approval.summary_seen(data_dir, d):
        return  # the user woke up early and already has the day: no second "good morning"
    summary = _summary(data_dir, d)
    if not _ready_items(data_dir, d):
        _alert(wa, f"{d.isoformat()} story hazırlığı", "onaya hazır story yok, ayrıntıları hemen ardından gönderiyorum efendim")
        _safe("failure summary", lambda: wa.send_text(summary))
        return
    line = _count_line(data_dir, d)
    if not _safe("morning template", lambda: wa.send_template("keira_morning", "tr", [line])):
        _safe("template fallback", lambda: wa.send_text(line))
    _safe("summary", lambda: wa.send_text(summary))
    _safe("approval buttons", lambda: wa.send_buttons("Onay", _approval_buttons(d)))


def reminder(settings: Settings, wa, now_utc: datetime) -> None:
    d = user_day(now_utc)
    ready = _ready_items(settings.data_dir, d)
    if not ready or any(e.get("decision") for e in ready.values()):
        return
    _safe("reminder text", lambda: wa.send_text("⏰ Efendim, bugünün içeriği hâlâ onay bekliyor."))
    _safe("reminder buttons", lambda: wa.send_buttons("Onay", _approval_buttons(d)))


def publish_tick(
    settings: Settings, ig, wa, now_utc: datetime, *, run_regen: Callable[[date], object] | None = None
) -> None:
    try:
        publish_due(
            now_utc,
            data_dir=settings.data_dir,
            ig=ig,
            wa=wa,
            base_url=settings.public_base_url,
            publish_posts=settings.publish_posts,
            run_regen=run_regen,
        )
    except Exception:  # noqa: BLE001
        log.exception("publish tick failed")


def _token_file(settings: Settings) -> Path:
    return Path(settings.data_dir) / "secrets" / "ig_token.json"


def _stored_expiry(settings: Settings) -> datetime | None:
    try:
        body = json.loads(_token_file(settings).read_text(encoding="utf-8"))
        return datetime.fromisoformat(body["expires_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def refresh_ig_token(settings: Settings, ig, wa, now_utc: datetime) -> None:
    try:
        token, expires_in = ig.refresh_token()
        path = _token_file(settings)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {"access_token": token, "expires_at": (now_utc + timedelta(seconds=expires_in)).isoformat()}
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(body, f)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass  # not supported on every filesystem
    except Exception as e:  # noqa: BLE001
        log.exception("instagram token refresh failed")
        expiry = _stored_expiry(settings)
        if expiry is None or expiry - now_utc <= TOKEN_ALERT_WINDOW:
            _alert(wa, "Instagram token yenileme", f"{type(e).__name__}, token'ın süresi dolmak üzere olabilir efendim")


def collect_story_insights(settings: Settings, ig, now_utc: datetime) -> None:
    """Save the latest insights of every live story; an expired story keeps its last saved values."""
    today = now_utc.astimezone(LA).date()
    for d in (today - timedelta(days=1), today):
        for item_id, entry in store.item_status(settings.data_dir, d).items():
            media_id = entry.get("published_id")
            if not media_id or not item_id.startswith("story_"):
                continue
            try:
                values = ig.media_insights(media_id, STORY_METRICS)
            except Exception as e:  # noqa: BLE001
                log.info("insights for %s %s unavailable: %s", d, item_id, type(e).__name__)
                continue
            store.update_item(settings.data_dir, d, item_id, insights=values, insights_at=now_utc.isoformat())


def trend_scan(scan: Callable[[str, datetime, bool], TrendReport] | None, now_utc: datetime, *,
               force: bool = False) -> None:
    """Scan this week's trends (idempotent: a no-op after a good scan unless forced).

    Silent on WhatsApp: Claude reads the report through the admin/report endpoints and tells the user in chat.
    """
    week = trend_week(now_utc)
    if scan is None:
        log.warning("trend scan for %s skipped: APIFY_TOKEN is not set", week)
        return
    try:
        scan(week, now_utc, force)
    except Exception:  # noqa: BLE001 - never crash the scheduler
        log.exception("trend scan failed for %s", week)


_DAY_LOCKS: dict[date, threading.Lock] = {}
_DAY_LOCKS_GUARD = threading.Lock()


def serialize_days(run_day: Callable[[date], object]) -> Callable[[date], object]:
    """Wrap a day runner so production and regeneration of the same day never run at the same time."""

    def run(d: date):
        with _DAY_LOCKS_GUARD:
            lock = _DAY_LOCKS.setdefault(d, threading.Lock())
        with lock:
            return run_day(d)

    return run


def _after_regen(settings: Settings, wa, d: date) -> None:
    """Send what the regeneration produced for review; alert about items that ended failed or skipped."""
    data_dir = settings.data_dir
    _safe("regen review", lambda: approval.review(data_dir, d, wa, settings.public_base_url, undecided_only=True))
    plan = store.load_plan(data_dir, d)
    statuses = store.item_status(data_dir, d)
    missing = [
        i.id for i in plan.items if approval.is_story(i.id) and statuses.get(i.id, {}).get("status") != "ready"
    ] if plan else []
    if missing:
        _alert(wa, f"{d.isoformat()} yeniden üretimi", f"hazır olmayan öğeler var: {', '.join(missing)}")


def regen_in_thread(settings: Settings, run_day: Callable[[date], object], wa) -> Callable[[date], threading.Thread]:
    """A run_regen that re-runs one day in a background thread (so the caller never blocks).

    One worker per day: a request that arrives while that day runs is coalesced into a single extra run.
    """
    state_lock = threading.Lock()
    workers: dict[date, tuple[threading.Thread, list[bool]]] = {}

    def run(d: date) -> threading.Thread:
        def work(again: list[bool]) -> None:
            while True:
                try:
                    run_day(d)
                    ensure_media_tokens(settings.data_dir, d)
                    _after_regen(settings, wa, d)
                except Exception as e:  # noqa: BLE001
                    log.exception("regeneration failed for %s", d)
                    _alert(wa, f"{d.isoformat()} yeniden üretimi", describe_failure(e))
                with state_lock:
                    if not again[0]:
                        del workers[d]
                        return
                    again[0] = False

        with state_lock:
            if d in workers:
                workers[d][1][0] = True
                return workers[d][0]
            again = [False]
            thread = threading.Thread(target=work, args=(again,), name=f"regen-{d.isoformat()}", daemon=True)
            workers[d] = (thread, again)
        thread.start()
        return thread

    return run


def make_run_day(settings: Settings) -> Callable[[date], object]:
    """The real (paid) day runner; gateways are built per call so startup needs no fal/Anthropic keys."""

    def run(d: date):
        from keira.budget import BudgetGuard
        from keira.character import load_character
        from keira.claude_gateway import ClaudeGateway
        from keira.config import LORA_FILE
        from keira.daily import run_day
        from keira.fal_gateway import FalGateway
        from keira.lora import load_lora

        return run_day(
            d,
            fal=FalGateway(settings),
            claude=ClaudeGateway(settings),
            settings=settings,
            character=load_character(),
            lora=load_lora(LORA_FILE),
            guard=BudgetGuard(Path(settings.data_dir) / "ledger.jsonl"),
        )

    return run


def make_scan(settings: Settings) -> Callable[[str, datetime, bool], TrendReport]:
    """The real (paid) weekly trend scan; gateways are built per call like make_run_day."""

    def run(week: str, now_utc: datetime, force: bool) -> TrendReport:
        from keira.budget import BudgetGuard
        from keira.claude_gateway import ClaudeGateway
        from keira.fal_gateway import FalGateway
        from keira.trends.apify import ApifyGateway
        from keira.trends.scan import scan_week

        return scan_week(
            week,
            now_utc,
            data_dir=Path(settings.data_dir),
            apify=ApifyGateway(settings),
            claude=ClaudeGateway(settings),
            fal=FalGateway(settings),
            guard=BudgetGuard(Path(settings.data_dir) / "ledger.jsonl"),
            force=force,
        )

    return run


def trend_analysis_allowed(settings: Settings, report: TrendReport, idea: TrendIdea, now_utc: datetime, guard) -> bool:
    """Whether re-analysing one idea fits the weekly trend limit and the daily/monthly budget (no paid call)."""
    from keira.config import TREND_WEEKLY_LIMIT_USD
    from keira.trends.scan import _week_spend, idea_reserve_usd

    reserve = idea_reserve_usd(idea)
    return _week_spend(Path(settings.data_dir), report) + reserve <= TREND_WEEKLY_LIMIT_USD and guard.can_spend(
        now_utc.astimezone(LA).date(), reserve, "trends"
    )


def analyze_trend_idea(
    settings: Settings, report: TrendReport, idea: TrendIdea, now_utc: datetime, *, apify, claude, fal, guard
) -> bool:
    """Re-analyse one idea in place within the weekly trend limit and the daily/monthly budget.

    On refusal nothing is paid for and False is returned (the caller saves nothing).
    """
    from keira.trends.scan import analyze_one

    if not trend_analysis_allowed(settings, report, idea, now_utc, guard):
        log.warning("trend analysis of %s/%s refused: budget limit", report.week, idea.id)
        return False
    analyze_one(report, idea, data_dir=Path(settings.data_dir), apify=apify, claude=claude, fal=fal)
    return True


def make_analyze(settings: Settings) -> Callable[[TrendReport, TrendIdea], bool]:
    """Re-analyse one idea of a report in place with the real (paid) gateways; False when refused."""

    def run(report: TrendReport, idea: TrendIdea) -> bool:
        from keira.budget import BudgetGuard
        from keira.claude_gateway import ClaudeGateway
        from keira.fal_gateway import FalGateway
        from keira.trends.apify import ApifyGateway

        return analyze_trend_idea(
            settings,
            report,
            idea,
            datetime.now(timezone.utc),
            apify=ApifyGateway(settings),
            claude=ClaudeGateway(settings),
            fal=FalGateway(settings),
            guard=BudgetGuard(Path(settings.data_dir) / "ledger.jsonl"),
        )

    return run


def make_reel_runner(settings: Settings):
    """The real (paid) reel runner. ElevenLabs stays optional: without its key and voice id, plans cannot have lines."""
    from keira.budget import BudgetGuard
    from keira.character import load_character
    from keira.claude_gateway import ClaudeGateway
    from keira.config import LORA_FILE, REFERENCE_IMAGE
    from keira.fal_gateway import FalGateway
    from keira.lora import load_lora
    from keira.reels.produce import ReelRunner
    from keira.reels.voice import VoiceGateway
    from keira.trends.report import frame_path, load_report

    data_dir = Path(settings.data_dir)

    def load_idea(week: str, idea_id: str) -> tuple[TrendIdea | None, list[Path]]:
        report = load_report(data_dir, week)
        idea = next((i for i in report.ideas if i.id == idea_id), None) if report is not None else None
        if idea is None:
            return None, []
        paths = (frame_path(data_dir, week, idea_id, name) for name in idea.frame_names)
        return idea, [path for path in paths if path is not None]

    return ReelRunner(
        data_dir,
        FalGateway(settings),
        ClaudeGateway(settings),
        VoiceGateway(settings),
        BudgetGuard(data_dir / "ledger.jsonl"),
        load_lora(LORA_FILE),
        load_character(),
        REFERENCE_IMAGE,
        load_idea,
        voice_ready=bool(settings.elevenlabs_api_key and settings.kei_voice_id),
    )


# --- wiring ---------------------------------------------------------------------------------


_LOCKS = {name: threading.Lock() for name in (*JOB_NAMES, "reels")}  # reels start from their own admin routes


def is_running(name: str) -> bool:
    return _LOCKS[name].locked()


def with_lock(name: str, action: Callable[[], object]) -> bool:
    """Run action under the job's lock unless that job is already running (admin and scheduler share it)."""
    lock = _LOCKS[name]
    if not lock.acquire(blocking=False):
        log.warning("job %s skipped: already running", name)
        return False
    try:
        action()
    finally:
        lock.release()
    return True


def run_job(name: str, settings: Settings, deps: Deps, now_utc: datetime) -> bool:
    """Run one job unless the same job is already running."""
    return with_lock(name, lambda: _run_job(name, settings, deps, now_utc))


MEDIA_METRICS = ("views", "reach", "likes", "comments", "saved", "shares")
MONTHS_TR_SHORT = ("Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara")


def _num(n: int) -> str:
    """Turkish short counts: 840, 10,3B (bin), 1,2Mn."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}Mn".replace(".", ",")
    if n >= 1_000:
        return f"{n / 1_000:.1f}B".replace(".", ",")
    return str(n)


def _day_tr(d: date) -> str:
    return f"{d.day} {MONTHS_TR_SHORT[d.month - 1]}"


def _stats(ig, m: dict) -> dict[str, int]:
    try:
        return ig.media_insights(m["id"], MEDIA_METRICS)
    except Exception:  # noqa: BLE001 - insights can lag or be missing: fall back to the counts on the media
        return {"likes": int(m.get("like_count") or 0), "comments": int(m.get("comments_count") or 0)}


def weekly_report(settings: Settings, ig, wa, now_utc: datetime) -> None:
    """Monday report: the last 7 days of feed posts and reels with their views, likes, saves and shares."""
    end = now_utc.astimezone(TR).date() - timedelta(days=1)
    start = end - timedelta(days=6)
    period = f"{_day_tr(start)} – {_day_tr(end)}"
    try:
        items = ig.recent_media(now_utc - timedelta(days=7))
    except Exception as e:  # noqa: BLE001
        log.exception("weekly report: media list failed")
        notify.send(wa, notify.WEEKLY_TEMPLATE, [period, f"istatistikler alınamadı ({type(e).__name__}) efendim"],
                    f"📊 Haftalık özet ({period}): istatistikler alınamadı efendim.")
        return
    if not items:
        summary = "bu hafta paylaşım yok efendim"
    else:
        stats = [(m, _stats(ig, m)) for m in items]
        reels = sum(1 for m, _ in stats if m.get("media_product_type") == "REELS")
        total = {k: sum(v.get(k, 0) for _, v in stats) for k in ("views", "likes", "comments", "saved", "shares")}
        best, best_stats = max(stats, key=lambda x: (x[1].get("views", 0), x[1].get("likes", 0)))
        kind = "reels" if best.get("media_product_type") == "REELS" else "post"
        parts = [f"{len(items) - reels} post, {reels} reels"]
        if total["views"]:
            parts.append(f"toplam {_num(total['views'])} görüntülenme")
        parts.append(f"{_num(total['likes'])} beğeni, {_num(total['comments'])} yorum, "
                     f"{_num(total['saved'])} kaydetme, {_num(total['shares'])} paylaşım")
        top = f"en iyisi: {kind}"
        if best_stats.get("views"):
            top += f" {_num(best_stats['views'])} görüntülenme"
        parts.append(f"{top} {best.get('permalink', '')}".strip())
        summary = " · ".join(parts) + ", efendim"
    notify.send(wa, notify.WEEKLY_TEMPLATE, [period, summary], f"📊 Haftalık özet ({period}): {summary}")  # summary ends with "efendim"


def media_watch(settings: Settings, ig, wa, now_utc: datetime) -> None:
    """Tell the user when a new reel shows up on the account (videos are posted by hand); posts are announced by
    the publisher. The first run only remembers what is already there."""
    path = Path(settings.data_dir) / "media_seen.json"
    first = not path.exists()
    seen: set[str] = set() if first else set(json.loads(path.read_text(encoding="utf-8")))
    try:
        items = ig.recent_media(now_utc - timedelta(days=7))
    except Exception:  # noqa: BLE001
        log.exception("media watch: media list failed")
        return
    for m in items:
        if m["id"] in seen:
            continue
        seen.add(m["id"])
        if not first and m.get("media_product_type") == "REELS":
            link = m.get("permalink", "")
            notify.send(wa, notify.UPDATE_TEMPLATE,
                        ["yeni bir video (reels)", f"İlk istatistikler pazartesi raporunda olacak efendim. {link}"],
                        f"📢 Yeni video paylaşıldı efendim: {link}")
    store._atomic_write(path, json.dumps(sorted(seen)))


SCHEDULED_EXTRA = ("weekly_report", "media_watch")
_LOCKS.update({name: threading.Lock() for name in SCHEDULED_EXTRA})  # run_job locks every scheduled job
STORY_JOBS = ("morning", "reminder", "story_insights")


def stories_paused(settings: Settings, now_utc: datetime) -> bool:
    until = settings.stories_paused_until
    return until is not None and now_utc.astimezone(TR).date() < until


def _run_job(name: str, settings: Settings, deps: Deps, now_utc: datetime) -> None:
    if name in STORY_JOBS and stories_paused(settings, now_utc):
        log.info("%s skipped: stories are paused until %s", name, settings.stories_paused_until)
        return
    if name == "produce":
        produce(settings, now_utc, run_day=deps.run_day, wa=deps.wa)
    elif name == "morning":
        morning(settings, deps.wa, now_utc)
    elif name == "reminder":
        reminder(settings, deps.wa, now_utc)
    elif name == "publish":
        publish_tick(settings, deps.ig, deps.wa, now_utc, run_regen=deps.run_regen)
    elif name == "refresh_ig_token":
        refresh_ig_token(settings, deps.ig, deps.wa, now_utc)
    elif name == "story_insights":
        collect_story_insights(settings, deps.ig, now_utc)
    elif name == "trend_scan":
        trend_scan(deps.scan, now_utc)
    elif name == "weekly_report":
        weekly_report(settings, deps.ig, deps.wa, now_utc)
    elif name == "media_watch":
        media_watch(settings, deps.ig, deps.wa, now_utc)
    else:
        raise KeyError(name)


def schedule_all(scheduler: BaseScheduler, settings: Settings, deps: Deps) -> None:
    def job(name: str) -> Callable[[], None]:
        def run() -> None:
            run_job(name, settings, deps, datetime.now(timezone.utc))

        return run

    def cron(t) -> CronTrigger:
        return CronTrigger(hour=t.hour, minute=t.minute, timezone=TR)

    triggers = {
        "produce": cron(TR_PRODUCE),
        "morning": cron(TR_MORNING),
        "reminder": cron(TR_REMINDER),
        "publish": IntervalTrigger(seconds=60),
        "refresh_ig_token": CronTrigger(day_of_week="mon", hour=3, minute=0, timezone=TR),
        "story_insights": CronTrigger(minute=30, timezone=TR),
        "trend_scan": CronTrigger(day_of_week="sun", hour=4, minute=0, timezone=TR),
        "weekly_report": CronTrigger(day_of_week="mon", hour=10, minute=0, timezone=TR),
        "media_watch": CronTrigger(minute="*/30", timezone=TR),
        # the same job again: scan_week is idempotent, so this is a no-op after a good 04:00 scan
        "trend_scan_retry": CronTrigger(day_of_week="sun", hour=7, minute=0, timezone=TR),
    }
    job_of = {"trend_scan_retry": "trend_scan"}
    for name, trigger in triggers.items():
        scheduler.add_job(
            job(job_of.get(name, name)), trigger, id=name, coalesce=True, max_instances=1, replace_existing=True,
            misfire_grace_time=60 if name == "publish" else MISFIRE_GRACE_S,
        )
