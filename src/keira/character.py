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


# The phone itself is never named: naming it made the model draw a second phone in her hand or a mirror shot.
SELFIE_HINT = (
    "close-up selfie she takes herself, her outstretched arm reaching toward the viewer and cut off by the frame "
    "edge, her face close to the lens in the upper half of the frame, slightly high angle, wide-angle front-camera "
    "perspective, no phone visible in the frame"
)
MIRROR_SELFIE_HINT = (
    "mirror selfie: the photo shows her reflection in a mirror, the mirror's frame and edge clearly visible "
    "in the shot, she holds her smartphone in one hand with the phone clearly visible in the reflection"
)
GESTURES = {
    "peace sign": "her hand clearly making a peace sign, index and middle fingers raised in a V, the other fingers folded",
    "ok sign": "her hand clearly making an OK sign, thumb and index finger touching in a circle, the other three fingers raised",
    "thumbs up": "her hand clearly giving a thumbs up, fist closed with the thumb pointing up",
}


def gesture_hint(scene: "Scene") -> str | None:
    text = f"{scene.framing} {scene.setting}".lower().replace('"', "").replace("-", " ")
    for word, hint in GESTURES.items():
        if word in text:
            return hint
    return None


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
                *([gesture_hint(scene)] if gesture_hint(scene) else []),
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
    if gesture_hint(scene):
        parts.append(gesture_hint(scene))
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
