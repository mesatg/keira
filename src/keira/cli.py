import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from keira.budget import BudgetGuard
from keira.character import Scene, load_character
from keira.claude_gateway import ClaudeError, ClaudeGateway
from keira.config import LORA_FILE, REFERENCE_IMAGE, Settings
from keira.daily import PLAN_WEEK_ESTIMATE, ensure_can_plan, run_day
from keira.dataset.check import check_candidates
from keira.dataset.contact_sheet import build_contact_sheet
from keira.dataset.generate import PROMPT_PREFIX, V3_PREFIX, generate_candidates
from keira.dataset.scenes import all_scenes
from keira.dataset.v3_scenes import all_v3_scenes
from keira.dataset.select import apply_selection, parse_selection
from keira.fal_gateway import FalGateway, GatewayError
from keira.lora import load_lora, train_lora
from keira.planner import plan_week
from keira.render import render
from keira.schedule import LA, week_start
from keira.store import load_arc, recent_life_log, save_arc

USER_ERRORS = (GatewayError, ClaudeError, ValueError, OSError)


def _make_gateway(settings: Settings):
    return FalGateway(settings)


def _make_claude(settings: Settings):
    return ClaudeGateway(settings)


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"invalid date {text!r}, expected YYYY-MM-DD") from None


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="keira")
    sub = p.add_subparsers(dest="command", required=True)

    dataset = sub.add_parser("dataset", help="candidate dataset tools")
    dsub = dataset.add_subparsers(dest="action", required=True)
    gen = dsub.add_parser("generate", help="generate candidate images (paid)")
    gen.add_argument("--count", type=int, default=36, help="1-36 first batch, up to 48 adds the text-free extra batch")
    gen.add_argument("--v3", action="store_true", help="the v3 set (expressions, poses, bold outfits) in data/candidates_v3")
    dsub.add_parser("check", help="QA the v3 candidates and mark them on the contact sheet (paid, Claude)")
    sel = dsub.add_parser("select", help="pick training images, e.g. '1,4,7-9'")
    sel.add_argument("selection")
    sel.add_argument("--v3", action="store_true", help="pick from data/candidates_v3 with v3 captions")

    lora = sub.add_parser("lora", help="LoRA tools")
    lsub = lora.add_subparsers(dest="action", required=True)
    train = lsub.add_parser("train", help="train the LoRA (paid)")
    train.add_argument("--force", action="store_true")

    r = sub.add_parser("render", help="render an image with the LoRA (paid)")
    r.add_argument("--setting", required=True)
    r.add_argument("--outfit", required=True)
    r.add_argument("--lighting", default="golden hour")
    r.add_argument("--framing", default="waist-up")
    r.add_argument("--expression", default="soft smile")
    r.add_argument("--earrings")

    week = sub.add_parser("week", help="weekly arc tools")
    wsub = week.add_subparsers(dest="action", required=True)
    wplan = wsub.add_parser("plan", help="plan the weekly arc (paid, Claude)")
    wplan.add_argument("--date", help="any date in the week, YYYY-MM-DD (default: tomorrow in LA)")
    wplan.add_argument("--note", help="creator direction for this week's arc")

    day = sub.add_parser("day", help="daily production")
    dsub2 = day.add_subparsers(dest="action", required=True)
    drun = dsub2.add_parser("run", help="plan, render, check and compose a day (paid)")
    drun.add_argument("--date", help="YYYY-MM-DD (default: tomorrow in LA)")
    drun.add_argument("--note", help="creator direction for this day's plan")

    sub.add_parser("budget", help="show today's and this month's spend")
    return p


def _target_date(args) -> date:
    if args.date:
        return _parse_date(args.date)
    return datetime.now(LA).date() + timedelta(days=1)


def _guard(settings: Settings) -> BudgetGuard:
    return BudgetGuard(settings.data_dir / "ledger.jsonl")


def _week_plan(args, settings: Settings, state: dict) -> None:
    d = _target_date(args)
    ws = week_start(d)
    character = load_character()
    claude = _make_claude(settings)
    arc = load_arc(settings.data_dir, ws)
    if arc is None:
        ensure_can_plan(_guard(settings), None, PLAN_WEEK_ESTIMATE, "plan_week")
        arc = plan_week(
            claude, character, ws, recent_life_log(settings.data_dir, ws), note=args.note
        )
        save_arc(settings.data_dir, arc)
    print(f"week of {ws.isoformat()}: {arc.title}")
    for name, beat in zip(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), arc.beats):
        print(f"  {name}: {beat}")


def _day_run(args, settings: Settings, state: dict) -> None:
    d = _target_date(args)
    character = load_character()
    claude = _make_claude(settings)
    lora = load_lora(LORA_FILE)
    fal = state["gateway"] = _make_gateway(settings)
    run_day(
        d, fal=fal, claude=claude, settings=settings, character=character,
        lora=lora, guard=_guard(settings), note=args.note,
    )
    summary = settings.data_dir / "days" / d.isoformat() / "summary_tr.md"
    print(summary.read_text(encoding="utf-8"))


def _budget(args, settings: Settings, state: dict) -> None:
    guard = _guard(settings)
    today = datetime.now(LA).date()
    print(f"today: ${guard.day_spend(today):.2f}")
    print(f"this month: ${guard.month_spend(today):.2f}")
    warning = guard.warning(today)
    if warning:
        print(warning)


def _candidates_dir(settings: Settings, v3: bool) -> Path:
    return settings.data_dir / ("candidates_v3" if v3 else "candidates")


def _dataset_generate(args, settings: Settings, state: dict) -> None:
    character = load_character()
    scenes = (all_v3_scenes() if args.v3 else all_scenes())[: args.count]
    gateway = state["gateway"] = _make_gateway(settings)
    reference_url = gateway.upload(REFERENCE_IMAGE)
    candidates = _candidates_dir(settings, args.v3)
    report = generate_candidates(
        gateway, character, candidates, scenes, reference_url, prefix=V3_PREFIX if args.v3 else PROMPT_PREFIX
    )
    print(f"saved {len(report.saved)}, skipped {len(report.skipped)}, failed {len(report.failed)}")
    for number, reason in report.failed:
        print(f"  failed #{number}: {reason}")
    print(f"contact sheet: {build_contact_sheet(candidates)}")


def _dataset_check(args, settings: Settings, state: dict) -> None:
    candidates = _candidates_dir(settings, True)
    failed = check_candidates(_make_claude(settings), REFERENCE_IMAGE, candidates)
    for name, issues in failed.items():
        print(f"  {name}: {'; '.join(issues)}")
    print(f"failed {len(failed)}; contact sheet: {build_contact_sheet(candidates)}")


def _dataset_select(args, settings: Settings, state: dict) -> None:
    candidates = _candidates_dir(settings, args.v3)
    available: set[int] = set()
    manifest = candidates / "manifest.json"
    if manifest.exists():
        names = json.loads(manifest.read_text(encoding="utf-8"))
        available = {
            int(n[len("candidate_") : -len(".png")])
            for n in names
            if n.startswith("candidate_") and n.endswith(".png")
        }
    numbers = parse_selection(args.selection, available)
    train_dir = settings.data_dir / "training"
    written = apply_selection(candidates, numbers, train_dir, load_character(), v3=args.v3)
    print(f"selected {len(written)} training images in {train_dir}")


def _lora_train(args, settings: Settings, state: dict) -> None:
    character = load_character()
    gateway = state["gateway"] = _make_gateway(settings)
    print("training... this takes several minutes")
    info = train_lora(
        gateway, settings.data_dir / "training", character.trigger_word, force=args.force
    )
    print(f"LoRA trained on {info.image_count} images (trigger word {info.trigger_word})")


def _render(args, settings: Settings, state: dict) -> None:
    character = load_character()
    lora = load_lora(LORA_FILE)
    fields = {
        "setting": args.setting,
        "outfit": args.outfit,
        "lighting": args.lighting,
        "framing": args.framing,
        "expression": args.expression,
    }
    if args.earrings:
        fields["earrings"] = args.earrings
    scene = Scene(**fields)
    gateway = state["gateway"] = _make_gateway(settings)
    out = settings.data_dir / "renders" / f"{datetime.now():%Y%m%d-%H%M%S}.png"
    print(f"rendered: {render(gateway, character, lora, scene, out)}")


HANDLERS = {
    ("dataset", "generate"): _dataset_generate,
    ("dataset", "select"): _dataset_select,
    ("dataset", "check"): _dataset_check,
    ("lora", "train"): _lora_train,
    ("render", None): _render,
    ("week", "plan"): _week_plan,
    ("day", "run"): _day_run,
    ("budget", None): _budget,
}


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    handler = HANDLERS[(args.command, getattr(args, "action", None))]
    state: dict = {}
    code = 0
    try:
        handler(args, Settings(), state)
    except USER_ERRORS as e:
        print(f"error: {e}", file=sys.stderr)
        code = 2
    gateway = state.get("gateway")
    if gateway is not None:
        print(f"spent so far: ${gateway.spent_usd():.2f}")
    return code


if __name__ == "__main__":
    sys.exit(main())
