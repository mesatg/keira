"""A free check that ffmpeg on this machine can do every montage operation; no paid call is made."""

import subprocess
import tempfile
from pathlib import Path

from keira.reels.models import Edit, Overlay, PlannedScene, ReelPlan, Sound
from keira.reels.montage import HEIGHT, PROBE_TIMEOUT_S, SAMPLE_RATE, WIDTH, _call, probe, run_montage

ERROR_CHARS = 300
TURKISH_TEXT = "şğıİçöü ĞŞ ÇÖÜ %100"
SCENE_SECONDS = 2.0
OVERLAYS_CASE = "overlays_and_voiceless"
EDITS = {
    "trim": Edit(op="trim", scenes=["a"], start_s=0.2, end_s=1.2),
    "speed": Edit(op="speed", scenes=["a"], factor=2.0),
    "reverse": Edit(op="reverse", scenes=["a"]),
    "freeze": Edit(op="freeze", scenes=["a"], start_s=0.5, end_s=1.0),
    "split": Edit(op="split", scenes=["a", "b"]),
    "cut": Edit(op="cut", scenes=["a", "b"]),
    "crossfade": Edit(op="crossfade", scenes=["a", "b"]),
    "photo_sequence": Edit(op="photo_sequence", scenes=["a", "b"]),
}


def _lavfi(run, target: Path, *arguments: str) -> Path:
    _call(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", *arguments, str(target)], run, PROBE_TIMEOUT_S)
    return target


def _make_sources(folder: Path, run) -> dict[str, Path]:
    def clip(name: str, size: str) -> Path:
        source = f"testsrc=size={size}:rate=24:duration={SCENE_SECONDS:g}"
        return _lavfi(run, folder / name, "-f", "lavfi", "-i", source, "-pix_fmt", "yuv420p")

    tone = f"sine=frequency=440:duration=1:sample_rate={SAMPLE_RATE}"
    return {
        "portrait": clip("portrait.mp4", "720x1280"),
        "landscape": clip("landscape.mp4", "1280x720"),
        "still": _lavfi(run, folder / "still.png", "-f", "lavfi", "-i", "testsrc=size=800x600", "-frames:v", "1"),
        "voice": _lavfi(run, folder / "voice.m4a", "-f", "lavfi", "-i", tone, "-c:a", "aac"),
    }


def _plan(*, edits: list[Edit], overlays: list[Overlay]) -> ReelPlan:
    scenes = [
        PlannedScene(id=sid, goal="check", duration_s=SCENE_SECONDS, keyframes=[], steps=[]) for sid in ("a", "b")
    ]
    return ReelPlan(
        concept="check", trend_mechanic="check", sound=Sound(mode="none"), scenes=scenes, edits=edits, overlays=overlays
    )


def _short(exc: Exception) -> str:
    return (str(exc) or type(exc).__name__)[-ERROR_CHARS:]


def _failure(error: str) -> dict:
    return {"ok": False, "error": error, "width": None, "height": None, "duration": None}


def _run_case(name: str, plan: ReelPlan, clips: dict[str, Path], voice: dict[str, Path], folder: Path, run) -> dict:
    try:
        out = run_montage(plan, clips, voice, folder / name, folder / name / "out.mp4", run=run)
        info = probe(out, run=run)
    except Exception as exc:  # one broken operation must not hide the result of the others
        return _failure(_short(exc))
    size_ok = (info["width"], info["height"]) == (WIDTH, HEIGHT)
    return {
        "ok": size_ok,
        "error": "" if size_ok else f"got {info['width']}x{info['height']}, expected {WIDTH}x{HEIGHT}",
        "width": info["width"],
        "height": info["height"],
        "duration": info["duration"],
    }


def montage_check(*, run=subprocess.run) -> dict:
    """Runs the montage once per edit operation and once with Turkish overlays and a voice-less scene."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp)
        try:
            sources = _make_sources(folder, run)
        except Exception as exc:  # no ffmpeg at all is an answer of this check, not an error of the route
            return {"ok": False, "results": {"setup": _failure(_short(exc))}}
        videos = {"a": sources["portrait"], "b": sources["landscape"]}
        results = {}
        for name, edit in EDITS.items():
            clips = {"a": sources["still"], "b": sources["portrait"]} if edit.op == "photo_sequence" else videos
            results[name] = _run_case(name, _plan(edits=[edit], overlays=[]), clips, {}, folder, run)
        overlay = Overlay(text=TURKISH_TEXT, scene="a", start_s=0, end_s=1, position="bottom")
        plan = _plan(edits=[], overlays=[overlay])
        results[OVERLAYS_CASE] = _run_case(OVERLAYS_CASE, plan, videos, {"a": sources["voice"]}, folder, run)
    return {"ok": all(r["ok"] for r in results.values()), "results": results}
