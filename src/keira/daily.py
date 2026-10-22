from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from keira.budget import BudgetGuard
from keira.claude_gateway import ClaudeError
from keira.compose import mirror, to_feed, to_story
from keira.config import REFERENCE_IMAGE
from keira.content import DayPlan, PlannedItem
from keira.fal_gateway import GatewayError
from keira.planner import plan_day, plan_week
from keira.qa import check_image, only_mirror_issue
from keira.render import render
from keira.schedule import to_tr, week_start
from keira.store import (
    append_life_log,
    day_dir,
    item_path,
    item_status,
    load_arc,
    load_plan,
    mark_item,
    recent_life_log,
    save_arc,
    save_plan,
)
from keira.weather import la_forecast

MAX_ATTEMPTS = 3
RENDER_ESTIMATE = 0.035
QA_ESTIMATE = 0.03
PLAN_WEEK_ESTIMATE = 0.10
PLAN_DAY_ESTIMATE = 0.15

MONTHS_TR = (
    "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
    "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
)
WEEKDAYS_TR = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")


def ensure_can_plan(guard: BudgetGuard, d: date, usd: float, kind: str) -> None:
    if not guard.can_spend(d, usd, kind):
        raise ClaudeError("daily budget cap reached before planning")


@dataclass
class DayReport:
    date: date
    ready: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    skipped_budget: list[str] = field(default_factory=list)
    manual_tasks: list[str] = field(default_factory=list)
    spend_today: float = 0.0
    month_spend: float = 0.0
    warning: str | None = None


def _compose(item: PlannedItem, raw: Path, final: Path) -> None:
    if item.kind == "story":
        to_story(raw, final, item.overlay_text)
    else:
        to_feed(raw, final)


def _produce(item, d, *, fal, claude, settings, character, lora, guard) -> tuple[str, str]:
    """Returns (outcome, note); outcome is ready | failed | skipped."""
    raw = item_path(settings.data_dir, d, item.id, "raw")
    final = item_path(settings.data_dir, d, item.id, "final")
    size = "portrait_16_9" if item.kind == "story" else "portrait_4_3"
    last = "no attempt"
    reuse_raw = raw.exists()  # paid earlier (interrupted run / QA was budget-blocked)
    for _ in range(MAX_ATTEMPTS):
        if reuse_raw:
            reuse_raw = False
        else:
            if not guard.can_spend(d, RENDER_ESTIMATE, "render"):
                return "skipped", ""
            try:
                render(fal, character, lora, item.scene, raw, image_size=size)
            except GatewayError as e:
                last = f"render failed: {e}"
                continue
        if not guard.can_spend(d, QA_ESTIMATE, "qa"):
            return "skipped", ""
        try:
            qa = check_image(claude, REFERENCE_IMAGE, raw, item)
        except ClaudeError as e:
            last = f"qa failed: {e}"
            continue
        if qa.passed:
            _compose(item, raw, final)
            return "ready", ""
        if only_mirror_issue(qa):
            mirror(raw)
            _compose(item, raw, final)
            return "ready", "mirrored"
        last = "; ".join(qa.issues) or "qa failed"
    return "failed", last


def run_day(d: date, *, fal, claude, settings, character, lora, guard: BudgetGuard) -> DayReport:
    data_dir = settings.data_dir
    ws = week_start(d)
    arc = load_arc(data_dir, ws)
    if arc is None:
        ensure_can_plan(guard, d, PLAN_WEEK_ESTIMATE, "plan_week")
        arc = plan_week(claude, character, ws, recent_life_log(data_dir, ws))
        save_arc(data_dir, arc)
    plan = load_plan(data_dir, d)
    if plan is None:
        ensure_can_plan(guard, d, PLAN_DAY_ESTIMATE, "plan_day")
        plan = plan_day(claude, character, d, arc, recent_life_log(data_dir, d), la_forecast(d))
        save_plan(data_dir, plan)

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
            item, d, fal=fal, claude=claude, settings=settings,
            character=character, lora=lora, guard=guard,
        )
        if outcome == "ready":
            mark_item(data_dir, d, item.id, "ready", note=note)
            report.ready.append(item.id)
        elif outcome == "failed":
            mark_item(data_dir, d, item.id, "failed", note=note)
            report.failed.append((item.id, note))
        else:
            report.skipped_budget.append(item.id)

    append_life_log(data_dir, d, plan.life_log_entry)
    report.spend_today = guard.day_spend(d)
    report.month_spend = guard.month_spend(d)
    report.warning = guard.warning(d)
    out = day_dir(data_dir, d)
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary_tr.md").write_text(
        summary_tr(plan, report, arc_title=arc.title), encoding="utf-8"
    )
    return report


def summary_tr(plan: DayPlan, report: DayReport, arc_title: str | None = None) -> str:
    d = plan.date
    stories = sum(1 for i in plan.items if i.kind == "story")
    feeds = sum(1 for i in plan.items if i.kind == "feed")
    head = f"{stories} story" + (f" + {feeds} post" if feeds else "")
    lines = [
        f"☀️ Keira'nın {d.day} {MONTHS_TR[d.month - 1]} günü — {head}",
        f"📖 Hikâye: {arc_title or plan.arc_beat}, {WEEKDAYS_TR[d.weekday()]}",
        "",
    ]
    for item in plan.items:
        tr = to_tr(d, item.la_time).strftime("%H:%M")
        text = (item.overlay_text if item.kind == "story" else item.caption) or ""
        text = text.splitlines()[0] if text else ""
        label = "Post" if item.kind == "feed" else item.id
        lines.append(f"• {tr} — {label}" + (f": {text[:50]}" if text else ""))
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
    lines.append(f"💸 Bugün: ${report.spend_today:.2f} (ay: ${report.month_spend:.2f} / $100)")
    if report.warning:
        lines.append(report.warning)
    return "\n".join(lines) + "\n"
