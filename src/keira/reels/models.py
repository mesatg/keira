from typing import Literal

from pydantic import BaseModel, Field, field_validator

from keira.character import Scene


class ToolEntry(BaseModel):
    name: str
    endpoint: str
    provider: Literal["fal", "elevenlabs"]
    unit: Literal["per_call", "per_second", "per_1k_chars"]
    usd: float
    verified_on: str = ""
    input_note: str = ""
    fallback: str | None = None
    fixed_inputs: dict[str, str | int | float | bool] = Field(default_factory=dict)  # sent always, over the plan
    required_inputs: list[str] = Field(default_factory=list)
    allowed_durations: list[str] = Field(default_factory=list)  # set only on a tool that bills by a duration input
    # The longest reference video per "input=value" of the step, e.g. "character_orientation=image".
    reference_limits: dict[str, float] = Field(default_factory=dict)


class StepInput(BaseModel):
    name: str
    # May hold placeholders: $keyframe:<i>, $prev, $voice, $reference, $sound_guide.
    value: str | int | float | bool


class Step(BaseModel):
    tool: str
    # A list, not a dict: the structured-output schema turns a free-form dict into an object that must stay empty.
    inputs: list[StepInput] = Field(default_factory=list)

    @field_validator("inputs", mode="before")
    @classmethod
    def _inputs_from_dict(cls, value):
        if isinstance(value, dict):
            return [{"name": k, "value": v} for k, v in value.items()]
        return value

    @field_validator("inputs")
    @classmethod
    def _unique_names(cls, inputs: list[StepInput]) -> list[StepInput]:
        names = [i.name for i in inputs]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate input names: {names}")
        return inputs

    @property
    def args(self) -> dict[str, str | int | float | bool]:
        return {i.name: i.value for i in self.inputs}


class PlannedScene(BaseModel):
    id: str
    goal: str
    duration_s: float
    keyframes: list[Scene]
    steps: list[Step]
    line: str | None = None


class Sound(BaseModel):
    mode: Literal["none", "speech", "trend_sound"]
    name: str = ""
    start_s: float = 0
    align_note: str = ""


class Edit(BaseModel):
    op: Literal["trim", "speed", "reverse", "freeze", "split", "cut", "crossfade", "photo_sequence"]
    scenes: list[str]
    start_s: float | None = None
    end_s: float | None = None
    factor: float | None = None


class Overlay(BaseModel):
    text: str
    scene: str
    start_s: float
    end_s: float
    position: Literal["top", "center", "bottom"] = "bottom"


class ReelPlan(BaseModel):
    concept: str
    trend_mechanic: str
    sound: Sound
    scenes: list[PlannedScene]
    edits: list[Edit] = Field(default_factory=list)
    overlays: list[Overlay] = Field(default_factory=list)


class StepRecord(BaseModel):
    key: str
    status: Literal["pending", "submitted", "done", "failed"]
    request_id: str | None = None
    tool: str | None = None  # the catalog tool a fal request went to; a fallback may differ from the plan
    output: str | None = None
    attempts: int = 0
    booked_usd: float | None = None  # what the submitted request was booked at; a fetch reuses it


class ReelRequest(BaseModel):
    week: str | None = None
    idea_id: str | None = None
    brief: str | None = None
    note: str | None = None
    reference_video: str | None = None
    sound_guide: str | None = None
    extra_tools: list[ToolEntry] = Field(default_factory=list)


class ReelState(BaseModel):
    id: str
    status: Literal["queued", "planning", "producing", "montage", "checking", "done", "needs_budget", "failed"]
    cap_usd: float
    request: ReelRequest
    steps: dict[str, StepRecord] = Field(default_factory=dict)
    scene_attempts: dict[str, int] = Field(default_factory=dict)
    # Kept apart from plan.json so a new rejection replaces the last clause and the plan's own prompt stays untouched.
    scene_avoid: dict[str, str] = Field(default_factory=dict)
    quality_notes: list[str] = Field(default_factory=list)
    error: str | None = None
    boot_attempts: int = 0  # how many app starts have picked this reel up; it stops a crash loop from repeating forever
