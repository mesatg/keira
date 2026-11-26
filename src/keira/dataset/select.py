import json
import shutil
from pathlib import Path

from keira.character import Character, Scene, build_prompt


def parse_selection(text: str, available: set[int]) -> list[int]:
    chosen: set[int] = set()
    bad: list[str] = []
    for raw in text.split(","):
        token = raw.strip()
        if not token:
            continue
        try:
            if "-" in token:
                lo_s, hi_s = token.split("-", 1)
                lo, hi = int(lo_s), int(hi_s)
                if lo > hi:
                    raise ValueError
                nums = list(range(lo, hi + 1))
            else:
                nums = [int(token)]
        except ValueError:
            bad.append(f"{token} (not a number)")
            continue
        for n in nums:
            if n not in available:
                bad.append(f"{n} (not available)")
            elif n in chosen:
                bad.append(f"{n} (duplicate)")
            else:
                chosen.add(n)
    if bad:
        raise ValueError("Invalid selection: " + ", ".join(bad))
    return sorted(chosen)


def v3_caption(character: Character, scene: Scene) -> str:
    """Only what changes from photo to photo; her face and hair are left to the trigger word to learn."""
    return ", ".join([
        f"photo of {character.trigger_word} woman",
        scene.framing,
        f"facial expression and pose: {scene.expression}",
        scene.outfit,
        scene.earrings,
        scene.setting,
        scene.lighting,
    ])


def apply_selection(
    candidates_dir: Path, numbers: list[int], train_dir: Path, character: Character, *, v3: bool = False
) -> list[Path]:
    manifest = json.loads((candidates_dir / "manifest.json").read_text(encoding="utf-8"))
    missing = [
        n
        for n in numbers
        if not (candidates_dir / f"candidate_{n:02d}.png").exists()
        or f"candidate_{n:02d}.png" not in manifest
    ]
    if missing:
        raise ValueError(f"Missing candidates (png or manifest entry): {missing}")

    if train_dir.exists():
        shutil.rmtree(train_dir)
    train_dir.mkdir(parents=True)
    written: list[Path] = []
    for n in numbers:
        name = f"candidate_{n:02d}.png"
        scene = Scene(**manifest[name]["scene"])
        dest = train_dir / f"keira_{n:02d}.png"
        shutil.copyfile(candidates_dir / name, dest)
        caption = v3_caption(character, scene) if v3 else build_prompt(character, scene, use_trigger=True)
        (train_dir / f"keira_{n:02d}.txt").write_text(caption, encoding="utf-8")
        written.append(dest)
    return written
