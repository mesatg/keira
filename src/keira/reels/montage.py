"""Free ffmpeg montage: scene clips, voice lines, declared edits and overlays into the final 1080x1920 reel.

The work is simple separate passes: one normalised intermediate per scene, one file per composite
(split, photo sequence, crossfade chain), then a concat of those into the output.
"""

import contextlib
import json
import math
import re
import subprocess
import textwrap
from collections.abc import Container
from dataclasses import dataclass, field
from pathlib import Path

from keira.compose import FONT_FILE, FONT_SIZE, renderable
from keira.config import REEL_MAX_SECONDS
from keira.reels.models import Overlay, PlannedScene, ReelPlan

WIDTH = 1080
HEIGHT = 1920
FPS = 30
SAMPLE_RATE = 44100
COMMAND_TIMEOUT_S = 300
PROBE_TIMEOUT_S = 60
STDERR_TAIL = 500

STILL_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
SCENE_OPS = {"trim", "speed", "reverse", "freeze"}
COMPOSITE_OPS = {"split", "photo_sequence"}
MULTI_SCENE_OPS = COMPOSITE_OPS | {"crossfade"}

SPEED_MIN = 0.25
SPEED_MAX = 4.0
VOICE_OVERRUN_S = 0.05
CROSSFADE_S = 0.5
PHOTO_HOLD_S = 0.4
REVERSE_MAX_S = 10.0  # ffmpeg's reverse keeps every frame in memory
LIP_SYNC_PLACEHOLDERS = ("$voice", "$sound_guide")
OVERLAY_WRAP_CHARS = 26
OVERLAY_MARGIN_TOP = 270  # clear of the Reels header
OVERLAY_MARGIN_BOTTOM = 380  # clear of the caption and buttons
OVERLAY_MARGIN_SPLIT = 40

AUDIO_FORMAT = f"aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo"
ENCODE = [
    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS),
    "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE), "-ac", "2",
]


class MontageError(RuntimeError):
    pass


@dataclass
class _Recipe:
    """A scene's own edits: the source window, then filters in declared order, and the resulting length."""

    start: float
    end: float
    length: float
    video: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Block:
    """One entry of the final timeline: a plain scene or a composite made of several."""

    kind: str  # "scene", "split" or "photo_sequence"
    scenes: tuple[str, ...]


@dataclass(frozen=True)
class _Layout:
    recipes: dict[str, _Recipe]
    blocks: list[_Block]
    links: set[int]  # block indexes crossfaded into the block after them


@dataclass(frozen=True)
class _Segment:
    path: Path
    duration: float


def _num(value: float) -> str:
    return f"{value:.3f}"


def _is_still(path: Path) -> bool:
    return path.suffix.lower() in STILL_SUFFIXES


def _part_path(out: Path) -> Path:
    return out.with_name(out.stem + ".part.mp4")  # keeps .mp4 so ffmpeg infers the container


def _filter_path(path: Path) -> str:
    """Escape a path for a filter option value: once for the option parser, once for the filtergraph parser."""
    option_level = re.sub(r"([\\':])", r"\\\1", path.as_posix())
    return re.sub(r"([\\'\[\],;])", r"\\\1", option_level)


def _recipe(scene: PlannedScene, plan: ReelPlan) -> _Recipe:
    edits = [e for e in plan.edits if e.op in SCENE_OPS and scene.id in e.scenes]
    trims = [e for e in edits if e.op == "trim"]
    if len(trims) > 1:
        raise MontageError(f"scene {scene.id} has more than one trim")
    start, end = 0.0, scene.duration_s
    if trims:
        start = trims[0].start_s if trims[0].start_s is not None else start
        end = trims[0].end_s if trims[0].end_s is not None else end
    if not 0 <= start < end <= scene.duration_s:
        raise MontageError(
            f"trim on scene {scene.id} needs 0 <= start_s < end_s <= {scene.duration_s}, got {start}..{end}"
        )

    recipe = _Recipe(start=start, end=end, length=end - start)
    buffered = recipe.length  # the seconds of frames so far; a freeze adds some that only the last trim removes
    for edit in edits:
        if edit.op == "speed":
            if edit.factor is None or not math.isfinite(edit.factor) or not SPEED_MIN <= edit.factor <= SPEED_MAX:
                raise MontageError(
                    f"speed on scene {scene.id} needs a factor from {SPEED_MIN} to {SPEED_MAX}, got {edit.factor}"
                )
            recipe.video += [f"setpts=PTS/{edit.factor:g}", f"fps={FPS}"]
            recipe.length /= edit.factor
            buffered /= edit.factor
        elif edit.op == "reverse":
            if buffered > REVERSE_MAX_S:
                raise MontageError(f"reverse on scene {scene.id} is over {REVERSE_MAX_S:g}s: {buffered:g}s")
            recipe.video.append("reverse")
        elif edit.op == "freeze":
            hold_from = edit.start_s if edit.start_s is not None else 0.0
            hold_to = min(edit.end_s, recipe.length) if edit.end_s is not None else recipe.length
            if not 0 <= hold_from < hold_to:
                raise MontageError(f"freeze on scene {scene.id} is outside the scene: {hold_from}..{hold_to}")
            buffered += hold_to - hold_from
            frames = max(1, round((hold_to - hold_from) * FPS))
            recipe.video += [
                f"loop=loop={frames}:size=1:start={round(hold_from * FPS)}",
                f"setpts=N/({FPS}*TB)",
            ]
    return recipe


def _require_clips(plan: ReelPlan, clips: dict[str, Path]) -> None:
    missing = [s.id for s in plan.scenes if s.id not in clips]
    if missing:
        raise MontageError(f"no clip for scenes: {missing}")


def _layout(plan: ReelPlan) -> _Layout:
    """Validate the plan's edits and work out the timeline; needs neither clips nor ffmpeg."""
    order = [s.id for s in plan.scenes]
    known = set(order)
    for edit in plan.edits:
        unknown = [sid for sid in edit.scenes if sid not in known]
        if unknown:
            raise MontageError(f"{edit.op} names scenes not in the plan: {unknown}")
        if edit.op in MULTI_SCENE_OPS and len(set(edit.scenes)) < 2:
            raise MontageError(f"{edit.op} needs at least two different scenes: {edit.scenes}")
    for overlay in plan.overlays:
        if overlay.scene not in known:
            raise MontageError(f"overlay names a scene not in the plan: {overlay.scene}")

    composite_of: dict[str, _Block] = {}
    for edit in plan.edits:
        if edit.op in COMPOSITE_OPS:
            block = _Block(edit.op, tuple(dict.fromkeys(edit.scenes)))
            for sid in block.scenes:
                if sid in composite_of:
                    raise MontageError(f"scene {sid} is in more than one split or photo_sequence")
                composite_of[sid] = block

    blocks: list[_Block] = []
    for sid in order:  # a composite takes the place of its earliest scene in the plan
        block = composite_of.get(sid, _Block("scene", (sid,)))
        if block not in blocks:
            blocks.append(block)

    index_of = {sid: i for i, block in enumerate(blocks) for sid in block.scenes}
    links: set[int] = set()
    for edit in plan.edits:
        if edit.op == "crossfade":
            for left, right in zip(edit.scenes, edit.scenes[1:]):
                if index_of[right] != index_of[left] + 1:
                    raise MontageError(f"crossfade needs adjacent scenes: {left}, {right}")
                links.add(index_of[left])

    return _Layout({s.id: _recipe(s, plan) for s in plan.scenes}, blocks, links)


def _scene_lengths(
    layout: _Layout, voiced: Container[str], voice_seconds: dict[str, float] | None = None
) -> dict[str, float]:
    lengths = {sid: recipe.length for sid, recipe in layout.recipes.items()}
    for sid, seconds in (voice_seconds or {}).items():
        if sid in lengths and seconds > lengths[sid] + VOICE_OVERRUN_S:  # a line is never cut: the scene waits for it
            lengths[sid] = seconds
    for block in layout.blocks:
        if block.kind == "split":
            longest = max(lengths[sid] for sid in block.scenes)
            lengths.update(dict.fromkeys(block.scenes, longest))
        elif block.kind == "photo_sequence":
            for sid in block.scenes:
                if sid not in voiced:  # a voiced photo stays up for its line
                    lengths[sid] = min(lengths[sid], PHOTO_HOLD_S)
    return lengths


def _block_seconds(block: _Block, lengths: dict[str, float]) -> float:
    members = [lengths[sid] for sid in block.scenes]
    return max(members) if block.kind == "split" else sum(members)


def _fade_seconds(left: float, right: float) -> float:
    # At most half of either side, so a segment crossfaded at both ends still fits.
    return min(CROSSFADE_S, left / 2, right / 2)


def _is_lip_synced(scene: PlannedScene) -> bool:
    values = (value for step in scene.steps for value in step.args.values() if isinstance(value, str))
    return any(placeholder in value for value in values for placeholder in LIP_SYNC_PLACEHOLDERS)


def _check_lip_sync_edits(plan: ReelPlan) -> None:
    """The mouth is timed to the audio from the clip's first frame, and the audio is never edited."""
    synced = {s.id for s in plan.scenes if _is_lip_synced(s)}
    for edit in plan.edits:
        moves_the_mouth = edit.op in ("speed", "reverse") or (edit.op == "trim" and (edit.start_s or 0) > 0)
        hit = sorted(synced.intersection(edit.scenes))
        if moves_the_mouth and hit:
            raise MontageError(f"{edit.op} would break the lip sync of scenes: {hit}")


def validate_structure(plan: ReelPlan) -> None:
    """Every check on the plan's edits that needs no clip, so a bad plan is refused before anything is paid for."""
    layout = _layout(plan)
    _check_lip_sync_edits(plan)
    lengths = _scene_lengths(layout, {s.id for s in plan.scenes if s.line})
    for overlay in plan.overlays:
        if overlay.start_s >= lengths[overlay.scene]:
            raise MontageError(
                f"overlay on scene {overlay.scene} starts at {overlay.start_s:g}s, "
                f"but the scene is {lengths[overlay.scene]:g}s after its edits"
            )
    seconds = [_block_seconds(block, lengths) for block in layout.blocks]
    total = sum(seconds) - sum(_fade_seconds(seconds[i], seconds[i + 1]) for i in layout.links)
    if total > REEL_MAX_SECONDS:
        raise MontageError(f"reel is {total:.1f}s after its edits, over the {REEL_MAX_SECONDS}s limit")


def _cell_height(count: int) -> int:
    return (HEIGHT // count) & ~1


def _split_bands(layout: _Layout) -> dict[str, tuple[int, int]]:
    """The part of the frame each split member keeps: its overlays have to land inside it."""
    bands: dict[str, tuple[int, int]] = {}
    for block in layout.blocks:
        if block.kind == "split":
            cell = _cell_height(len(block.scenes))
            top = (HEIGHT - cell) // 2
            bands.update(dict.fromkeys(block.scenes, (top, top + cell)))
    return bands


def _overlay_y(position: str, band: tuple[int, int] | None) -> str:
    if position == "center":
        return "(h-text_h)/2"
    if band is None:
        return str(OVERLAY_MARGIN_TOP) if position == "top" else f"h-text_h-{OVERLAY_MARGIN_BOTTOM}"
    top, bottom = band
    if position == "top":
        return str(top + OVERLAY_MARGIN_SPLIT)
    return f"h-text_h-{HEIGHT - bottom + OVERLAY_MARGIN_SPLIT}"


def _drawtext(overlay: Overlay, number: int, workdir: Path, band: tuple[int, int] | None) -> str | None:
    """Write the overlay's text to its own file; the text itself never enters the argv."""
    lines = textwrap.wrap(renderable(overlay.text), width=OVERLAY_WRAP_CHARS)
    if not lines:
        return None
    textfile = workdir / f"overlay_{number:03d}.txt"
    textfile.write_bytes("\n".join(lines).encode("utf-8"))
    options = [
        f"fontfile={_filter_path(FONT_FILE)}",
        f"textfile={_filter_path(textfile)}",
        "expansion=none",  # otherwise a % in the text is parsed as a format sequence
        f"fontsize={FONT_SIZE}",
        "fontcolor=white",
        "line_spacing=12",
        "box=1",
        "boxcolor=black@0.45",
        "boxborderw=16",
        "x=(w-text_w)/2",
        f"y={_overlay_y(overlay.position, band)}",
        f"enable='between(t,{_num(overlay.start_s)},{_num(overlay.end_s)})'",
    ]
    return "drawtext=" + ":".join(options)


def _ffmpeg(inputs: list[str], graph: str, maps: list[str], target: Path, *extra: str) -> list[str]:
    return [
        "ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
        *inputs, "-filter_complex", graph, *maps, *ENCODE, *extra, str(target),
    ]


def _scene_command(
    clip: Path,
    voice: Path | None,
    recipe: _Recipe,
    length: float,
    first_frame_only: bool,
    drawtexts: list[str],
    target: Path,
) -> list[str]:
    span = _num(length)
    if _is_still(clip):
        inputs = ["-loop", "1", "-framerate", str(FPS), "-t", _num(recipe.end), "-i", str(clip)]
    else:
        inputs = ["-i", str(clip)]

    # The upscale comes after the edits: reverse buffers every frame, so it has to see them at their source size.
    video = [
        f"fps={FPS}",
        f"tpad=stop_mode=clone:stop_duration={_num(recipe.end)}",  # a clip shorter than its window holds
        f"trim=start={_num(recipe.start)}:end={_num(recipe.end)}",
        "setpts=PTS-STARTPTS",
        *recipe.video,
        f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease",
        f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2",
        "setsar=1",
    ]
    if first_frame_only:
        video += ["trim=end_frame=1", "setpts=PTS-STARTPTS"]
    video += [
        f"tpad=stop_mode=clone:stop_duration={span}",
        f"trim=duration={span}",
        "setpts=PTS-STARTPTS",
        *drawtexts,
        "format=yuv420p",
    ]

    # The only sound in a reel is her own voice: anything a clip carries is dropped.
    if voice is not None:
        inputs += ["-i", str(voice)]
    else:
        inputs += ["-f", "lavfi", "-t", span, "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo"]
    audio = [AUDIO_FORMAT, "apad", f"atrim=duration={span}", "asetpts=PTS-STARTPTS"]

    graph = f"[0:v]{','.join(video)}[v];[1:a]{','.join(audio)}[a]"
    return _ffmpeg(inputs, graph, ["-map", "[v]", "-map", "[a]"], target)


def _inputs(paths: list[Path]) -> list[str]:
    return [arg for path in paths for arg in ("-i", str(path))]


def _concat_graph(count: int) -> str:
    pads = "".join(f"[{i}:v][{i}:a]" for i in range(count))
    return f"{pads}concat=n={count}:v=1:a=1[v][a]"


def _concat_command(paths: list[Path], target: Path, *extra: str) -> list[str]:
    return _ffmpeg(_inputs(paths), _concat_graph(len(paths)), ["-map", "[v]", "-map", "[a]"], target, *extra)


def _split_command(paths: list[Path], target: Path) -> list[str]:
    """Stack the scenes top to bottom, each cut to the middle band of its frame so nothing is stretched."""
    count = len(paths)
    cell = _cell_height(count)
    crop = f"crop={WIDTH}:{cell}:0:{(HEIGHT - cell) // 2}"
    crops = ";".join(f"[{i}:v]{crop}[c{i}]" for i in range(count))
    cells = "".join(f"[c{i}]" for i in range(count))
    pad = f"pad={WIDTH}:{HEIGHT}:0:{(HEIGHT - cell * count) // 2}"
    stack = f"{cells}vstack=inputs={count},{pad},setsar=1,format=yuv420p[v]"
    voices = "".join(f"[{i}:a]" for i in range(count))
    mix = f"{voices}amix=inputs={count}:duration=longest:normalize=0,{AUDIO_FORMAT}[a]"
    return _ffmpeg(_inputs(paths), f"{crops};{stack};{mix}", ["-map", "[v]", "-map", "[a]"], target)


def _crossfade_command(segments: list[_Segment], target: Path) -> list[str]:
    """Chain xfade/acrossfade over the segments."""
    parts = []
    video, audio = "[0:v]", "[0:a]"
    running = segments[0].duration
    for i in range(1, len(segments)):
        fade = _fade_seconds(segments[i - 1].duration, segments[i].duration)
        offset = running - fade
        parts.append(f"{video}[{i}:v]xfade=transition=fade:duration={_num(fade)}:offset={_num(offset)}[v{i}]")
        parts.append(f"{audio}[{i}:a]acrossfade=d={_num(fade)}[a{i}]")
        video, audio = f"[v{i}]", f"[a{i}]"
        running = offset + segments[i].duration
    return _ffmpeg(_inputs([s.path for s in segments]), ";".join(parts), ["-map", video, "-map", audio], target)


def build_commands(
    plan: ReelPlan,
    clips: dict[str, Path],
    voice: dict[str, Path],
    workdir: Path,
    out: Path,
    *,
    voice_seconds: dict[str, float] | None = None,
) -> list[list[str]]:
    """Every ffmpeg pass in order. The last one writes `<out stem>.part.mp4`; run_montage moves it onto out.

    voice_seconds holds the measured length of each voice line; a scene shorter than its line is extended.
    Overlay text files are written to workdir here.
    """
    _require_clips(plan, clips)
    layout = _layout(plan)
    workdir.mkdir(parents=True, exist_ok=True)
    lengths = _scene_lengths(layout, voice, voice_seconds)
    bands = _split_bands(layout)
    photo_scenes = {sid for b in layout.blocks if b.kind == "photo_sequence" for sid in b.scenes}

    numbered_overlays = list(enumerate(plan.overlays))
    commands: list[list[str]] = []
    paths: dict[str, Path] = {}
    for i, scene in enumerate(plan.scenes):
        drawn = [
            _drawtext(overlay, number, workdir, bands.get(scene.id))
            for number, overlay in numbered_overlays
            if overlay.scene == scene.id
        ]
        paths[scene.id] = workdir / f"scene_{i:03d}.mp4"
        commands.append(
            _scene_command(
                clips[scene.id],
                voice.get(scene.id),
                layout.recipes[scene.id],
                lengths[scene.id],
                scene.id in photo_scenes,
                [d for d in drawn if d],
                paths[scene.id],
            )
        )

    segments: list[_Segment] = []
    for n, block in enumerate(layout.blocks):
        members = [paths[sid] for sid in block.scenes]
        if block.kind == "scene":
            segments.append(_Segment(members[0], lengths[block.scenes[0]]))
            continue
        target = workdir / f"block_{n:03d}.mp4"
        if block.kind == "split":
            commands.append(_split_command(members, target))
        else:
            commands.append(_concat_command(members, target))
        segments.append(_Segment(target, _block_seconds(block, lengths)))

    timeline: list[Path] = []
    first = 0
    while first < len(segments):
        last = first
        while last in layout.links:
            last += 1
        if last == first:
            timeline.append(segments[first].path)
        else:
            target = workdir / f"xfade_{first:03d}.mp4"
            commands.append(_crossfade_command(segments[first : last + 1], target))
            timeline.append(target)
        first = last + 1

    commands.append(_concat_command(timeline, _part_path(out), "-movflags", "+faststart"))
    return commands


def _call(argv: list[str], run, timeout: int) -> subprocess.CompletedProcess:
    try:
        result = run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MontageError(f"{argv[0]} unavailable or timed out: {exc}"[:STDERR_TAIL]) from exc
    if result.returncode != 0:
        raise MontageError(f"{argv[0]} failed: {(result.stderr or '')[-STDERR_TAIL:]}")
    return result


def _ffprobe(path: Path, run) -> dict:
    argv = ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)]
    result = _call(argv, run, PROBE_TIMEOUT_S)
    try:
        return json.loads(result.stdout)
    except (ValueError, TypeError) as exc:
        raise MontageError(f"could not read ffprobe output for {path.name}: {exc!r}") from exc


def probe(path: Path, *, run=subprocess.run) -> dict:
    """Facts about a video file: width, height, fps, duration, has_audio."""
    data = _ffprobe(path, run)
    try:
        streams = data["streams"]
        video = next(s for s in streams if s["codec_type"] == "video")
        numerator, denominator = video["r_frame_rate"].split("/")
        return {
            "width": int(video["width"]),
            "height": int(video["height"]),
            "fps": int(numerator) / int(denominator),
            "duration": float(data["format"]["duration"]),
            "has_audio": any(s["codec_type"] == "audio" for s in streams),
        }
    except (ValueError, KeyError, TypeError, ZeroDivisionError, StopIteration) as exc:
        raise MontageError(f"could not read ffprobe output for {path.name}: {exc!r}") from exc


def media_seconds(path: Path, *, run=subprocess.run) -> float:
    """The length of a video or audio file; probe() cannot be used for audio because it needs a video stream."""
    data = _ffprobe(path, run)
    try:
        return float(data["format"]["duration"])
    except (ValueError, KeyError, TypeError) as exc:
        raise MontageError(f"could not read the length of {path.name}: {exc!r}") from exc


def trim_media(source: Path, target: Path, seconds: float, *, run=subprocess.run) -> Path:
    """Writes the first seconds of source to target, re-encoded so the cut is exact; .m4a keeps the sound only."""
    # yuv420p in ENCODE refuses odd dimensions, which a phone or stock reference can have.
    even = ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", *ENCODE]
    codec = ["-vn", "-c:a", "aac", "-b:a", "192k"] if target.suffix == ".m4a" else even
    part = target.with_name(f"{target.stem}.part{target.suffix}")
    argv = ["ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(source), "-t", _num(seconds)]
    try:
        _call([*argv, *codec, str(part)], run, COMMAND_TIMEOUT_S)
        part.replace(target)
    except OSError as exc:
        raise MontageError(f"could not write the trimmed file: {exc}") from exc
    finally:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
    return target


def run_montage(
    plan: ReelPlan,
    clips: dict[str, Path],
    voice: dict[str, Path],
    workdir: Path,
    out: Path,
    *,
    run=subprocess.run,
) -> Path:
    _require_clips(plan, clips)
    validate_structure(plan)  # a bad plan fails before any ffmpeg or ffprobe call
    part = _part_path(out)
    try:
        voice_seconds = {s.id: media_seconds(voice[s.id], run=run) for s in plan.scenes if s.id in voice}
        commands = build_commands(plan, clips, voice, workdir, out, voice_seconds=voice_seconds)
        out.parent.mkdir(parents=True, exist_ok=True)
        for argv in commands:
            _call(argv, run, COMMAND_TIMEOUT_S)
        part.replace(out)
    except OSError as exc:
        raise MontageError(f"could not write the montage output: {exc}") from exc
    finally:
        with contextlib.suppress(OSError):  # e.g. the output folder could not be created at all
            part.unlink(missing_ok=True)
    return out
