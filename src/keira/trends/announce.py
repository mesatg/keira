"""Şükrü's Sunday trend announcement over WhatsApp, with the "not ready yet" and failed-send fallbacks."""
import logging
import threading
from datetime import UTC, datetime, timedelta

from keira.config import Settings
from keira.schedule import TR
from keira.trends.models import TrendReport
from keira.trends.report import announcement_text, list_weeks, load_report, new_token, save_report
from keira.trends.scan import SCAN_FAILED_NOTE, STALE_RUNNING

log = logging.getLogger(__name__)

WAIT_TEXT = "📊 Trend raporu hâlâ hazırlanıyor, bitince linki atacağım."
NOT_FINISHED = "tarama tamamlanamadı"
# "check announced_at -> send -> save" runs under this lock so the 10:00 job, a finished scan and the
# webhook can never announce the same week twice.
_LOCK = threading.Lock()


def trend_week(now_utc: datetime) -> str:
    """The week's name: the TR date of the Sunday on or before now (on Sunday, today's TR date)."""
    d = now_utc.astimezone(TR).date()
    return (d - timedelta(days=(d.weekday() + 1) % 7)).isoformat()


def _send(wa, text: str) -> bool:
    try:
        wa.send_text(text)
        return True
    except Exception:  # noqa: BLE001 - WhatsAppError or anything else: the message stays pending
        log.exception("trend announcement send failed")
        return False


def _update(settings: Settings, report: TrendReport, **fields) -> None:
    """Set only these fields on the newest saved report (a scan may have saved since), or save report."""
    current = load_report(settings.data_dir, report.week) or report
    for name, value in fields.items():
        setattr(current, name, value)
    save_report(settings.data_dir, current)


def _deliver(settings: Settings, wa, report: TrendReport, now_utc: datetime) -> None:
    """Send the link (or the failure note) for a finished scan; a failed send stays pending. Hold _LOCK."""
    if report.status == "failed":
        text = SCAN_FAILED_NOTE.format(reason=report.failure or "bilinmiyor")
    else:
        text = announcement_text(report, settings.public_base_url)
    if _send(wa, text):
        _update(settings, report, announce_pending=False, announced_at=now_utc)
    else:
        _update(settings, report, announce_pending=True)


def _in_progress(report: TrendReport | None, now_utc: datetime, scan_running: bool) -> bool:
    if scan_running:
        return True
    return (
        report is not None
        and report.status == "running"
        and report.attempts > 0
        and now_utc - report.started_at <= STALE_RUNNING
    )


def announce_due(settings: Settings, wa, now_utc: datetime, *, scan_running: bool = False) -> None:
    """The Sunday 10:00 TR action, sent right after the morning messages.

    scan_running: the trend_scan job lock is held. Only a scan really in progress gets the wait text;
    a missed, killed or stale scan is announced as failed so the user is never left waiting.
    """
    with _LOCK:
        week = trend_week(now_utc)
        report = load_report(settings.data_dir, week)
        if report is not None and report.announced_at is not None:
            return
        if _in_progress(report, now_utc, scan_running):
            if report is None:  # a placeholder so the flag persists; scan_week treats attempts == 0 as fresh
                report = TrendReport(
                    week=week, token=new_token(), status="running", started_at=now_utc, finished_at=None,
                    attempts=0, notes=[], ideas=[], spent_usd=0.0,
                )
            if not report.announce_pending:
                _send(wa, WAIT_TEXT)
            _update(settings, report, announce_pending=True)
            return
        if report is None and not settings.apify_token:
            return  # no scan can run: the missing-token alert already told the user
        if report is None or report.status == "running":
            report = report or TrendReport(
                week=week, token=new_token(), status="failed", started_at=now_utc, finished_at=None,
                attempts=0, notes=[], ideas=[], spent_usd=0.0,
            )
            report.status, report.failure = "failed", NOT_FINISHED
            _update(settings, report, status="failed", failure=NOT_FINISHED)
        _deliver(settings, wa, report, now_utc)


def _deliver_if_pending(settings: Settings, wa, week: str, fallback: TrendReport | None) -> None:
    report = load_report(settings.data_dir, week) or fallback
    if report is not None and report.announce_pending and report.status != "running" and report.announced_at is None:
        _deliver(settings, wa, report, datetime.now(UTC))


def after_scan(settings: Settings, wa, report: TrendReport) -> None:
    """A scan ended: send what the 10:00 message promised."""
    with _LOCK:
        _deliver_if_pending(settings, wa, report.week, report)


def flush_pending(settings: Settings, wa) -> None:
    """The user wrote to us: retry a pending announcement of the latest week."""
    with _LOCK:
        weeks = list_weeks(settings.data_dir)
        if weeks:
            _deliver_if_pending(settings, wa, weeks[0], None)
