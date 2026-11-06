"""Şükrü's Sunday trend announcement over WhatsApp, with the "not ready yet" and failed-send fallbacks."""
import logging
from datetime import UTC, datetime, timedelta

from keira.config import Settings
from keira.schedule import TR
from keira.trends.models import TrendReport
from keira.trends.report import announcement_text, list_weeks, load_report, new_token, save_report
from keira.trends.scan import SCAN_FAILED_NOTE

log = logging.getLogger(__name__)

WAIT_TEXT = "📊 Trend raporu hâlâ hazırlanıyor, bitince linki atacağım."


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


def _deliver(settings: Settings, wa, report: TrendReport, now_utc: datetime) -> None:
    """Send the link (or the failure note) for a finished scan; a failed send stays pending."""
    if report.status == "failed":
        text = SCAN_FAILED_NOTE.format(reason=report.failure or "bilinmiyor")
    else:
        text = announcement_text(report, settings.public_base_url)
    if _send(wa, text):
        report.announce_pending = False
        report.announced_at = now_utc
    else:
        report.announce_pending = True
    save_report(settings.data_dir, report)


def announce_due(settings: Settings, wa, now_utc: datetime) -> None:
    """The Sunday 10:00 TR action, sent right after the morning messages."""
    week = trend_week(now_utc)
    report = load_report(settings.data_dir, week)
    if report is None and not settings.apify_token:
        return  # no scan can run: the missing-token alert already told the user
    if report is None or report.status == "running":
        _send(wa, WAIT_TEXT)
        if report is None:  # a placeholder so the flag persists; scan_week treats attempts == 0 as fresh
            report = TrendReport(
                week=week, token=new_token(), status="running", started_at=now_utc, finished_at=None,
                attempts=0, notes=[], ideas=[], spent_usd=0.0,
            )
        report.announce_pending = True
        save_report(settings.data_dir, report)
    elif report.announced_at is None:
        _deliver(settings, wa, report, now_utc)


def after_scan(settings: Settings, wa, report: TrendReport) -> None:
    """A scan ended: send what the 10:00 message promised."""
    if report.announce_pending and report.status != "running" and report.announced_at is None:
        _deliver(settings, wa, report, datetime.now(UTC))


def flush_pending(settings: Settings, wa) -> None:
    """The user wrote to us: retry a pending announcement of the latest week."""
    weeks = list_weeks(settings.data_dir)
    if not weeks:
        return
    report = load_report(settings.data_dir, weeks[0])
    if report is not None:
        after_scan(settings, wa, report)
