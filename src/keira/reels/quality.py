import re
import subprocess
from datetime import time
from pathlib import Path

from pydantic import BaseModel

from keira.character import Scene
from keira.claude_gateway import ClaudeGateway
from keira.config import REEL_MAX_SECONDS
from keira.content import PlannedItem, QAResult
from keira.qa import _image_block, check_image
from keira.reels.models import PlannedScene, ReelPlan
from keira.reels.montage import MontageError, probe
from keira.trends.media import MediaError, extract_frames

STILL_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
SCENE_FRAMES = 5
FINAL_FRAMES = 8
LENGTH_TOLERANCE_S = 5  # a spoken line may extend a scene
BLACKDETECT_TIMEOUT_S = 120

SCENE_SYSTEM = """You are the quality-control reviewer for short video clips of Keira, a virtual Instagram creator.
You receive the REFERENCE photo of Keira first, then evenly spaced frames of one generated clip, in order.
Report through the structured fields: passed (true only when everything is fine) and issues (short English phrases).

Check each of these:
1. Same person: Keira keeps the same face, hair and slim build across all frames and matches the reference. Keira has a beauty mark on her left cheek; judge it when visible. Lighting, expression and outfit variation are fine. If the message says to skip the face check, ignore this point.
2. Hands and fingers: five fingers, natural joints, nothing fused, melted or extra; objects held the way a real hand holds them.
3. Warping or melted objects: faces, limbs, food, props or the background that bend, melt, morph or change shape between frames.
4. Lettering: caption-like text laid over the picture (a caption, title, subtitle or label floating in front of the scene like an edit overlay) is a failure (use the issue "text in clip"); overlays are added later. Text that belongs to the scene itself is fine: neon signs, shop and street signs, posters, background writing, even when not perfectly legible. A brand name or logo is still a failure (use the issue "brand visible").
5. Goal: the frames must fulfil the planned goal of the scene.

Judgement limit: frames cannot show motion quality (smoothness, speed, jitter). Never fail a clip on guessed motion; judge only what the frames show."""

FINAL_SYSTEM = """You are the final quality-control reviewer for a finished vertical Instagram Reel of Keira, a virtual creator.
You receive the REFERENCE photo of Keira first, then evenly spaced frames of the whole finished video, in order.
Report through the structured fields: passed (true only when everything is fine) and issues (short English phrases).

Check each of these:
1. The video matches the stated concept and tells it coherently from start to end.
2. Keira looks like the same person as the reference whenever her face is visible (beauty mark on her left cheek when visible).
3. Text overlays are readable: not cut off at the edges, not hidden behind the subject, enough contrast, not garbled. Stray caption-like lettering that is not one of our overlays is a failure (use the issue "garbled text"). Signs and other writing that belong to the scene are fine; a brand name or logo is a failure (use the issue "brand visible").
4. Hands and fingers are natural; no warped or melted objects.

Judgement limit: frames cannot show motion quality or audio. Never fail a video on guessed motion."""


class SceneVerdict(BaseModel):
    passed: bool
    issues: list[str]


class _ReelQaClaude:
    """Wraps a gateway so qa.check_image's calls are booked as reels_qa for one reel."""

    def __init__(self, claude: ClaudeGateway, reel_id: str):
        self._claude = claude
        self._reel_id = reel_id

    def parse(self, kind, *, system, content, schema, effort, extra=None):
        return self._claude.parse(
            "reels_qa", system=system, content=content, schema=schema, effort=effort,
            extra={"reel_id": self._reel_id},
        )


def check_keyframe(claude: ClaudeGateway, reference: Path, image: Path, scene: Scene, *, reel_id: str) -> QAResult:
    item = PlannedItem(id="reel", kind="story", la_time=time(12), scene=scene)
    return check_image(_ReelQaClaude(claude, reel_id), reference, image, item)  # type: ignore[arg-type]


def _failed(issue: str) -> SceneVerdict:
    return SceneVerdict(passed=False, issues=[issue])


def _ask(claude: ClaudeGateway, system: str, content: list[dict], reel_id: str) -> SceneVerdict:
    return claude.parse(
        "reels_qa", system=system, content=content, schema=SceneVerdict, effort="medium",
        extra={"reel_id": reel_id},
    )


def check_scene(
    claude: ClaudeGateway, reference: Path, clip: Path, planned: PlannedScene, workdir: Path, *,
    reel_id: str, run=subprocess.run,
) -> SceneVerdict:
    if clip.suffix.lower() in STILL_SUFFIXES:
        return SceneVerdict(passed=True, issues=[])  # stills-only scene: the keyframe was already checked
    try:
        frames = extract_frames(clip, workdir / f"{planned.id}_qa_frames", SCENE_FRAMES, run=run)
    except MediaError as exc:
        return _failed(f"could not extract frames from the clip: {exc}"[:300])
    face_visible = any(k.keira_visible for k in planned.keyframes)
    text = (
        f"Planned goal of this scene: {planned.goal}\n"
        f"The first image is the reference, the next {len(frames)} are frames of the clip in order.\n"
        + ("" if face_visible else "Keira is not visible in this scene: skip the face check.\n")
    )
    content = [_image_block(reference), *(_image_block(f) for f in frames), {"type": "text", "text": text}]
    return _ask(claude, SCENE_SYSTEM, content, reel_id)


def _black_stretches(video: Path, run) -> tuple[list[str], str | None]:
    argv = ["ffmpeg", "-nostdin", "-i", str(video), "-vf", "blackdetect=d=0.5:pix_th=0.10", "-an", "-f", "null", "-"]
    try:
        result = run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            timeout=BLACKDETECT_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"black-frame check unavailable: {exc}"[:300]
    if result.returncode != 0:
        return [], "black-frame check failed"
    return re.findall(r"black_duration:\s*([0-9.]+)", result.stderr or ""), None


def _technical_issues(video: Path, plan: ReelPlan, run) -> list[str]:
    try:
        facts = probe(video, run=run)
    except MontageError as exc:
        return [f"could not read the video: {exc}"[:300]]
    issues = []
    if (facts["width"], facts["height"]) != (1080, 1920):
        issues.append(f"video is {facts['width']}x{facts['height']}, expected 1080x1920")
    if abs(facts["fps"] - 30) > 0.5:
        issues.append(f"video is {facts['fps']:.1f} fps, expected 30 fps")
    if facts["duration"] <= 0:
        issues.append("video has no duration")
    elif facts["duration"] > REEL_MAX_SECONDS + LENGTH_TOLERANCE_S:
        issues.append(f"video is too long: {facts['duration']:.1f}s")
    if any(s.line for s in plan.scenes) and not facts["has_audio"]:
        issues.append("the plan has spoken lines but the video has no audio track")
    return issues


def check_final(
    claude: ClaudeGateway, reference: Path, video: Path, plan: ReelPlan, workdir: Path, *,
    reel_id: str, run=subprocess.run,
) -> SceneVerdict:
    issues = _technical_issues(video, plan, run)
    if issues:
        return SceneVerdict(passed=False, issues=issues)
    stretches, problem = _black_stretches(video, run)
    if problem:
        return _failed(problem)
    if stretches:
        return _failed(f"black stretch of {max(float(s) for s in stretches):.1f}s in the video")
    try:
        frames = extract_frames(video, workdir / "final_qa_frames", FINAL_FRAMES, run=run)
    except MediaError as exc:
        return _failed(f"could not extract frames from the video: {exc}"[:300])
    overlays = "\n".join(f"- scene {o.scene}, {o.position}: {o.text}" for o in plan.overlays) or "- none"
    text = (
        f"Concept of the reel: {plan.concept}\n"
        f"Planned text overlays:\n{overlays}\n"
        f"The first image is the reference, the next {len(frames)} are frames of the finished video in order."
    )
    content = [_image_block(reference), *(_image_block(f) for f in frames), {"type": "text", "text": text}]
    return _ask(claude, FINAL_SYSTEM, content, reel_id)
