import shutil
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from keira.budget import BudgetGuard
from keira.claude_gateway import ClaudeError, ClaudeUnavailable
from keira.compose import mirror, to_feed, to_story
from keira.config import REFERENCE_IMAGE
from keira.content import DayPlan, PlannedItem
from keira.fal_gateway import GatewayError
from keira.planner import plan_day, plan_week
from keira.qa import check_image, only_mirror_issue
from keira.render import needs_reference_render, render, render_reference
from keira.schedule import LA, to_tr, week_start
from keira.store import (
    append_life_log,
    day_dir,
    item_path,
    item_status,
    load_arc,
    load_pinned_post,
    load_plan,
    mark_item,
    pinned_dir,
    recent_life_log,
    save_arc,
    save_plan,
    update_item,
)
from keira.weather import la_forecast

MAX_ATTEMPTS = 3
RENDER_ESTIMATE = 0.035
QA_ESTIMATE = 0.03
PLAN_WEEK_ESTIMATE = 0.10
PLAN_DAY_ESTIMATE = 0.30  # two calls: plan_day may retry once

MONTHS_TR = (
    "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
    "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
)
WEEKDAYS_TR = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")


def spend_day(today: date | None = None) -> date:
    """The day money is spent (LA), as opposed to the day being planned."""
    return today or datetime.now(LA).date()


def ensure_can_plan(guard: BudgetGuard, today: date | None, usd: float, kind: str) -> None:
    if not guard.can_spend(spend_day(today), usd, kind):
        raise ClaudeError("daily budget cap reached before planning")


@dataclass
class DayReport:
    date: date
    ready: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    skipped_budget: list[str] = field(default_factory=list)
    skipped_error: list[str] = field(default_factory=list)
    manual_tasks: list[str] = field(default_factory=list)
    spend_today: float = 0.0
    month_spend: float = 0.0
    warning: str | None = None


def _compose(item: PlannedItem, raw: Path, final: Path) -> None:
    if item.kind == "story":
        to_story(raw, final, item.overlay_text, item.overlay_position, item.scene.capture)
    else:
        to_feed(raw, final, item.scene.capture)


def _produce(item, d, today, *, fal, claude, settings, character, lora, guard) -> tuple[str, str]:
    """Returns (outcome, note); outcome is ready | failed | skipped | skipped_error."""
    raw = item_path(settings.data_dir, d, item.id, "raw")
    final = item_path(settings.data_dir, d, item.id, "final")
    size = "portrait_16_9" if item.kind == "story" else "portrait_4_3"
    last = "no attempt"
    transient = False  # last failure was an outage, not a content verdict
    have_raw = raw.exists()  # paid earlier (interrupted run / QA was budget-blocked or down)
    reference_url = None  # uploaded once, only if a special-look render needs it
    for _ in range(MAX_ATTEMPTS):
        if not have_raw:
            if not guard.can_spend(today, RENDER_ESTIMATE, "render"):
                return "skipped", ""
            try:
                if needs_reference_render(item.scene):
                    if reference_url is None:
                        reference_url = fal.upload(REFERENCE_IMAGE)
                    aspect = "9:16" if item.kind == "story" else "3:4"
                    render_reference(fal, item.scene, reference_url, raw, aspect_ratio=aspect)
                else:
                    render(fal, character, lora, item.scene, raw, image_size=size)
            except GatewayError as e:
                last = f"render failed: {e}"
                transient = str(e) != "nsfw"
                continue
            have_raw = True
        if not guard.can_spend(today, QA_ESTIMATE, "qa"):
            return "skipped", ""
        try:
            qa = check_image(claude, REFERENCE_IMAGE, raw, item)
        except ClaudeError as e:
            last = f"qa failed: {e}"
            transient = isinstance(e, ClaudeUnavailable)
            continue  # retry QA on the same raw: no new render
        transient = False
        if qa.passed:
            _compose(item, raw, final)
            return "ready", ""
        if only_mirror_issue(qa):
            mirror(raw)
            _compose(item, raw, final)
            return "ready", "mirrored"
        have_raw = False  # QA rejected this render; the next attempt renders again
        raw.unlink(missing_ok=True)
        last = "; ".join(qa.issues) or "qa failed"
    if transient:
        return "skipped_error", last
    return "failed", last


def apply_pinned_post(data_dir: Path, d: date, plan: DayPlan, pinned: list[PlannedItem]) -> DayPlan:
    """Make the hand-made post the day's post: it replaces any planned post items, its photos are ready as-is.

    A pinned post is approved: it is only pinned after the user approved it in chat.
    """
    statuses = item_status(data_dir, d)
    for item in pinned:
        entry = statuses.get(item.id, {})
        if entry.get("note") != "pinned":
            final = item_path(data_dir, d, item.id, "final")
            final.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(pinned_dir(data_dir, d) / f"{item.id}.png", final)
            item_path(data_dir, d, item.id, "jpeg").unlink(missing_ok=True)  # stale jpeg of a planned post
            mark_item(data_dir, d, item.id, "ready", note="pinned")
            entry = {}
        if not entry.get("decision"):
            update_item(data_dir, d, item.id, decision="approved")
    if [i for i in plan.items if i.kind == "feed"] != pinned:
        plan = plan.model_copy(update={"items": [i for i in plan.items if i.kind != "feed"] + list(pinned)})
        save_plan(data_dir, plan)
    return plan


def run_day(
    d: date, *, fal, claude, settings, character, lora, guard: BudgetGuard, today: date | None = None,
    note: str | None = None,
) -> DayReport:
    today = spend_day(today)
    data_dir = settings.data_dir
    if settings.stories_paused_until is not None and d < settings.stories_paused_until:
        return _post_only_day(d, settings, load_pinned_post(data_dir, d), guard, today)
    ws = week_start(d)
    arc = load_arc(data_dir, ws)
    if arc is None:
        ensure_can_plan(guard, today, PLAN_WEEK_ESTIMATE, "plan_week")
        arc = plan_week(claude, character, ws, recent_life_log(data_dir, ws))
        save_arc(data_dir, arc)
    pinned = load_pinned_post(data_dir, d)
    plan = load_plan(data_dir, d)
    if plan is None:
        ensure_can_plan(guard, today, PLAN_DAY_ESTIMATE, "plan_day")
        plan = plan_day(
            claude, character, d, arc, recent_life_log(data_dir, d), la_forecast(d), note=note,
        )
        save_plan(data_dir, plan)
    if pinned is not None:
        plan = apply_pinned_post(data_dir, d, plan, pinned)

    report = DayReport(date=d, manual_tasks=list(plan.manual_tasks))
    statuses = item_status(data_dir, d)
    for item in plan.items:
        if statuses.get(item.id, {}).get("status") == "ready":
            report.ready.append(item.id)
            continue
        if statuses.get(item.id, {}).get("status") == "failed":
            report.failed.append((item.id, statuses[item.id].get("note", "")))
            continue
        outcome, note = _produce(
            item, d, today, fal=fal, claude=claude, settings=settings,
            character=character, lora=lora, guard=guard,
        )
        if outcome == "ready":
            mark_item(data_dir, d, item.id, "ready", note=note)
            report.ready.append(item.id)
        elif outcome == "failed":
            mark_item(data_dir, d, item.id, "failed", note=note)
            report.failed.append((item.id, note))
        elif outcome == "skipped_error":
            report.skipped_error.append(item.id)
        else:
            report.skipped_budget.append(item.id)

    append_life_log(data_dir, d, plan.life_log_entry)
    report.spend_today = guard.day_spend(today)
    report.month_spend = guard.month_spend(today)
    report.warning = guard.warning(today)
    out = day_dir(data_dir, d)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary_tr.md").write_text(
        summary_tr(plan, report, arc_title=arc.title), encoding="utf-8"
    )
    return report


def _post_only_day(d: date, settings, pinned: list[PlannedItem] | None, guard: BudgetGuard, today: date) -> DayReport:
    """Stories are paused: nothing is planned or paid for; a pinned (chat-approved) post still joins the day."""
    report = DayReport(date=d)
    if pinned is None:
        return report
    plan = DayPlan(date=d, arc_beat="stories paused", items=[], life_log_entry="")
    plan = apply_pinned_post(settings.data_dir, d, plan, pinned)
    statuses = item_status(settings.data_dir, d)
    report.ready = [i.id for i in plan.items if statuses.get(i.id, {}).get("status") == "ready"]
    report.spend_today = guard.day_spend(today)
    report.month_spend = guard.month_spend(today)
    return report


def summary_tr(plan: DayPlan, report: DayReport, arc_title: str | None = None) -> str:
    """The WhatsApp summary covers stories only: posts are prepared and approved in the Claude Code chat."""
    d = plan.date
    stories = [i for i in plan.items if i.kind == "story"]
    lines = [
        f"☀️ Keira'nın {d.day} {MONTHS_TR[d.month - 1]} günü — {len(stories)} story",
        f"📖 Hikâye: {arc_title or plan.arc_beat}, {WEEKDAYS_TR[d.weekday()]}",
        "",
    ]
    for item in stories:
        tr = f"{to_tr(d, item.la_time):%H:%M} TR / {item.la_time:%H:%M} LA"
        text = (item.overlay_text or "").splitlines()[0:1]
        text = text[0] if text else ""
        lines.append(f"• {tr} — {item.id}" + (f": {text[:50]}" if text else ""))
    lines.append("")
    if report.manual_tasks:
        lines.append("✋ Bugün elle:")
        lines.extend(f"  - {t}" for t in report.manual_tasks)
    else:
        lines.append("✋ Bugün elle: yok")
    if report.failed:
        lines.append("❌ Üretilemedi:")
        lines.extend(f"  - {i}: {why}" for i, why in report.failed)
    if report.skipped_budget:
        lines.append("⏸️ Bütçe sınırı nedeniyle üretilmedi: " + ", ".join(report.skipped_budget))
    if report.skipped_error:
        lines.append("🔁 Geçici hata, sonraki çalıştırmada denenecek: " + ", ".join(report.skipped_error))
    lines.append(f"💸 Bugün: ${report.spend_today:.2f} (ay: ${report.month_spend:.2f} / $100)")
    if report.warning:
        lines.append(report.warning)
    return "\n".join(lines) + "\n"
