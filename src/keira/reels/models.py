from typing import Literal

from pydantic import BaseModel, Field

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


class Step(BaseModel):
    tool: str
    # Values may hold placeholders: $keyframe:<i>, $prev, $voice, $reference, $sound_guide.
    inputs: dict[str, str | int | float | bool] = Field(default_factory=dict)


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
    output: str | None = None
    attempts: int = 0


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
    quality_notes: list[str] = Field(default_factory=list)
    error: str | None = None
