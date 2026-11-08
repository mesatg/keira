import re

from keira.config import ENDPOINTS, PRICES_USD, REEL_MAX_SECONDS
from keira.reels.models import ReelPlan, ToolEntry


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
        input_note="Keira LoRA still image from a keyframe scene.",
    ),
    ToolEntry(name="kling_i2v", endpoint="", provider="fal", unit="per_second", usd=0.0,
              input_note="Image to video."),
    ToolEntry(name="motion_transfer", endpoint="", provider="fal", unit="per_second", usd=0.0,
              input_note="Transfer the motion of a reference video onto a keyframe."),
    ToolEntry(name="lipsync", endpoint="", provider="fal", unit="per_second", usd=0.0,
              input_note="Lip-sync a video to a voice track."),
    ToolEntry(name="elevenlabs_tts", endpoint="", provider="elevenlabs", unit="per_1k_chars", usd=0.0,
              input_note="Text to speech."),
]

_PLACEHOLDER = re.compile(r"\$(?:keyframe:(\d+)|(keyframe)\b|(prev)|(voice)|(reference)|(sound_guide))")


class Catalog:
    def __init__(self, extra: list[ToolEntry] | None = None):
        self._tools: dict[str, ToolEntry] = {t.name: t for t in BASE_TOOLS}
        for t in extra or []:
            self._tools[t.name] = t

    def get(self, name: str) -> ToolEntry:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolRefused(f"unknown tool: {name}")
        if not tool.verified_on:
            raise ToolRefused(f"tool not verified: {name}")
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
            if not t.verified_on:
                continue
            line = f"- {t.name} ({t.unit}, ${t.usd}) {t.input_note}".rstrip()
            if t.fallback:
                line += f" Fallback: {t.fallback}."
            lines.append(line)
        return "\n".join(lines)


def validate_plan(plan: ReelPlan, catalog: Catalog, *, has_reference: bool, has_sound_guide: bool) -> None:
    total = sum(s.duration_s for s in plan.scenes)
    if total > REEL_MAX_SECONDS:
        raise PlanInvalid(f"plan is {total}s, over the {REEL_MAX_SECONDS}s limit")
    ids = [s.id for s in plan.scenes]
    if len(set(ids)) != len(ids):
        raise PlanInvalid("duplicate scene ids")
    known = set(ids)
    for ov in plan.overlays:
        if ov.scene not in known:
            raise PlanInvalid(f"overlay points to unknown scene: {ov.scene}")
    for ed in plan.edits:
        for sid in ed.scenes:
            if sid not in known:
                raise PlanInvalid(f"edit points to unknown scene: {sid}")
    for scene in plan.scenes:
        for i, step in enumerate(scene.steps):
            try:
                catalog.get(step.tool)
            except ToolRefused as exc:
                raise PlanInvalid(f"scene {scene.id}: {exc}") from exc
            for value in step.inputs.values():
                if isinstance(value, str):
                    _check_placeholders(value, scene, i, has_reference, has_sound_guide)


def _check_placeholders(value, scene, step_index, has_reference, has_sound_guide) -> None:
    for m in _PLACEHOLDER.finditer(value):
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
