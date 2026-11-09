import math
import re

from keira.config import ENDPOINTS, PRICES_USD, REEL_MAX_SECONDS
from keira.reels.models import ReelPlan, Step, ToolEntry
from keira.reels.montage import MontageError, validate_structure


KEYFRAME_TOOL = "flux_keyframe"
VOICE_TOOL = "elevenlabs_tts"
MAX_KEYFRAMES = 2
CLIP_LENGTH_TOLERANCE_S = 0.05
SCENE_ID = re.compile(r"[A-Za-z0-9_-]{1,40}")  # scene ids end up in file paths


class ToolRefused(Exception):
    pass


class PlanInvalid(Exception):
    pass


# Tools with an empty verified_on are listed but refused until their endpoint and price are verified.
BASE_TOOLS: list[ToolEntry] = [
    ToolEntry(
        name="flux_keyframe",
        endpoint=ENDPOINTS["lora_render"],
        provider="fal",
        unit="per_call",
        usd=PRICES_USD["lora_render"],
        verified_on="2026-11-08",
        input_note="Keira LoRA still image, rendered automatically from a scene's keyframes; it is never a step.",
    ),
    ToolEntry(
        name="kling_i2v",
        endpoint="fal-ai/kling-video/v2.6/pro/image-to-video",
        provider="fal",
        unit="per_second",
        usd=0.07,
        verified_on="2026-11-08",
        input_note=(
            "Image to video. Inputs: prompt (required), start_image_url (required), end_image_url (optional last "
            'frame), negative_prompt (optional), duration (required, the string "5" or "10"). Do not send '
            "generate_audio: it is always set to false, because this price is for silent video."
        ),
        fixed_inputs={"generate_audio": False},
        required_inputs=["prompt", "start_image_url", "duration"],
        allowed_durations=["5", "10"],
    ),
    ToolEntry(
        name="motion_transfer",
        endpoint="fal-ai/kling-video/v2.6/standard/motion-control",
        provider="fal",
        unit="per_second",
        usd=0.07,
        verified_on="2026-11-08",
        input_note=(
            "Transfers the motion of a reference video onto a keyframe. Inputs: image_url (required), video_url "
            '(required), character_orientation (required, "video" for a reference up to 30s or "image" up to 10s), '
            "prompt (optional), keep_original_sound (optional). The reference is cut to the scene's length first."
        ),
        required_inputs=["image_url", "video_url", "character_orientation"],
        reference_limits={"character_orientation=image": 10.0, "character_orientation=video": 30.0},
    ),
    ToolEntry(
        name="lipsync",
        endpoint="fal-ai/sync-lipsync/v2",
        provider="fal",
        unit="per_second",
        usd=0.05,
        verified_on="2026-11-08",
        input_note=(
            "Lip-syncs a video to a voice track. Inputs: video_url (required), audio_url (required), sync_mode "
            "(optional: cut_off, loop, bounce, silence or remap; default cut_off). Leave model out: this price is "
            "for the default lipsync-2."
        ),
        required_inputs=["video_url", "audio_url"],
    ),
    ToolEntry(
        name="elevenlabs_tts",
        endpoint="https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
        provider="elevenlabs",
        unit="per_1k_chars",
        usd=0.36,
        verified_on="2026-11-08",
        input_note=(
            "Keira's voice, spoken from a scene's line field; it is never a step. The price is the highest "
            "overage rate of any plan tier (about $0.36 per extra minute, about 1k characters), kept high on "
            "purpose so the budget never undercounts; the API list rate for Multilingual v2 is $0.08."
        ),
    ),
]

PLACEHOLDER = re.compile(r"\$(?:keyframe:(\d+)|(keyframe)\b|(prev)|(voice)|(reference)|(sound_guide))")


def _priced(tool: ToolEntry) -> bool:
    return bool(tool.endpoint) and 0 < tool.usd < math.inf


class Catalog:
    def __init__(self, extra: list[ToolEntry] | None = None, *, voice_ready: bool = True):
        self._tools: dict[str, ToolEntry] = {t.name: t for t in BASE_TOOLS}
        for t in extra or []:
            if any(t.name == base.name for base in BASE_TOOLS):
                raise ToolRefused(f"extra tool cannot reuse a base tool's name: {t.name}")
            self._tools[t.name] = t
        if not voice_ready:
            self._tools.pop(VOICE_TOOL, None)

    def get(self, name: str) -> ToolEntry:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolRefused(f"unknown tool: {name}")
        if not tool.verified_on:
            raise ToolRefused(f"tool not verified: {name}")
        if not _priced(tool):
            raise ToolRefused(f"tool has no endpoint or price: {name}")
        return tool

    def cost(self, tool: str, *, seconds: float = 0.0, chars: int = 0) -> float:
        t = self.get(tool)
        if t.unit == "per_second":
            return t.usd * seconds
        if t.unit == "per_1k_chars":
            return t.usd * chars / 1000
        return t.usd

    def prompt_text(self) -> str:
        lines = []
        for t in self._tools.values():
            if not t.verified_on or not _priced(t):
                continue
            line = f"- {t.name} ({t.unit}, ${t.usd}) {t.input_note}".rstrip()
            if t.fallback:
                line += f" Fallback: {t.fallback}."
            lines.append(line)
        return "\n".join(lines)


def _span_is_empty(start_s: float | None, end_s: float | None) -> bool:
    return start_s is not None and end_s is not None and not end_s > start_s


def validate_plan(plan: ReelPlan, catalog: Catalog, *, has_reference: bool, has_sound_guide: bool) -> None:
    if not plan.scenes:
        raise PlanInvalid("plan has no scenes")
    total = sum(s.duration_s for s in plan.scenes)
    if total > REEL_MAX_SECONDS:
        raise PlanInvalid(f"plan is {total}s, over the {REEL_MAX_SECONDS}s limit")
    ids = [s.id for s in plan.scenes]
    for sid in ids:
        if not SCENE_ID.fullmatch(sid):
            raise PlanInvalid(f"scene id must be 1-40 letters, digits, _ or -: {sid!r}")
    if len(set(ids)) != len(ids):
        raise PlanInvalid("duplicate scene ids")
    known = set(ids)
    for ov in plan.overlays:
        if ov.scene not in known:
            raise PlanInvalid(f"overlay points to unknown scene: {ov.scene}")
        if _span_is_empty(ov.start_s, ov.end_s):
            raise PlanInvalid(f"overlay on scene {ov.scene}: end_s must be after start_s")
    for ed in plan.edits:
        for sid in ed.scenes:
            if sid not in known:
                raise PlanInvalid(f"edit points to unknown scene: {sid}")
        if _span_is_empty(ed.start_s, ed.end_s):
            raise PlanInvalid(f"{ed.op} edit: end_s must be after start_s")
    for scene in plan.scenes:
        if not scene.duration_s > 0:
            raise PlanInvalid(f"scene {scene.id}: duration_s must be above 0")
        if len(scene.keyframes) > MAX_KEYFRAMES:
            raise PlanInvalid(f"scene {scene.id}: more than {MAX_KEYFRAMES} keyframes")
        if not scene.steps and not scene.keyframes:
            raise PlanInvalid(f"scene {scene.id}: no steps and no keyframes")
        if scene.line:
            try:
                catalog.get(VOICE_TOOL)
            except ToolRefused as exc:
                raise PlanInvalid(f"scene {scene.id}: it has a line but there is no voice: {exc}") from exc
        _check_clip_covers_scene(scene)
        for i, step in enumerate(scene.steps):
            try:
                tool = catalog.get(step.tool)
            except ToolRefused as exc:
                raise PlanInvalid(f"scene {scene.id}: {exc}") from exc
            if step.tool == KEYFRAME_TOOL or tool.provider != "fal":
                raise PlanInvalid(f"scene {scene.id}: {step.tool} cannot run as a step")
            if not step.inputs:
                raise PlanInvalid(f"scene {scene.id}: step {step.tool} has no inputs")
            _check_step_inputs(step, tool, scene)
            for value in step.args.values():
                if isinstance(value, str):
                    _check_placeholders(value, scene, i, has_reference, has_sound_guide)
    try:
        validate_structure(plan)
    except MontageError as exc:
        raise PlanInvalid(str(exc)) from exc


def step_duration(step: Step) -> float | None:
    """The step's numeric duration input in seconds; None when it has no usable one."""
    value = step.args.get("duration")
    if value is None or isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if 0 < seconds < math.inf else None


def _check_clip_covers_scene(scene) -> None:
    """A scene longer than its clip would only hold the last frame; a shorter one just pays for the whole clip."""
    seconds = step_duration(scene.steps[-1]) if scene.steps else None
    if seconds is not None and scene.duration_s > seconds + CLIP_LENGTH_TOLERANCE_S:
        raise PlanInvalid(
            f"scene {scene.id}: duration_s {scene.duration_s:g} is longer than its last step's duration {seconds:g}"
        )


def _check_step_inputs(step, tool: ToolEntry, scene) -> None:
    """A step the tool would bill differently from what is booked is refused before anything is paid for."""
    missing = [name for name in tool.required_inputs if name not in step.args]
    if missing:
        raise PlanInvalid(f"scene {scene.id}: step {step.tool} is missing required inputs: {', '.join(missing)}")
    if tool.allowed_durations and step.args.get("duration") not in tool.allowed_durations:
        raise PlanInvalid(
            f"scene {scene.id}: step {step.tool} needs duration as one of {', '.join(tool.allowed_durations)}"
        )


def _check_placeholders(value, scene, step_index, has_reference, has_sound_guide) -> None:
    for m in PLACEHOLDER.finditer(value):
        index, bare_keyframe, prev, voice, reference, guide = m.groups()
        if bare_keyframe or index is not None:
            if index is None or int(index) >= len(scene.keyframes):
                raise PlanInvalid(f"scene {scene.id}: keyframe placeholder out of range: {m.group(0)}")
        elif prev and step_index == 0:
            raise PlanInvalid(f"scene {scene.id}: $prev on the first step")
        elif voice and not scene.line:
            raise PlanInvalid(f"scene {scene.id}: $voice but the scene has no line")
        elif reference and not has_reference:
            raise PlanInvalid(f"scene {scene.id}: $reference but there is no reference video")
        elif guide and not has_sound_guide:
            raise PlanInvalid(f"scene {scene.id}: $sound_guide but there is no sound guide")
