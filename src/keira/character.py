from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel

from keira.config import CHARACTER_FILE


class Scene(BaseModel):
    setting: str
    outfit: str
    lighting: str
    framing: str
    expression: str
    earrings: str = "thin silver hoop earrings"
    makeup: str = "natural minimal makeup"
    keira_visible: bool = True
    # How the photo was taken. Anything but "clean" is degraded in compose (after QA), not in the render.
    capture: Literal["clean", "soft_focus", "motion_blur", "shaky", "grainy_low_light", "washed_out"] = "clean"


SELFIE_HINT = (
    "smartphone front-camera selfie she takes herself, one arm extended toward the camera holding the phone "
    "just out of frame, her face close to the lens, slightly high angle, wide-angle phone lens"
)
MIRROR_SELFIE_HINT = (
    "mirror selfie, she holds her smartphone in one hand in front of the mirror, the phone clearly visible "
    "in the reflection"
)


def camera_hint(scene: "Scene") -> str | None:
    """Who holds the camera, stated first so the image model cannot miss it."""
    framing = scene.framing.lower()
    if "mirror" in framing and "selfie" in framing:
        return MIRROR_SELFIE_HINT
    if "selfie" in framing:
        return SELFIE_HINT
    return None


AMATEUR_HINT = "imperfect casual amateur phone snapshot, slightly off framing, not professional photography"


class Character(BaseModel):
    name: str
    full_name: str
    korean_name: str
    age: int
    trigger_word: str
    fixed_traits: list[str]
    style_suffix: str
    safety_suffix: str
    persona: dict[str, str]


def load_character(path: Path = CHARACTER_FILE) -> Character:
    with path.open(encoding="utf-8") as f:
        return Character(**yaml.safe_load(f))


def build_prompt(c: Character, scene: Scene, *, use_trigger: bool) -> str:
    style = [c.style_suffix] if scene.capture == "clean" else [c.style_suffix, AMATEUR_HINT]
    if not scene.keira_visible:
        return ", ".join(
            [
                "first-person POV smartphone photo, no face visible",
                scene.framing,
                scene.outfit,
                scene.setting,
                scene.lighting,
                *style,
                c.safety_suffix,
            ]
        )
    parts: list[str] = []
    if use_trigger:
        parts.append(f"photo of {c.trigger_word} woman")
    hint = camera_hint(scene)
    if hint:
        parts.append(hint)
    # Expression goes first: the LoRA was trained mostly on smiling photos and
    # drifts back to a smile when the expression comes late in the prompt.
    parts.append(f"facial expression: {scene.expression}")
    parts.extend(c.fixed_traits)
    parts.extend(
        [
            scene.framing,
            scene.makeup,
            scene.outfit,
            scene.earrings,
            scene.setting,
            scene.lighting,
            *style,
            c.safety_suffix,
        ]
    )
    return ", ".join(parts)
