import json
import shutil
import subprocess
from pathlib import Path
from typing import get_args

import pytest

from keira.reels.models import Edit, Overlay, PlannedScene, ReelPlan, Sound, Step
from keira.reels.montage import (
    MontageError,
    build_commands,
    media_seconds,
    probe,
    run_montage,
    trim_media,
    validate_structure,
)

OUT = Path("out/final.mp4")
CLIPS = {"s1": Path("clips/s1.mp4"), "s2": Path("clips/s2.mp4"), "s3": Path("clips/s3.mp4")}
ALL_OPS = get_args(Edit.model_fields["op"].annotation)


def scene(sid, duration=3.0):
    return PlannedScene(id=sid, goal="g", duration_s=duration, keyframes=[], steps=[])


def make_plan(*, durations=(3.0, 3.0, 3.0), edits=(), overlays=()):
    scenes = [scene(f"s{i + 1}", d) for i, d in enumerate(durations)]
    return ReelPlan(
        concept="c",
        trend_mechanic="m",
        sound=Sound(mode="none"),
        scenes=scenes,
        edits=list(edits),
        overlays=list(overlays),
    )


def plan_with_overlay(text, position="bottom", start=0.5, end=2.0):
    return make_plan(overlays=[Overlay(text=text, scene="s1", start_s=start, end_s=end, position=position)])


def flatten(commands):
    return [arg for argv in commands for arg in argv]


def textfile_contents(workdir):
    return [p.read_bytes().decode("utf-8") for p in sorted(workdir.glob("*.txt"))]


def graph(argv):
    return argv[argv.index("-filter_complex") + 1]


def scene_commands(commands, plan):
    return commands[: len(plan.scenes)]


def output_of(argv):
    return Path(argv[-1])


class FakeRun:
    """Stands in for subprocess.run: answers ffprobe, creates ffmpeg's output file."""

    def __init__(self, *, has_audio=False, returncode=0, stderr="", raises=None):
        self.calls = []
        self.kwargs = []
        self.has_audio = has_audio
        self.returncode = returncode
        self.stderr = stderr
        self.raises = raises

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        self.kwargs.append(kwargs)
        if self.raises:
            raise self.raises
        if argv[0] == "ffprobe":
            streams = [{"codec_type": "video", "width": 720, "height": 1280, "r_frame_rate": "24/1"}]
            if self.has_audio:
                streams.append({"codec_type": "audio"})
            if argv[-1].endswith(".mp3"):
                streams = [{"codec_type": "audio"}]
            body = json.dumps({"streams": streams, "format": {"duration": "5.5"}})
            return subprocess.CompletedProcess(argv, 0, stdout=body, stderr="")
        if self.returncode == 0:
            output_of(argv).parent.mkdir(parents=True, exist_ok=True)
            output_of(argv).write_bytes(b"video")
        return subprocess.CompletedProcess(argv, self.returncode, stdout="", stderr=self.stderr)

    @property
    def ffmpeg_calls(self):
        return [c for c in self.calls if c[0] == "ffmpeg"]


# --- overlays


def test_overlay_text_never_reaches_argv(tmp_path):
    evil = "a'; rm -rf / : 100% \"x\""
    argv = " ".join(flatten(build_commands(plan_with_overlay(evil), CLIPS, {}, tmp_path, OUT)))
    assert evil not in argv
    assert textfile_contents(tmp_path) == [evil]


def test_overlay_disables_text_expansion_so_percent_is_literal(tmp_path):
    commands = build_commands(plan_with_overlay("100% real"), CLIPS, {}, tmp_path, OUT)
    assert "expansion=none" in graph(commands[0])


def test_emoji_is_stripped_turkish_kept(tmp_path):
    build_commands(plan_with_overlay("şık ✨"), CLIPS, {}, tmp_path, OUT)
    assert textfile_contents(tmp_path) == ["şık"]


def test_overlay_empty_after_cleaning_is_skipped(tmp_path):
    commands = build_commands(plan_with_overlay("✨✨"), CLIPS, {}, tmp_path, OUT)
    assert textfile_contents(tmp_path) == []
    assert "drawtext" not in " ".join(flatten(commands))


def test_long_overlay_wraps_with_plain_newlines_in_its_file(tmp_path):
    build_commands(plan_with_overlay("this overlay is much too long for one single line"), CLIPS, {}, tmp_path, OUT)
    [text] = textfile_contents(tmp_path)
    lines = text.split("\n")
    assert len(lines) > 1
    assert all(len(line) <= 26 for line in lines)
    assert "\r" not in text
    assert not text.endswith("\n")


def test_each_overlay_gets_its_own_file_on_its_own_scene(tmp_path):
    plan = make_plan(
        overlays=[
            Overlay(text="one", scene="s1", start_s=0, end_s=1),
            Overlay(text="two", scene="s2", start_s=0, end_s=1),
        ]
    )
    commands = build_commands(plan, CLIPS, {}, tmp_path, OUT)
    assert textfile_contents(tmp_path) == ["one", "two"]
    assert graph(commands[0]).count("drawtext") == 1
    assert graph(commands[1]).count("drawtext") == 1
    assert "drawtext" not in graph(commands[2])


@pytest.mark.parametrize(
    "position,expected",
    [("top", ":y=270:"), ("center", ":y=(h-text_h)/2:"), ("bottom", ":y=h-text_h-380:")],
)
def test_overlay_position_has_safe_margins(tmp_path, position, expected):
    commands = build_commands(plan_with_overlay("hi", position=position), CLIPS, {}, tmp_path, OUT)
    assert expected in graph(commands[0])


def test_overlay_is_timed_within_its_scene_and_readable(tmp_path):
    commands = build_commands(plan_with_overlay("hi", start=0.5, end=2.0), CLIPS, {}, tmp_path, OUT)
    text = graph(commands[0])
    assert "enable='between(t,0.500,2.000)'" in text
    assert "box=1" in text
    assert "x=(w-text_w)/2" in text
    assert text.index("trim=duration") < text.index("drawtext")


def test_font_and_textfile_paths_are_escaped_for_the_filter(tmp_path):
    workdir = tmp_path / "it's, [x]"
    commands = build_commands(plan_with_overlay("hi"), CLIPS, {}, workdir, OUT)
    text = graph(commands[0])
    assert r"it\\\'s\, \[x\]" in text
    assert "Poppins-SemiBold.ttf" in text
    if ":" in tmp_path.as_posix():  # a Windows drive colon survives two parsing levels only as \\:
        assert r"\\:/" in text


def test_overlay_on_unknown_scene_raises(tmp_path):
    plan = make_plan(overlays=[Overlay(text="x", scene="nope", start_s=0, end_s=1)])
    with pytest.raises(MontageError, match="nope"):
        build_commands(plan, CLIPS, {}, tmp_path, OUT)


# --- normalising


def test_every_clip_normalised_to_1080x1920_30fps(tmp_path):
    plan = make_plan()
    for argv in scene_commands(build_commands(plan, CLIPS, {}, tmp_path, OUT), plan):
        text = graph(argv)
        assert "scale=1080:1920:force_original_aspect_ratio=decrease" in text
        assert "pad=1080:1920:(ow-iw)/2:(oh-ih)/2" in text
        assert "setsar=1" in text
        assert "fps=30" in text
        assert text.index("fps=30") < text.index("scale=") < text.index(",pad=") < text.index("setsar=1")
        assert "scale=1080:1920," not in text  # no stretching


def test_scene_is_held_to_its_declared_duration(tmp_path):
    commands = build_commands(make_plan(durations=(2.5, 3.0, 3.0)), CLIPS, {}, tmp_path, OUT)
    text = graph(commands[0])
    assert "tpad=stop_mode=clone" in text
    assert "trim=duration=2.500" in text
    assert "atrim=duration=2.500" in text


@pytest.mark.parametrize("name", ["s1.png", "s1.jpg", "s1.WEBP"])
def test_still_is_looped_for_its_duration(tmp_path, name):
    clips = {**CLIPS, "s1": Path("clips") / name}
    argv = build_commands(make_plan(durations=(2.5, 3.0, 3.0)), clips, {}, tmp_path, OUT)[0]
    at = argv.index("-loop")
    assert argv[at : at + 8] == ["-loop", "1", "-framerate", "30", "-t", "2.500", "-i", str(clips["s1"])]
    assert "zoompan" not in graph(argv)


def test_video_clip_is_not_looped(tmp_path):
    assert "-loop" not in build_commands(make_plan(), CLIPS, {}, tmp_path, OUT)[0]


def test_missing_clip_raises_before_any_ffmpeg_call(tmp_path):
    clips = {"s1": CLIPS["s1"], "s2": CLIPS["s2"]}
    fake = FakeRun()
    with pytest.raises(MontageError, match="s3"):
        run_montage(make_plan(), clips, {}, tmp_path, tmp_path / "o.mp4", run=fake)
    assert fake.calls == []


# --- audio


def test_clip_without_audio_gets_silent_track(tmp_path):
    argv = build_commands(make_plan(durations=(2.5, 3.0, 3.0)), CLIPS, {}, tmp_path, OUT)[0]
    at = argv.index("anullsrc=r=44100:cl=stereo")
    assert argv[at - 5 : at] == ["-f", "lavfi", "-t", "2.500", "-i"]
    assert "[1:a]" in graph(argv)
    assert "[0:a]" not in graph(argv)


def test_voice_is_the_scene_audio(tmp_path):
    voice = {"s1": Path("voice/s1.mp3")}
    argv = build_commands(make_plan(), CLIPS, voice, tmp_path, OUT)[0]
    assert str(voice["s1"]) in argv
    assert "[1:a]" in graph(argv)
    assert "[0:a]" not in graph(argv)
    assert "anullsrc" not in " ".join(argv)


def test_clip_audio_never_reaches_the_montage_even_when_the_clip_has_some(tmp_path):
    edits = [Edit(op="speed", scenes=["s1"], factor=2.0), Edit(op="reverse", scenes=["s1"])]
    fake = FakeRun(has_audio=True)
    run_montage(make_plan(edits=edits), CLIPS, {"s2": Path("v.mp3")}, tmp_path / "w", tmp_path / "o.mp4", run=fake)
    joined = " ".join(flatten(fake.ffmpeg_calls))
    for argv in fake.ffmpeg_calls[:3]:
        assert "[0:a]" not in graph(argv)
    assert "atempo" not in joined
    assert "areverse" not in joined
    assert [c[-1] for c in fake.calls if c[0] == "ffprobe"] == ["v.mp3"]  # clips are not probed for audio


def test_long_voice_line_extends_the_scene_by_holding_the_last_frame(tmp_path):
    voice = {"s1": Path("v.mp3")}
    text = graph(build_commands(make_plan(), CLIPS, voice, tmp_path, OUT, voice_seconds={"s1": 4.2})[0])
    assert "tpad=stop_mode=clone:stop_duration=4.200,trim=duration=4.200" in text
    assert "atrim=duration=4.200" in text


def test_voice_line_extends_past_the_post_edit_length(tmp_path):
    plan = make_plan(edits=[Edit(op="speed", scenes=["s1"], factor=2.0)])
    voice = {"s1": Path("v.mp3")}
    text = graph(build_commands(plan, CLIPS, voice, tmp_path, OUT, voice_seconds={"s1": 2.0})[0])
    assert "trim=duration=2.000" in text


@pytest.mark.parametrize("seconds", [1.0, 3.0, 3.05])
def test_voice_line_that_fits_changes_nothing(tmp_path, seconds):
    voice = {"s1": Path("v.mp3")}
    fitted = build_commands(make_plan(), CLIPS, voice, tmp_path, OUT, voice_seconds={"s1": seconds})
    assert fitted == build_commands(make_plan(), CLIPS, voice, tmp_path, OUT)


def test_crossfade_offset_follows_an_extended_line(tmp_path):
    plan = make_plan(edits=[Edit(op="crossfade", scenes=["s1", "s2"])])
    commands = build_commands(plan, CLIPS, {"s1": Path("v.mp3")}, tmp_path, OUT, voice_seconds={"s1": 4.0})
    assert "offset=3.500" in graph(commands[3])


def test_split_is_as_long_as_an_extended_line(tmp_path):
    plan = make_plan(edits=[Edit(op="split", scenes=["s1", "s2"])])
    commands = build_commands(plan, CLIPS, {"s1": Path("v.mp3")}, tmp_path, OUT, voice_seconds={"s1": 4.0})
    assert "trim=duration=4.000" in graph(commands[1])


def test_run_montage_measures_each_voice_file(tmp_path):
    fake = FakeRun()  # voice files answer 5.5 s, with an audio stream only
    run_montage(make_plan(), CLIPS, {"s1": Path("v.mp3")}, tmp_path / "w", tmp_path / "o.mp4", run=fake)
    assert "atrim=duration=5.500" in graph(fake.ffmpeg_calls[0])
    assert "atrim=duration=3.000" in graph(fake.ffmpeg_calls[1])


def test_scene_audio_is_uniform_for_concat(tmp_path):
    text = graph(build_commands(make_plan(), CLIPS, {}, tmp_path, OUT)[0])
    assert "aresample=44100" in text
    assert "aformat=sample_fmts=fltp:channel_layouts=stereo" in text
    assert "apad" in text


# --- output


def test_output_flags(tmp_path):
    final = build_commands(make_plan(), CLIPS, {}, tmp_path, OUT)[-1]
    assert final[final.index("-c:v") + 1] == "libx264"
    assert final[final.index("-c:a") + 1] == "aac"
    assert final[final.index("-pix_fmt") + 1] == "yuv420p"
    assert final[final.index("-movflags") + 1] == "+faststart"
    assert final[-1] == str(OUT.with_name("final.part.mp4"))


def test_commands_are_noninteractive_argv_lists(tmp_path):
    for argv in build_commands(make_plan(), CLIPS, {}, tmp_path, OUT):
        assert isinstance(argv, list)
        assert argv[0] == "ffmpeg"
        assert "-y" in argv
        assert "-nostdin" in argv


def test_scene_order_is_plan_order(tmp_path):
    commands = build_commands(make_plan(), CLIPS, {}, tmp_path, OUT)
    final = commands[-1]
    inputs = [final[i + 1] for i, a in enumerate(final) if a == "-i"]
    assert inputs == [c[-1] for c in commands[:3]]
    assert "[0:v][0:a][1:v][1:a][2:v][2:a]concat=n=3:v=1:a=1[v][a]" in graph(final)


# --- edits

EDIT_EXPECTATIONS = {
    "trim": (Edit(op="trim", scenes=["s1"], start_s=1.0, end_s=2.5), "trim=start=1.000:end=2.500"),
    "speed": (Edit(op="speed", scenes=["s1"], factor=2.0), "setpts=PTS/2"),
    "reverse": (Edit(op="reverse", scenes=["s1"]), ",reverse"),
    "freeze": (Edit(op="freeze", scenes=["s1"], start_s=1.0, end_s=2.0), "loop=loop=30:size=1:start=30"),
    "split": (Edit(op="split", scenes=["s1", "s2"]), "vstack=inputs=2"),
    "cut": (Edit(op="cut", scenes=["s1", "s2"]), "concat=n=3:v=1:a=1"),
    "crossfade": (Edit(op="crossfade", scenes=["s1", "s2"]), "xfade=transition=fade"),
    "photo_sequence": (Edit(op="photo_sequence", scenes=["s1", "s2"]), "concat=n=2:v=1:a=1"),
}


def test_expectations_cover_every_edit_op():
    assert set(EDIT_EXPECTATIONS) == set(ALL_OPS)


@pytest.mark.parametrize("op", ALL_OPS)
def test_each_edit_op_is_built(tmp_path, op):
    edit, expected = EDIT_EXPECTATIONS[op]
    joined = " ".join(flatten(build_commands(make_plan(edits=[edit]), CLIPS, {}, tmp_path, OUT)))
    assert expected in joined


@pytest.mark.parametrize("op", ALL_OPS)
def test_edit_naming_unknown_scene_raises(tmp_path, op):
    edit = EDIT_EXPECTATIONS[op][0].model_copy(update={"scenes": ["s1", "ghost"]})
    fake = FakeRun()
    with pytest.raises(MontageError, match="ghost"):
        run_montage(make_plan(edits=[edit]), CLIPS, {}, tmp_path, tmp_path / "o.mp4", run=fake)
    assert fake.calls == []


def test_trim_sets_scene_length(tmp_path):
    plan = make_plan(edits=[Edit(op="trim", scenes=["s1"], start_s=1.0, end_s=2.5)])
    assert "trim=duration=1.500" in graph(build_commands(plan, CLIPS, {}, tmp_path, OUT)[0])


def test_second_trim_on_a_scene_raises(tmp_path):
    trim = Edit(op="trim", scenes=["s1"], start_s=0.0, end_s=1.0)
    with pytest.raises(MontageError, match="trim"):
        build_commands(make_plan(edits=[trim, trim]), CLIPS, {}, tmp_path, OUT)


def test_trim_with_end_before_start_raises(tmp_path):
    plan = make_plan(edits=[Edit(op="trim", scenes=["s1"], start_s=2.0, end_s=1.0)])
    with pytest.raises(MontageError, match="trim"):
        build_commands(plan, CLIPS, {}, tmp_path, OUT)


@pytest.mark.parametrize("factor,length", [(2.0, "1.500"), (0.25, "12.000"), (4.0, "0.750")])
def test_speed_changes_length(tmp_path, factor, length):
    plan = make_plan(edits=[Edit(op="speed", scenes=["s1"], factor=factor)])
    assert f"trim=duration={length}" in graph(build_commands(plan, CLIPS, {}, tmp_path, OUT)[0])


@pytest.mark.parametrize("factor", [None, 0, -1, 0.24, 4.1, float("nan"), float("inf")])
def test_speed_needs_a_factor_in_range(tmp_path, factor):
    plan = make_plan(edits=[Edit(op="speed", scenes=["s1"], factor=factor)])
    with pytest.raises(MontageError, match="speed"):
        build_commands(plan, CLIPS, {}, tmp_path, OUT)


def test_freeze_keeps_scene_length(tmp_path):
    plan = make_plan(edits=[Edit(op="freeze", scenes=["s1"], start_s=1.0, end_s=2.0)])
    assert "trim=duration=3.000" in graph(build_commands(plan, CLIPS, {}, tmp_path, OUT)[0])


def test_freeze_without_times_holds_first_frame_for_the_scene(tmp_path):
    plan = make_plan(edits=[Edit(op="freeze", scenes=["s1"])])
    assert "loop=loop=90:size=1:start=0" in graph(build_commands(plan, CLIPS, {}, tmp_path, OUT)[0])


def test_freeze_outside_scene_raises(tmp_path):
    plan = make_plan(edits=[Edit(op="freeze", scenes=["s1"], start_s=5.0)])
    with pytest.raises(MontageError, match="freeze"):
        build_commands(plan, CLIPS, {}, tmp_path, OUT)


def test_split_stacks_scenes_into_one_segment_of_the_longest_length(tmp_path):
    plan = make_plan(durations=(2.0, 3.0, 3.0), edits=[Edit(op="split", scenes=["s1", "s2"])])
    commands = build_commands(plan, CLIPS, {}, tmp_path, OUT)
    assert len(commands) == 5  # three scenes, the split, the final concat
    assert "trim=duration=3.000" in graph(commands[0])  # the shorter scene is held
    text = graph(commands[3])
    assert "crop=1080:960:0:480" in text
    assert "[c0][c1]vstack=inputs=2" in text
    assert "amix=inputs=2:duration=longest:normalize=0" in text
    assert "concat=n=2:v=1:a=1" in graph(commands[4])


def test_split_overlay_stays_inside_the_cropped_band(tmp_path):
    plan = make_plan(
        edits=[Edit(op="split", scenes=["s1", "s2"])],
        overlays=[Overlay(text="hi", scene="s1", start_s=0, end_s=1, position="top")],
    )
    assert ":y=520:" in graph(build_commands(plan, CLIPS, {}, tmp_path, OUT)[0])


def test_photo_sequence_flashes_first_frames_in_listed_order(tmp_path):
    clips = {"s1": Path("a.png"), "s2": Path("b.png"), "s3": CLIPS["s3"]}
    plan = make_plan(edits=[Edit(op="photo_sequence", scenes=["s2", "s1"])])
    commands = build_commands(plan, clips, {}, tmp_path, OUT)
    assert len(commands) == 5
    for argv in commands[:2]:
        assert "trim=end_frame=1" in graph(argv)
        assert "trim=duration=0.400" in graph(argv)
    block = commands[3]
    inputs = [block[i + 1] for i, a in enumerate(block) if a == "-i"]
    assert inputs == [commands[1][-1], commands[0][-1]]
    assert "concat=n=2:v=1:a=1" in graph(commands[4])


def test_voiced_photo_holds_for_its_line(tmp_path):
    plan = make_plan(edits=[Edit(op="photo_sequence", scenes=["s1", "s2"])])
    commands = build_commands(plan, CLIPS, {"s1": Path("v.mp3")}, tmp_path, OUT)
    assert "trim=duration=3.000" in graph(commands[0])
    assert "trim=duration=0.400" in graph(commands[1])


def test_crossfade_offsets_are_computed_from_lengths(tmp_path):
    plan = make_plan(
        durations=(2.0, 3.0, 4.0),
        edits=[Edit(op="crossfade", scenes=["s1", "s2", "s3"])],
    )
    commands = build_commands(plan, CLIPS, {}, tmp_path, OUT)
    assert len(commands) == 5
    text = graph(commands[3])
    assert "[0:v][1:v]xfade=transition=fade:duration=0.500:offset=1.500[v1]" in text
    assert "[v1][2:v]xfade=transition=fade:duration=0.500:offset=4.000[v2]" in text
    assert "[0:a][1:a]acrossfade=d=0.500[a1]" in text
    assert "[a1][2:a]acrossfade=d=0.500[a2]" in text


def test_crossfade_shrinks_on_short_scenes(tmp_path):
    plan = make_plan(durations=(0.6, 3.0, 3.0), edits=[Edit(op="crossfade", scenes=["s1", "s2"])])
    text = graph(build_commands(plan, CLIPS, {}, tmp_path, OUT)[3])
    assert "duration=0.300:offset=0.300" in text


def test_separate_crossfades_on_shared_scene_form_one_chain(tmp_path):
    plan = make_plan(
        edits=[Edit(op="crossfade", scenes=["s1", "s2"]), Edit(op="crossfade", scenes=["s2", "s3"])]
    )
    commands = build_commands(plan, CLIPS, {}, tmp_path, OUT)
    assert graph(commands[3]).count("xfade=") == 2
    assert "concat=n=1:v=1:a=1" in graph(commands[4])


def test_crossfade_between_non_adjacent_scenes_raises(tmp_path):
    plan = make_plan(edits=[Edit(op="crossfade", scenes=["s1", "s3"])])
    with pytest.raises(MontageError, match="adjacent"):
        build_commands(plan, CLIPS, {}, tmp_path, OUT)


@pytest.mark.parametrize("op", ["split", "crossfade", "photo_sequence"])
def test_multi_scene_op_needs_two_scenes(tmp_path, op):
    with pytest.raises(MontageError, match=op):
        build_commands(make_plan(edits=[Edit(op=op, scenes=["s1"])]), CLIPS, {}, tmp_path, OUT)


def test_validate_structure_needs_no_clips():
    validate_structure(make_plan(edits=[Edit(op="split", scenes=["s1", "s2"])]))
    with pytest.raises(MontageError, match="adjacent"):
        validate_structure(make_plan(edits=[Edit(op="crossfade", scenes=["s1", "s3"])]))


def test_trim_past_the_scene_raises(tmp_path):
    plan = make_plan(edits=[Edit(op="trim", scenes=["s1"], start_s=1.0, end_s=3.5)])
    with pytest.raises(MontageError, match="trim"):
        build_commands(plan, CLIPS, {}, tmp_path, OUT)


def test_scene_cannot_join_two_composites(tmp_path):
    plan = make_plan(
        edits=[Edit(op="split", scenes=["s1", "s2"]), Edit(op="photo_sequence", scenes=["s2", "s3"])]
    )
    with pytest.raises(MontageError, match="s2"):
        build_commands(plan, CLIPS, {}, tmp_path, OUT)


# --- running


def test_run_montage_writes_atomically_with_timeout_and_no_shell(tmp_path):
    out = tmp_path / "final" / "reel.mp4"
    fake = FakeRun()
    assert run_montage(make_plan(), CLIPS, {}, tmp_path / "w", out, run=fake) == out
    assert out.read_bytes() == b"video"
    assert not out.with_name("reel.part.mp4").exists()
    ffmpeg_kwargs = [k for c, k in zip(fake.calls, fake.kwargs) if c[0] == "ffmpeg"]
    assert ffmpeg_kwargs and all(k["timeout"] == 300 and not k.get("shell") for k in ffmpeg_kwargs)


def test_unwritable_output_folder_raises_montage_error(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_bytes(b"x")
    with pytest.raises(MontageError):
        run_montage(make_plan(), CLIPS, {}, tmp_path / "w", blocker / "sub" / "o.mp4", run=FakeRun())


def test_unwritable_workdir_raises_montage_error(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_bytes(b"x")
    with pytest.raises(MontageError):
        run_montage(make_plan(), CLIPS, {}, blocker / "w", tmp_path / "o.mp4", run=FakeRun())


def test_ffmpeg_failure_raises_montage_error(tmp_path):
    out = tmp_path / "o.mp4"
    fake = FakeRun(returncode=1, stderr="x" * 5000 + "Invalid filter")
    voice = {sid: Path("v.mp3") for sid in CLIPS}
    with pytest.raises(MontageError, match="Invalid filter") as err:
        run_montage(make_plan(), CLIPS, voice, tmp_path / "w", out, run=fake)
    assert len(str(err.value)) < 1000
    assert not out.exists()
    assert len(fake.ffmpeg_calls) == 1


@pytest.mark.parametrize(
    "error",
    [subprocess.TimeoutExpired(cmd="ffmpeg", timeout=300), FileNotFoundError("ffmpeg")],
)
def test_timeout_or_missing_ffmpeg_raises_montage_error(tmp_path, error):
    voice = {sid: Path("v.mp3") for sid in CLIPS}
    with pytest.raises(MontageError):
        run_montage(make_plan(), CLIPS, voice, tmp_path / "w", tmp_path / "o.mp4", run=FakeRun(raises=error))


def test_failure_on_final_pass_leaves_no_part_file(tmp_path):
    out = tmp_path / "o.mp4"
    part = tmp_path / "o.part.mp4"
    inner = FakeRun()

    def run(argv, **kwargs):
        result = inner(argv, **kwargs)
        if output_of(argv) == part:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="boom")
        return result

    with pytest.raises(MontageError, match="boom"):
        run_montage(make_plan(), CLIPS, {}, tmp_path / "w", out, run=run)
    assert not part.exists()
    assert not out.exists()


# --- probe


def test_probe_reads_stream_facts():
    info = probe(Path("clip.mp4"), run=FakeRun(has_audio=True))
    assert info == {"width": 720, "height": 1280, "fps": 24.0, "duration": 5.5, "has_audio": True}


def test_probe_without_audio():
    assert probe(Path("clip.mp4"), run=FakeRun())["has_audio"] is False


def test_probe_failure_raises_montage_error():
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="no such file")

    with pytest.raises(MontageError, match="no such file"):
        probe(Path("clip.mp4"), run=run)


def test_probe_garbage_raises_montage_error():
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout="not json", stderr="")

    with pytest.raises(MontageError):
        probe(Path("clip.mp4"), run=run)


def test_probe_no_video_stream_raises_montage_error():
    def run(argv, **kwargs):
        body = json.dumps({"streams": [{"codec_type": "audio"}], "format": {"duration": "1"}})
        return subprocess.CompletedProcess(argv, 0, stdout=body, stderr="")

    with pytest.raises(MontageError):
        probe(Path("clip.mp4"), run=run)


# --- real ffmpeg


def _lavfi_clip(path, size, *, audio):
    argv = ["ffmpeg", "-nostdin", "-y", "-f", "lavfi", "-i", f"testsrc=size={size}:rate=24:duration=2"]
    if audio:
        argv += ["-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:a", "aac"]
    subprocess.run([*argv, "-pix_fmt", "yuv420p", str(path)], check=True, capture_output=True, timeout=60)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_real_ffmpeg_end_to_end(tmp_path):
    from PIL import Image

    _lavfi_clip(tmp_path / "a.mp4", "720x1280", audio=True)
    _lavfi_clip(tmp_path / "b.mp4", "1280x720", audio=False)
    _lavfi_clip(tmp_path / "c.mp4", "640x640", audio=False)
    _lavfi_clip(tmp_path / "d.mp4", "720x1280", audio=False)
    Image.new("RGB", (800, 600), (200, 80, 80)).save(tmp_path / "e.png")
    Image.new("RGB", (600, 800), (80, 80, 200)).save(tmp_path / "f.jpg")
    clips = {
        "s1": tmp_path / "a.mp4",
        "s2": tmp_path / "b.mp4",
        "s3": tmp_path / "c.mp4",
        "s4": tmp_path / "d.mp4",
        "s5": tmp_path / "e.png",
        "s6": tmp_path / "f.jpg",
    }
    plan = make_plan(
        durations=(2.0, 2.0, 2.0, 2.0, 1.0, 1.0),
        edits=[
            Edit(op="trim", scenes=["s1"], start_s=0.5, end_s=1.5),
            Edit(op="speed", scenes=["s2"], factor=2.0),
            Edit(op="reverse", scenes=["s2"]),
            Edit(op="freeze", scenes=["s3"], start_s=0.5, end_s=1.0),
            Edit(op="crossfade", scenes=["s1", "s2"]),
            Edit(op="split", scenes=["s3", "s4"]),
            Edit(op="photo_sequence", scenes=["s5", "s6"]),
        ],
        overlays=[Overlay(text="şık 100% it's: a, b", scene="s1", start_s=0, end_s=1, position="top")],
    )
    out = tmp_path / "out" / "reel.mp4"
    assert run_montage(plan, clips, {}, tmp_path / "w", out) == out
    info = probe(out)
    assert (info["width"], info["height"]) == (1080, 1920)
    assert info["fps"] == pytest.approx(30, abs=0.5)
    assert info["has_audio"] is True
    assert info["duration"] > 2


def test_trim_media_cuts_to_the_seconds_and_replaces_the_target(tmp_path):
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        Path(argv[-1]).write_bytes(b"cut")
        return subprocess.CompletedProcess(argv, 0, "", "")

    target = tmp_path / "out.mp4"
    assert trim_media(tmp_path / "in.mp4", target, 4.5, run=run) == target
    assert target.read_bytes() == b"cut" and list(tmp_path.iterdir()) == [target]
    argv = seen[0]
    assert argv[argv.index("-t") + 1] == "4.500" and "libx264" in argv


def test_trim_media_of_a_sound_keeps_audio_only(tmp_path):
    def run(argv, **kwargs):
        assert "-vn" in argv and "libx264" not in argv
        Path(argv[-1]).write_bytes(b"cut")
        return subprocess.CompletedProcess(argv, 0, "", "")

    trim_media(tmp_path / "in.mp3", tmp_path / "out.m4a", 3.0, run=run)


def test_trim_media_failure_leaves_no_file(tmp_path):
    def run(argv, **kwargs):
        Path(argv[-1]).write_bytes(b"half")
        return subprocess.CompletedProcess(argv, 1, "", "bad")

    with pytest.raises(MontageError):
        trim_media(tmp_path / "in.mp4", tmp_path / "out.mp4", 3.0, run=run)
    assert list(tmp_path.iterdir()) == []


def test_media_seconds_reads_an_audio_only_file():
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, json.dumps({"format": {"duration": "7.5"}}), "")

    assert media_seconds(Path("voice.mp3"), run=run) == 7.5


def test_trim_media_makes_video_dimensions_even_for_yuv420p(tmp_path):
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        Path(argv[-1]).write_bytes(b"cut")
        return subprocess.CompletedProcess(argv, 0, "", "")

    trim_media(tmp_path / "in.mp4", tmp_path / "out.mp4", 3.0, run=run)
    trim_media(tmp_path / "in.mp3", tmp_path / "out.m4a", 3.0, run=run)
    video, sound = seen
    assert video[video.index("-vf") + 1] == "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    assert "-vf" not in sound


# Final review: lip-synced scenes, overlays past the end, reverse memory


def lip_synced(placeholder, duration=3.0):
    step = Step(tool="lipsync", inputs={"video_url": "$keyframe:0", "audio_url": placeholder})
    return PlannedScene(id="s1", goal="g", duration_s=duration, keyframes=[], steps=[step], line="hi")


def plan_of(first, edits=()):
    return ReelPlan(concept="c", trend_mechanic="m", sound=Sound(mode="none"), scenes=[first], edits=list(edits))


@pytest.mark.parametrize("placeholder", ["$voice", "$sound_guide"])
@pytest.mark.parametrize(
    "edit",
    [
        Edit(op="trim", scenes=["s1"], start_s=0.5, end_s=2.0),
        Edit(op="speed", scenes=["s1"], factor=2.0),
        Edit(op="reverse", scenes=["s1"]),
    ],
    ids=["trim", "speed", "reverse"],
)
def test_edits_that_break_lip_sync_are_rejected(placeholder, edit):
    with pytest.raises(MontageError, match="s1"):
        validate_structure(plan_of(lip_synced(placeholder), [edit]))


@pytest.mark.parametrize(
    "edit",
    [
        Edit(op="trim", scenes=["s1"], start_s=0, end_s=2.0),
        Edit(op="trim", scenes=["s1"], end_s=2.0),
        Edit(op="freeze", scenes=["s1"], start_s=1.0, end_s=2.0),
    ],
    ids=["trim-from-0", "trim-end-only", "freeze"],
)
def test_edits_that_keep_lip_sync_are_allowed(edit):
    validate_structure(plan_of(lip_synced("$voice"), [edit]))


def test_a_spoken_scene_without_a_lip_sync_step_can_be_sped_up():
    spoken = PlannedScene(id="s1", goal="g", duration_s=3.0, keyframes=[], steps=[], line="hi")
    validate_structure(plan_of(spoken, [Edit(op="speed", scenes=["s1"], factor=2.0)]))


@pytest.mark.parametrize(
    "start, edits",
    [
        (3.0, []),
        (3.5, []),
        (1.5, [Edit(op="speed", scenes=["s1"], factor=2.0)]),
        (2.0, [Edit(op="trim", scenes=["s1"], start_s=1.0, end_s=3.0)]),
        (0.4, [Edit(op="photo_sequence", scenes=["s1", "s2"])]),
    ],
    ids=["at-end", "past-end", "after-speed", "after-trim", "photo-hold"],
)
def test_overlay_starting_at_or_past_the_scene_end_is_rejected(start, edits):
    overlay = Overlay(text="x", scene="s1", start_s=start, end_s=start + 1)
    with pytest.raises(MontageError, match="overlay"):
        validate_structure(make_plan(edits=edits, overlays=[overlay]))


def test_overlay_starting_inside_the_edited_scene_is_allowed():
    overlay = Overlay(text="x", scene="s1", start_s=1.4, end_s=9.0)
    validate_structure(make_plan(edits=[Edit(op="speed", scenes=["s1"], factor=2.0)], overlays=[overlay]))


def test_reverse_over_ten_seconds_is_rejected():
    with pytest.raises(MontageError, match="reverse"):
        validate_structure(make_plan(durations=(10.5,), edits=[Edit(op="reverse", scenes=["s1"])]))


def test_reverse_of_ten_seconds_is_allowed():
    validate_structure(make_plan(durations=(10.0,), edits=[Edit(op="reverse", scenes=["s1"])]))


def test_reverse_counts_what_a_trim_leaves():
    edits = [Edit(op="reverse", scenes=["s1"]), Edit(op="trim", scenes=["s1"], start_s=0, end_s=8.0)]
    validate_structure(make_plan(durations=(15.0,), edits=edits))


@pytest.mark.parametrize(
    "before",
    [Edit(op="speed", scenes=["s1"], factor=0.5), Edit(op="freeze", scenes=["s1"], start_s=0.0, end_s=6.0)],
    ids=["slowed", "frozen"],
)
def test_reverse_counts_frames_added_before_it(before):
    edits = [before, Edit(op="reverse", scenes=["s1"])]
    with pytest.raises(MontageError, match="reverse"):
        validate_structure(make_plan(durations=(6.0,), edits=edits))


def test_reverse_runs_before_the_upscale(tmp_path):
    plan = make_plan(edits=[Edit(op="reverse", scenes=["s1"])])
    text = graph(build_commands(plan, CLIPS, {}, tmp_path, OUT)[0])
    assert text.index(",reverse") < text.index("scale=1080:1920")
