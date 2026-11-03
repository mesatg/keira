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

from keira import store
from keira.config import TR_MORNING, TR_PRODUCE, TR_REMINDER, Settings
from keira.publisher import ensure_media_tokens, publish_due
from keira.schedule import LA, TR

log = logging.getLogger(__name__)

TOKEN_ALERT_WINDOW = timedelta(days=7)
MISFIRE_GRACE_S = 3600
JOB_NAMES = ("produce", "morning", "reminder", "publish", "refresh_ig_token")


@dataclass
class Deps:
    """What the jobs need from the outside; the app builds real ones, tests pass fakes."""

    wa: object
    ig: object
    run_day: Callable[[date], object]
    run_regen: Callable[[date], object]


# --- helpers --------------------------------------------------------------------------------


def _safe(label: str, action: Callable[[], object]) -> bool:
    try:
        action()
        return True
    except Exception:  # noqa: BLE001 - one failed message must not stop the others
        log.exception("%s failed", label)
        return False


def _alert(wa, text: str) -> None:
    _safe("alert", lambda: wa.send_text(text))


def produce_target(now_utc: datetime) -> date:
    """The LA day being produced at TR 07:00: tomorrow in Los Angeles."""
    return now_utc.astimezone(LA).date() + timedelta(days=1)


def user_day(now_utc: datetime) -> date:
    """The day the user-facing messages (TR 10:00, 16:00) are about: today's date in Istanbul.

    That is the LA day that starts at midnight LA time just after (PDT) or before (PST) the
    message, so it stays correct across both LA DST regimes.
    """
    return now_utc.astimezone(TR).date()


def _ready_items(data_dir: Path, d: date) -> dict[str, dict]:
    return {i: e for i, e in store.item_status(data_dir, d).items() if e.get("status") == "ready"}


def _count_line(data_dir: Path, d: date) -> str:
    plan = store.load_plan(data_dir, d)
    ready = _ready_items(data_dir, d)
    items = [i for i in plan.items if i.id in ready] if plan else []
    stories = sum(1 for i in items if i.kind == "story")
    posts = 1 if any(i.kind == "feed" for i in items) else 0
    return f"{stories} story" + (f", {posts} post" if posts else "")


def _approval_buttons(d: date) -> list[tuple[str, str]]:
    return [(f"approve_all:{d.isoformat()}", "✅ Hepsini onayla"), (f"review:{d.isoformat()}", "👀 Tek tek bakayım")]


def _summary(data_dir: Path, d: date) -> str:
    path = store.day_dir(data_dir, d) / "summary_tr.md"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return f"{d.isoformat()} için hazır içerik yok."


# --- jobs -----------------------------------------------------------------------------------


def produce(settings: Settings, now_utc: datetime, *, run_day: Callable[[date], object], wa) -> None:
    d = produce_target(now_utc)
    try:
        run_day(d)
        ensure_media_tokens(settings.data_dir, d)
    except Exception as e:  # noqa: BLE001 - never crash the scheduler
        log.exception("produce failed for %s", d)
        _alert(wa, f"⚠️ {d.isoformat()} üretimi başarısız: {type(e).__name__}")


def morning(settings: Settings, wa, now_utc: datetime) -> None:
    d = user_day(now_utc)
    data_dir = settings.data_dir
    summary = _summary(data_dir, d)
    if not _ready_items(data_dir, d):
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
    _safe("reminder text", lambda: wa.send_text("⏰ Bugünün içeriği hâlâ onay bekliyor."))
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
            _alert(wa, f"⚠️ Instagram token yenilenemedi ({type(e).__name__}); süresi dolmak üzere olabilir.")


def regen_in_thread(settings: Settings, run_day: Callable[[date], object], wa) -> Callable[[date], threading.Thread]:
    """A run_regen that re-runs one day in a background thread (so the caller never blocks)."""

    def run(d: date) -> threading.Thread:
        def work() -> None:
            try:
                run_day(d)
                ensure_media_tokens(settings.data_dir, d)
            except Exception as e:  # noqa: BLE001
                log.exception("regeneration failed for %s", d)
                _alert(wa, f"⚠️ {d.isoformat()} yeniden üretimi başarısız: {type(e).__name__}")

        thread = threading.Thread(target=work, name=f"regen-{d.isoformat()}", daemon=True)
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


# --- wiring ---------------------------------------------------------------------------------


_LOCKS = {name: threading.Lock() for name in JOB_NAMES}


def is_running(name: str) -> bool:
    return _LOCKS[name].locked()


def run_job(name: str, settings: Settings, deps: Deps, now_utc: datetime) -> bool:
    """Run one job unless the same job is already running (admin and scheduler share the lock)."""
    lock = _LOCKS[name]
    if not lock.acquire(blocking=False):
        log.warning("job %s skipped: already running", name)
        return False
    try:
        _run_job(name, settings, deps, now_utc)
    finally:
        lock.release()
    return True


def _run_job(name: str, settings: Settings, deps: Deps, now_utc: datetime) -> None:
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
    }
    for name, trigger in triggers.items():
        scheduler.add_job(
            job(name), trigger, id=name, coalesce=True, max_instances=1, replace_existing=True,
            misfire_grace_time=60 if name == "publish" else MISFIRE_GRACE_S,
        )
