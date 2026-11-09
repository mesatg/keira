"""Runs one reel from request to finished MP4.

State is written after every step, and the per-video budget is checked before every paid call.
A step whose record is done is never run again, so run() can be called again on the same reel.
A fal request that was already sent is fetched by its request id, never paid for a second time.
"""

import logging
import math
import os
import re
import secrets
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from pathlib import Path
from typing import TypeVar

from keira.budget import BudgetGuard, spent_for
from keira.character import Character, Scene
from keira.config import (
    ENDPOINTS,
    PRICES_USD,
    REEL_CAP_USD,
    REEL_PLAN_EST_USD,
    REEL_QA_EST_USD,
    REEL_RESERVE_USD,
    REEL_SCENE_ATTEMPTS,
)
from keira.fal_gateway import GatewayError, GatewayUnknownOutcome, NsfwRefused
from keira.lora import LoraInfo
from keira.reels.catalog import KEYFRAME_TOOL, PLACEHOLDER, VOICE_TOOL, Catalog, ToolRefused, validate_plan
from keira.reels.models import PlannedScene, ReelPlan, ReelRequest, ReelState, Step, StepRecord, ToolEntry
from keira.reels.montage import STILL_SUFFIXES, media_seconds, run_montage, trim_media
from keira.reels.planner import step_seconds, write_plan
from keira.reels.quality import SceneVerdict, check_final, check_keyframe, check_scene
from keira.reels.voice import VoiceError
from keira.render import render
from keira.schedule import LA
from keira.trends.models import TrendIdea
from keira.weather import la_forecast

log = logging.getLogger(__name__)
T = TypeVar("T")

_REEL_ID = re.compile(r"r\d{8}-[0-9a-f]{6}")
_OUTPUTS = (("video", ".mp4"), ("image", ".png"), ("audio", ".mp3"))
_QUERY = re.compile(r"\?[^\s'\"]*")
KEYFRAME_SIZE = "portrait_16_9"
KEYFRAME_USD = PRICES_USD["lora_render"]
STEP_TRIES = 3  # per tool: the first try and at most 2 retries
AVOID_MAX_CHARS = 200
REDO_NOTE_MAX_CHARS = 300
UNFINISHED = ("queued", "planning", "producing", "montage", "checking")
MAX_BOOT_ATTEMPTS = 2  # a reel that keeps taking the app down is run at most this many times by a restart


class BudgetStop(Exception):
    """The next paid call would pass the video's cap or the month's limit."""


class RefusedByBudget(Exception):
    """The month has less left than this video's cap, so the reel is not started."""


class _ReelFailed(Exception):
    pass


class _ResultNotSaved(Exception):
    """A paid call succeeded but its output did not reach the disk. Not a GatewayError, so render() cannot relabel it."""


class _SceneRejected(Exception):
    """The scene check failed and the scene still has attempts left."""

    def __init__(self, verdict: SceneVerdict):
        super().__init__(_issues(verdict))
        self.verdict = verdict


def _today() -> date:
    return datetime.now(LA).date()


def _reel_dir(data_dir: Path, reel_id: str) -> Path:
    return Path(data_dir) / "reels" / reel_id


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def save_state(data_dir: Path, state: ReelState) -> None:
    _write_atomic(_reel_dir(data_dir, state.id) / "state.json", state.model_dump_json(indent=2))


def load_state(data_dir: Path, reel_id: str) -> ReelState | None:
    if not _REEL_ID.fullmatch(reel_id):
        return None
    path = _reel_dir(data_dir, reel_id) / "state.json"
    if not path.exists():
        return None
    return ReelState.model_validate_json(path.read_text(encoding="utf-8"))


def _result_output(result: dict) -> tuple[str, str]:
    """The URL of a tool's output and the file suffix to save it under."""
    flags = result.get("has_nsfw_concepts")
    if flags and flags[0]:
        raise NsfwRefused("nsfw")
    for field, suffix in _OUTPUTS:
        try:
            value = result["images"][0] if field == "image" else result[field]
            return value["url"], suffix
        except (KeyError, IndexError, TypeError):
            continue
    raise GatewayError(f"no output url in the result (fields: {sorted(result)})")


def _issues(verdict) -> str:
    return "; ".join(verdict.issues) or "no issue given"


def _awaiting_result(record: StepRecord) -> bool:
    """A request of this step was sent and its result never reached the disk: the money is already committed."""
    return record.status == "submitted" and record.request_id is not None and record.output is None


def _placeholders(step: Step) -> set[str]:
    return {m.group(0) for value in step.args.values() if isinstance(value, str) for m in PLACEHOLDER.finditer(value)}


def _reference_limit(tool: ToolEntry, args: dict) -> float:
    """The longest reference this tool takes for these inputs, from the catalog's "input=value" limits."""
    limits = (
        limit for key, limit in tool.reference_limits.items()
        if str(args.get(key.partition("=")[0])) == key.partition("=")[2]
    )
    return min(limits, default=math.inf)


def _prompt_text(text: str) -> str:
    """Free text made safe to append to a prompt: one line, and no $ that could read as a placeholder."""
    return " ".join(text.replace("$", "").split())


class _KeyframeGateway:
    """Lets render() stay as it is while its paid call is booked as a reel keyframe and can be resumed."""

    def __init__(self, fal, extra: dict, on_submit: Callable[[str], None], paid: Callable[..., dict]):
        self._fal = fal
        self._extra = extra
        self._on_submit = on_submit
        self._paid = paid

    def run(self, kind: str, arguments: dict) -> dict:
        endpoint, usd = ENDPOINTS[kind], PRICES_USD[kind]
        return self._paid(
            lambda: self._fal.run_priced(
                "reels_keyframe", endpoint, arguments, usd, extra=self._extra, on_submit=self._on_submit
            ),
            lambda request_id: self._fal.resume_priced("reels_keyframe", endpoint, request_id, usd, extra=self._extra),
        )

    def download(self, url: str, dest: Path) -> Path:
        try:
            return self._fal.download(url, dest)
        except (GatewayError, OSError) as exc:
            raise _ResultNotSaved(str(exc)) from exc


class _GatedPlanClaude:
    """Runs a budget check before each planning call, so a retry inside write_plan is gated too."""

    def __init__(self, claude, before_call: Callable[[], None]):
        self._claude = claude
        self._before_call = before_call

    def parse(self, kind: str, **kwargs):
        self._before_call()
        return self._claude.parse(kind, **kwargs)


@dataclass
class _Parts:
    """What one scene's tool steps can point at."""

    number: int
    scene: PlannedScene
    keyframes: list[Path]
    voice: Path | None = None


class ReelRunner:
    def __init__(
        self,
        data_dir: Path,
        fal,
        claude,
        voice,
        guard: BudgetGuard,
        lora: LoraInfo,
        character: Character,
        reference: Path,
        load_idea: Callable[[str, str], tuple[TrendIdea | None, list[Path]]],
        *,
        voice_ready: bool = True,
    ):
        self.data_dir = Path(data_dir)
        self.fal = fal
        self.claude = claude
        self.voice = voice
        self.guard = guard
        self.lora = lora
        self.character = character
        self.reference = Path(reference)
        self.load_idea = load_idea
        self.voice_ready = voice_ready

    def start(self, request: ReelRequest, *, cap_usd: float = REEL_CAP_USD) -> ReelState:
        today = _today()
        remaining = self.guard.monthly_limit - self.guard.month_spend(today)
        if remaining < cap_usd:
            raise RefusedByBudget(f"${remaining:.2f} left this month, below the ${cap_usd:.2f} cap of this reel")
        state = ReelState(
            id=f"r{today:%Y%m%d}-{secrets.token_hex(3)}", status="queued", cap_usd=cap_usd, request=request
        )
        save_state(self.data_dir, state)
        return state

    def run(self, reel_id: str) -> ReelState:
        state = load_state(self.data_dir, reel_id)
        if state is None:
            raise ValueError(f"unknown reel: {reel_id}")
        if state.status == "done":
            return state
        state.error = None
        try:
            self._produce(state)
        except BudgetStop as exc:
            state.status = "needs_budget"
            state.error = str(exc)
        except Exception as exc:  # the job boundary: whatever went wrong must end up in the saved state
            state.status = "failed"
            state.error = str(exc) or type(exc).__name__
        save_state(self.data_dir, state)
        return state

    def resume_unfinished(self) -> list[str]:
        """Runs every reel a restart interrupted; a reel stopped for money or by a failure waits for the owner."""
        if os.environ.get("KEIRA_DISABLE_REEL_RESUME") == "1":
            return []
        resumed = []
        for path in sorted((self.data_dir / "reels").glob("*/state.json")):
            reel_id = path.parent.name
            try:
                state = load_state(self.data_dir, reel_id)
            except (ValueError, OSError) as exc:
                log.warning("skipping reel %s, its state cannot be read: %s", reel_id, type(exc).__name__)
                continue
            if state is None or state.status not in UNFINISHED:
                continue
            if state.boot_attempts >= MAX_BOOT_ATTEMPTS:
                state.status = "failed"
                state.error = f"{state.boot_attempts} restarts did not finish this reel, resume or redo it by hand"
                save_state(self.data_dir, state)
                continue
            state.boot_attempts += 1
            save_state(self.data_dir, state)  # before the run: if the run takes the app down, this restart still counts
            self.run(reel_id)
            resumed.append(reel_id)
        return resumed

    def check_resume(self, reel_id: str, *, cap_usd: float) -> None:
        """Raises KeyError or ValueError when this reel cannot continue under this cap; changes nothing."""
        state = self._stored(reel_id)
        if state.status not in ("needs_budget", "failed"):
            raise ValueError(f"reel {reel_id} is {state.status}, only a stopped reel can be resumed")
        if not math.isfinite(cap_usd):
            raise ValueError(f"the cap must be a finite amount, got {cap_usd}")
        spent = spent_for(self.guard.ledger_path, reel_id)
        if cap_usd <= spent:
            raise ValueError(f"a cap of ${cap_usd:.2f} is not above the ${spent:.2f} already spent")

    def resume(self, reel_id: str, *, cap_usd: float) -> ReelState:
        """Continues a stopped reel under a new cap."""
        self.check_resume(reel_id, cap_usd=cap_usd)
        state = self._stored(reel_id)
        state.cap_usd = cap_usd
        save_state(self.data_dir, state)
        return self.run(reel_id)

    def redo(self, reel_id: str, scenes: list[str], note: str | None, *, rekey: bool = False) -> ReelState:
        """Prepares a finished reel for another pass; the caller runs it.

        With no scenes only the montage and the final check run again. Named scenes get new clips from the voice and
        keyframes they have; with rekey, and always for a stills-only scene, they get new keyframes as well.
        """
        state = self._stored(reel_id)
        if state.status not in ("done", "failed"):
            raise ValueError(f"reel {reel_id} is {state.status}, only a done or failed reel can be redone")
        plan = self._saved_plan(state)
        if plan is None:
            raise ValueError(f"reel {reel_id} has no plan to redo")
        unknown = sorted(set(scenes) - {scene.id for scene in plan.scenes})
        if unknown:
            raise ValueError(f"unknown scenes: {', '.join(unknown)}")
        unfinished = [scene.id for scene in plan.scenes if not self._is_done(state, f"{scene.id}/qa")]
        if not scenes and unfinished:  # the run would go on to pay for them, and this redo promises only a montage
            raise ValueError(f"scenes not finished, name them or resume the reel: {', '.join(unfinished)}")
        rekeyed = {scene.id for scene in plan.scenes if scene.id in scenes and (rekey or not scene.steps)}
        if note:
            self._add_to_prompts(state, plan, scenes, rekeyed, _prompt_text(note)[:REDO_NOTE_MAX_CHARS])
            state.quality_notes.append(note)
        for scene_id in scenes:
            self._reset_scene(state, scene_id, keyframes=scene_id in rekeyed)
            state.scene_attempts.pop(scene_id, None)
        state.steps.pop("montage", None)
        state.steps.pop("final_qa", None)
        state.status = "queued"
        state.error = None
        save_state(self.data_dir, state)
        return state

    # The flow

    def _produce(self, state: ReelState) -> None:
        catalog = Catalog(state.request.extra_tools, voice_ready=self.voice_ready)
        self._check_inputs(state.request, catalog)
        plan = self._plan(state, catalog)
        validate_plan(
            plan, catalog, has_reference=bool(state.request.reference_video),
            has_sound_guide=bool(state.request.sound_guide),
        )
        self._set_status(state, "producing")
        # All keyframes come first: a keyframe that cannot pass must stop the reel before any video is paid for.
        parts = [
            _Parts(n, scene, [self._keyframe(state, n, scene, i, kf) for i, kf in enumerate(scene.keyframes)])
            for n, scene in enumerate(plan.scenes)
        ]
        clips: dict[str, Path] = {}
        voices: dict[str, Path] = {}
        for part in parts:
            if part.scene.line:
                part.voice = voices[part.scene.id] = self._voice(state, part, catalog)
            clips[part.scene.id] = self._checked_clip(state, plan, part, catalog)
        video = self._montage(state, plan, clips, voices)
        self._final_check(state, plan, video)
        state.status = "done"

    def _check_inputs(self, request: ReelRequest, catalog: Catalog) -> None:
        for tool in request.extra_tools:
            catalog.get(tool.name)
        catalog.get(KEYFRAME_TOOL)
        for value in (request.reference_video, request.sound_guide):
            if value and not value.startswith("https://"):
                self._reference_file(value)
        if not self.reference.is_file():
            raise _ReelFailed(f"reference photo not found: {self.reference}")

    def _reference_file(self, name: str) -> Path:
        path = self.data_dir / "reels" / "references" / name
        if Path(name).name != name or "\\" in name or not path.is_file():
            raise _ReelFailed(f"reference file not found under reels/references: {name}")
        return path

    def _resolve_idea(self, request: ReelRequest) -> tuple[TrendIdea | None, list[Path]]:
        idea, frames = None, []
        if request.idea_id:
            if not request.week:
                raise _ReelFailed(f"idea {request.idea_id} was requested without a week")
            idea, frames = self.load_idea(request.week, request.idea_id)
            if idea is None:
                raise _ReelFailed(f"idea not found: {request.week}/{request.idea_id}")
            if idea.analysis is None:
                raise _ReelFailed(f"idea has no analysis yet: {request.week}/{request.idea_id}")
        if idea is None and not (request.brief or "").strip():
            raise _ReelFailed("a reel needs an analysed trend idea or a brief")
        return idea, frames

    # Shared helpers

    def _stored(self, reel_id: str) -> ReelState:
        state = load_state(self.data_dir, reel_id)
        if state is None:
            raise KeyError(reel_id)
        return state

    def _dir(self, state: ReelState) -> Path:
        return _reel_dir(self.data_dir, state.id)

    def _set_status(self, state: ReelState, status: str) -> None:
        state.status = status
        save_state(self.data_dir, state)

    def _gate(self, state: ReelState, next_cost: float, kind: str) -> None:
        spent = spent_for(self.guard.ledger_path, state.id)
        if spent + next_cost + REEL_RESERVE_USD > state.cap_usd:
            raise BudgetStop(
                f"spent ${spent:.2f}, next {kind} ${next_cost:.2f} and reserve ${REEL_RESERVE_USD:.2f} "
                f"would pass the ${state.cap_usd:.2f} cap"
            )
        if not self.guard.can_spend(_today(), next_cost, kind):
            raise BudgetStop(f"next {kind} ${next_cost:.2f} is refused by the monthly budget")

    def _is_done(self, state: ReelState, key: str) -> bool:
        record = state.steps.get(key)
        return record is not None and record.status == "done"

    def _done(self, state: ReelState, key: str) -> Path | None:
        """The saved output of a finished step, None while the step still has to run."""
        if not self._is_done(state, key):
            return None
        return self._dir(state) / state.steps[key].output

    @contextmanager
    def _step(self, state: ReelState, key: str) -> Iterator[StepRecord]:
        record = state.steps.setdefault(key, StepRecord(key=key, status="pending"))
        try:
            yield record
        except (BudgetStop, _SceneRejected):
            raise
        except (GatewayUnknownOutcome, _ResultNotSaved) as exc:
            # Possibly paid: the record stays submitted so its request id can be fetched instead of paid for again.
            raise _ReelFailed(f"{key}: {str(exc) or type(exc).__name__}") from exc
        except Exception as exc:
            # An error of our own, not of the job, must not turn a request already sent into a new payment.
            if isinstance(exc, (GatewayError, VoiceError)) or not _awaiting_result(record):
                record.status = "failed"
            raise _ReelFailed(f"{key}: {str(exc) or type(exc).__name__}") from exc
        record.status = "done"
        save_state(self.data_dir, state)

    def _set_output(self, state: ReelState, record: StepRecord, path: Path) -> None:
        record.output = path.relative_to(self._dir(state)).as_posix()

    def _on_submit(self, state: ReelState, record: StepRecord) -> Callable[[str], None]:
        def mark(request_id: str) -> None:
            record.status = "submitted"
            record.request_id = request_id
            save_state(self.data_dir, state)

        return mark

    def _retrying(self, state: ReelState, record: StepRecord, attempts: Sequence[Callable[[], T]]) -> T:
        """Goes through the attempts until one works; only a definite technical failure moves on to the next."""
        for attempt in attempts[:-1]:
            try:
                return attempt()
            except (GatewayUnknownOutcome, NsfwRefused):  # possibly paid, or paid and refused: not a technical failure
                raise
            except (GatewayError, VoiceError):
                record.status = "failed"
                save_state(self.data_dir, state)
        return attempts[-1]()

    def _paid_result(
        self, state: ReelState, record: StepRecord, run: Callable[[], dict], fetch: Callable[[str], dict]
    ) -> dict:
        """The result of a paid fal call: a request that was already sent is fetched, otherwise a new one is run."""
        if _awaiting_result(record):
            return fetch(record.request_id)
        try:
            return run()
        except GatewayUnknownOutcome as exc:
            if exc.request_id is None:
                raise
            record.status = "submitted"
            record.request_id = exc.request_id
            save_state(self.data_dir, state)
            return fetch(exc.request_id)

    def _require_pass(self, state: ReelState, key: str, verdict: SceneVerdict) -> None:
        if not verdict.passed:
            state.quality_notes.append(f"{key}: {_issues(verdict)}")
            raise _ReelFailed(f"failed the check: {_issues(verdict)}")

    # The steps

    def _plan(self, state: ReelState, catalog: Catalog) -> ReelPlan:
        key = "plan"
        saved = self._saved_plan(state)
        if saved is not None:
            return saved
        idea, frames = self._resolve_idea(state.request)
        self._set_status(state, "planning")
        with self._step(state, key) as record:
            def before_call() -> None:
                self._gate(state, REEL_PLAN_EST_USD, "reels_plan")
                record.attempts += 1

            plan = write_plan(
                state.request, idea=idea, frames=frames, catalog=catalog,
                claude=_GatedPlanClaude(self.claude, before_call), reel_id=state.id,
                weather_text=la_forecast(_today()),
            )
            self._set_output(state, record, self._write_plan(state, plan))
        return plan

    def _saved_plan(self, state: ReelState) -> ReelPlan | None:
        path = self._done(state, "plan")
        return None if path is None else ReelPlan.model_validate_json(path.read_text(encoding="utf-8"))

    def _write_plan(self, state: ReelState, plan: ReelPlan) -> Path:
        target = self._dir(state) / "plan.json"
        _write_atomic(target, plan.model_dump_json(indent=2))
        return target

    def _keyframe(self, state: ReelState, number: int, scene: PlannedScene, index: int, keyframe: Scene) -> Path:
        key = f"{scene.id}/keyframe/{index}"
        done = self._done(state, key)
        if done is not None:
            return done
        dest = self._dir(state) / "keyframes" / f"{number}_{index}.png"
        with self._step(state, key) as record:
            while True:
                if record.output is None:  # an earlier stop may have left a paid render still to be checked
                    self._render_keyframe(state, key, record, keyframe, dest)
                self._gate(state, REEL_QA_EST_USD, "reels_qa")
                verdict = check_keyframe(self.claude, self.reference, dest, keyframe, reel_id=state.id)
                if verdict.passed:
                    return dest
                state.quality_notes.append(f"{key}: {_issues(verdict)}")
                record.output = None
                save_state(self.data_dir, state)

    def _render_keyframe(self, state: ReelState, key: str, record: StepRecord, keyframe: Scene, dest: Path) -> None:
        gateway = _KeyframeGateway(
            self.fal, {"reel_id": state.id, "step": key}, self._on_submit(state, record),
            partial(self._paid_result, state, record),
        )

        def attempt() -> None:
            if not _awaiting_result(record):
                if record.attempts >= REEL_SCENE_ATTEMPTS:
                    raise _ReelFailed(f"failed the check {record.attempts} times")
                self._gate(state, KEYFRAME_USD, "reels_keyframe")
            render(gateway, self.character, self.lora, keyframe, dest, image_size=KEYFRAME_SIZE)

        self._retrying(state, record, [attempt] * STEP_TRIES)
        record.attempts += 1  # counts images that reached the check, so a technical failure uses up none of them
        record.status = "pending"  # paid and on disk, not yet checked
        self._set_output(state, record, dest)
        save_state(self.data_dir, state)

    def _voice(self, state: ReelState, part: _Parts, catalog: Catalog) -> Path:
        key = f"{part.scene.id}/voice"
        done = self._done(state, key)
        if done is not None:
            return done
        line = part.scene.line
        with self._step(state, key) as record:
            cost = catalog.cost(VOICE_TOOL, chars=len(line))
            dest = self._dir(state) / "voice" / f"{part.number}.mp3"

            def attempt() -> None:
                self._gate(state, cost, "reels_voice")
                record.attempts += 1
                self.voice.speak(line, dest, usd=cost, extra={"reel_id": state.id, "step": key})

            self._retrying(state, record, [attempt] * STEP_TRIES)
            self._set_output(state, record, dest)
        return dest

    def _checked_clip(self, state: ReelState, plan: ReelPlan, part: _Parts, catalog: Catalog) -> Path:
        """The scene's clip once it has passed its check, regenerating its tool steps while attempts are left."""
        scene = part.scene
        key = f"{scene.id}/qa"
        if not self._is_done(state, key) and state.scene_attempts.get(scene.id, 0) >= REEL_SCENE_ATTEMPTS:
            raise _ReelFailed(f"{key}: all {REEL_SCENE_ATTEMPTS} attempts failed the check, redo the scene")
        while True:
            clip = self._scene_clip(state, part, catalog)
            try:
                self._scene_check(state, scene, clip)
                return clip
            except _SceneRejected as rejected:
                state.scene_avoid.pop(scene.id, None)
                if rejected.verdict.issues:
                    state.scene_avoid[scene.id] = _prompt_text(
                        f"avoid: {'; '.join(rejected.verdict.issues)}"
                    )[:AVOID_MAX_CHARS]
                self._reset_scene(state, scene.id)
                save_state(self.data_dir, state)

    def _add_to_prompts(
        self, state: ReelState, plan: ReelPlan, scene_ids: list[str], rekeyed: set[str], suffix: str
    ) -> None:
        for scene in plan.scenes:
            if scene.id not in scene_ids:
                continue
            if scene.id in rekeyed:
                for keyframe in scene.keyframes:
                    keyframe.setting = f"{keyframe.setting}; creator note: {suffix}"
            for step in scene.steps:
                for item in step.inputs:
                    if item.name == "prompt" and isinstance(item.value, str):
                        item.value = f"{item.value} {suffix}"
        self._write_plan(state, plan)

    def _reset_scene(self, state: ReelState, scene_id: str, *, keyframes: bool = False) -> None:
        """Forgets a scene's tool steps and its check, and its keyframes when asked; its voice stays."""
        kinds = ("step", "keyframe") if keyframes else ("step",)
        prefixes = tuple(f"{scene_id}/{kind}/" for kind in kinds)
        for key in list(state.steps):
            if key.startswith(prefixes) or key == f"{scene_id}/qa":
                del state.steps[key]

    def _scene_clip(self, state: ReelState, part: _Parts, catalog: Catalog) -> Path:
        if not part.scene.steps:
            return part.keyframes[0]
        previous = None
        for index, step in enumerate(part.scene.steps):
            previous = self._tool_step(state, part, index, step, catalog, previous)
        return previous

    def _tool_step(
        self, state: ReelState, part: _Parts, index: int, step: Step, catalog: Catalog, previous: Path | None
    ) -> Path:
        key = f"{part.scene.id}/step/{index}"
        done = self._done(state, key)
        if done is not None:
            return done
        scene = part.scene
        extra = {"reel_id": state.id, "step": key}
        with self._step(state, key) as record:
            def attempt(tool: ToolEntry) -> Path:
                if _awaiting_result(record) and record.booked_usd is not None:
                    # Already paid for: nothing may fail on its inputs now, or the request would be paid for again.
                    sources, cost = {}, record.booked_usd
                else:
                    sources = self._step_sources(state, part, index, step, tool)
                    seconds = self._billed_seconds(step, part, tool, previous, sources)
                    cost = catalog.cost(tool.name, seconds=seconds, chars=len(scene.line or ""))

                def run() -> dict:
                    self._gate(state, cost, "reels_video")
                    arguments = {
                        name: self._resolve(value, part, previous, sources) for name, value in step.args.items()
                    }
                    avoid = state.scene_avoid.get(scene.id)
                    if avoid and isinstance(arguments.get("prompt"), str):
                        arguments["prompt"] = f"{arguments['prompt']} {avoid}"
                    arguments.update(tool.fixed_inputs)
                    record.attempts += 1
                    record.tool = tool.name
                    record.booked_usd = cost
                    return self.fal.run_priced(
                        "reels_video", tool.endpoint, arguments, cost,
                        extra=extra, on_submit=self._on_submit(state, record),
                    )

                def fetch(request_id: str) -> dict:
                    return self.fal.resume_priced("reels_video", tool.endpoint, request_id, cost, extra=extra)

                url, suffix = _result_output(self._paid_result(state, record, run, fetch))
                dest = self._dir(state) / "clips" / f"{part.number}_step_{index}{suffix}"
                self._download(url, dest)
                self._set_output(state, record, dest)
                return dest

            tools = self._tools_to_try(record, step.tool, catalog)
            return self._retrying(state, record, [partial(attempt, t) for t in tools for _ in range(STEP_TRIES)])

    def _tools_to_try(self, record: StepRecord, name: str, catalog: Catalog) -> list[ToolEntry]:
        planned = catalog.get(name)
        if _awaiting_result(record) and record.tool not in (None, name):
            return [catalog.get(record.tool)]  # the request went to the fallback, so that is where it is fetched
        if not planned.fallback:
            return [planned]
        try:
            fallback = catalog.get(planned.fallback)
        except ToolRefused:
            return [planned]
        return [planned, fallback] if fallback.provider == "fal" and fallback.name != name else [planned]

    def _download(self, url: str, dest: Path) -> None:
        tmp = dest.with_name(dest.name + ".part")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            self.fal.download(url, tmp)
            tmp.replace(dest)
        except (GatewayError, OSError) as exc:
            raise _ResultNotSaved(str(exc)) from exc
        finally:
            tmp.unlink(missing_ok=True)

    def _step_sources(
        self, state: ReelState, part: _Parts, index: int, step: Step, tool: ToolEntry
    ) -> dict[str, Path]:
        """The owner's reference and sound guide of this step, cut to the scene so a tool cannot bill for more."""
        used = _placeholders(step)
        wanted = (
            ("reference", state.request.reference_video, ".mp4"),
            ("sound_guide", state.request.sound_guide, ".m4a"),
        )
        seconds = min(part.scene.duration_s, _reference_limit(tool, step.args))
        return {
            f"${name}": self._trimmed_source(state, f"{name}_{part.number}_{index}_{seconds:g}s{suffix}", value, seconds)
            for name, value, suffix in wanted
            if f"${name}" in used
        }

    def _trimmed_source(self, state: ReelState, file_name: str, value: str, seconds: float) -> Path:
        target = self._dir(state) / "work" / file_name
        if target.is_file():  # a retry or a restart reuses the cut, so the booked length stays the same
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        if not value.startswith("https://"):
            return trim_media(self._reference_file(value), target, seconds)
        original = target.with_name(target.name + ".download")
        try:
            try:
                self.fal.download(value, original)
            except GatewayError as exc:  # its text quotes the URL, and a signed URL's query must not reach the state
                raise GatewayError(f"reference download failed: {_QUERY.sub('', str(exc))}") from None
            return trim_media(original, target, seconds)
        finally:
            original.unlink(missing_ok=True)

    def _billed_seconds(
        self, step: Step, part: _Parts, tool: ToolEntry, previous: Path | None, sources: dict[str, Path]
    ) -> float:
        """What the tool will bill for. One without a duration input bills by its longest input, so that is booked."""
        planned = step_seconds(step, part.scene)
        if tool.unit != "per_second" or tool.allowed_durations:
            return planned
        used = _placeholders(step)
        media = list(sources.values())
        if "$voice" in used:
            media.append(part.voice)
        if "$prev" in used and previous.suffix.lower() not in STILL_SUFFIXES:
            media.append(previous)
        return max([part.scene.duration_s, planned, *(media_seconds(path) for path in media)])

    def _resolve(self, value, part: _Parts, previous: Path | None, sources: dict[str, Path]):
        if not isinstance(value, str):
            return value

        def url_for(match: re.Match) -> str:
            index, _, prev, voice, reference, guide = match.groups()
            if index is not None:
                return self.fal.upload(part.keyframes[int(index)])
            if prev:
                return self.fal.upload(previous)
            if voice:
                return self.fal.upload(part.voice)
            return self.fal.upload(sources["$reference" if reference else "$sound_guide"])

        return PLACEHOLDER.sub(url_for, value)

    def _scene_check(self, state: ReelState, scene: PlannedScene, clip: Path) -> None:
        key = f"{scene.id}/qa"
        if self._is_done(state, key):
            return
        with self._step(state, key) as record:
            if scene.steps:  # a stills-only scene is passed without a paid call
                self._gate(state, REEL_QA_EST_USD, "reels_qa")
            record.attempts += 1
            verdict = check_scene(self.claude, self.reference, clip, scene, self._dir(state) / "work", reel_id=state.id)
            if not verdict.passed:
                state.quality_notes.append(f"{key}: {_issues(verdict)}")
                state.scene_attempts[scene.id] = state.scene_attempts.get(scene.id, 0) + 1
                if scene.steps and state.scene_attempts[scene.id] < REEL_SCENE_ATTEMPTS:
                    raise _SceneRejected(verdict)
                raise _ReelFailed(f"failed the check: {_issues(verdict)}")

    def _montage(self, state: ReelState, plan: ReelPlan, clips: dict[str, Path], voices: dict[str, Path]) -> Path:
        key = "montage"
        done = self._done(state, key)
        if done is not None:
            return done
        self._set_status(state, "montage")
        out = self._dir(state) / "final.mp4"
        with self._step(state, key) as record:
            record.attempts += 1
            run_montage(plan, clips, voices, self._dir(state) / "work", out)
            self._set_output(state, record, out)
        return out

    def _final_check(self, state: ReelState, plan: ReelPlan, video: Path) -> None:
        if self._is_done(state, "final_qa"):
            return
        self._set_status(state, "checking")
        with self._step(state, "final_qa") as record:
            self._gate(state, REEL_QA_EST_USD, "reels_qa")
            record.attempts += 1
            verdict = check_final(self.claude, self.reference, video, plan, self._dir(state) / "work", reel_id=state.id)
            self._require_pass(state, "final_qa", verdict)
