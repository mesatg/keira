import argparse
import json
import sys
from datetime import datetime

from keira.character import Scene, load_character
from keira.config import LORA_FILE, REFERENCE_IMAGE, Settings
from keira.dataset.contact_sheet import build_contact_sheet
from keira.dataset.generate import generate_candidates
from keira.dataset.scenes import all_scenes
from keira.dataset.select import apply_selection, parse_selection
from keira.fal_gateway import FalGateway, GatewayError
from keira.lora import load_lora, train_lora
from keira.render import render

USER_ERRORS = (GatewayError, ValueError, OSError)


def _make_gateway(settings: Settings):
    return FalGateway(settings)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="keira")
    sub = p.add_subparsers(dest="command", required=True)

    dataset = sub.add_parser("dataset", help="candidate dataset tools")
    dsub = dataset.add_subparsers(dest="action", required=True)
    gen = dsub.add_parser("generate", help="generate candidate images (paid)")
    gen.add_argument("--count", type=int, default=36, help="1-36 first batch, up to 48 adds the text-free extra batch")
    sel = dsub.add_parser("select", help="pick training images, e.g. '1,4,7-9'")
    sel.add_argument("selection")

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
    return p


def _dataset_generate(args, settings: Settings, state: dict) -> None:
    character = load_character()
    scenes = all_scenes()[: args.count]
    gateway = state["gateway"] = _make_gateway(settings)
    reference_url = gateway.upload(REFERENCE_IMAGE)
    candidates = settings.data_dir / "candidates"
    report = generate_candidates(gateway, character, candidates, scenes, reference_url)
    print(f"saved {len(report.saved)}, skipped {len(report.skipped)}, failed {len(report.failed)}")
    for number, reason in report.failed:
        print(f"  failed #{number}: {reason}")
    print(f"contact sheet: {build_contact_sheet(candidates)}")


def _dataset_select(args, settings: Settings, state: dict) -> None:
    candidates = settings.data_dir / "candidates"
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
    written = apply_selection(candidates, numbers, train_dir, load_character())
    print(f"selected {len(written)} training images in {train_dir}")


def _lora_train(args, settings: Settings, state: dict) -> None:
    character = load_character()
    gateway = state["gateway"] = _make_gateway(settings)
    print("training… this takes several minutes")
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
    ("lora", "train"): _lora_train,
    ("render", None): _render,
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
