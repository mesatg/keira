import subprocess
from pathlib import Path

import httpx
import pytest

from keira.fal_gateway import GatewayError
from keira.trends.media import MediaError, download, extract_frames, transcript
from keira.trends.models import SampleVideo
from fakes import FakeGateway


def _sample(subtitle: str | None = None) -> SampleVideo:
    return SampleVideo(
        url="https://x/v", download_url="https://x/v.mp4", views=1, likes=1,
        comments=0, shares=0, subtitle=subtitle,
    )


class FakeRun:
    def __init__(self, duration: str = "10.0", fail_on_frame: int | None = None):
        self.duration = duration
        self.fail_on_frame = fail_on_frame
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append([str(a) for a in argv])
        if argv[0] == "ffprobe":
            return subprocess.CompletedProcess(argv, 0, stdout=self.duration, stderr="")
        frames = [c for c in self.calls if c[0] == "ffmpeg"]
        if self.fail_on_frame is not None and len(frames) - 1 == self.fail_on_frame:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="boom")
        Path(argv[-1]).write_bytes(b"jpg")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")


def _ss_values(run: FakeRun) -> list[float]:
    return [float(c[c.index("-ss") + 1]) for c in run.calls if c[0] == "ffmpeg"]


def test_extract_frames_spaced_evenly(tmp_path):
    run = FakeRun()
    out = tmp_path / "frames"
    frames = extract_frames(tmp_path / "v.mp4", out, 5, run=run)
    assert _ss_values(run) == [1.0, 3.0, 5.0, 7.0, 9.0]
    assert [f.name for f in frames] == [f"frame_{i}.jpg" for i in range(5)]
    assert all(f.exists() for f in frames)
    ffmpeg_call = [c for c in run.calls if c[0] == "ffmpeg"][0]
    assert "scale=720:-2" in ffmpeg_call


def test_extract_frames_ffmpeg_failure_raises_media_error(tmp_path):
    run = FakeRun(fail_on_frame=2)
    out = tmp_path / "frames"
    with pytest.raises(MediaError):
        extract_frames(tmp_path / "v.mp4", out, 5, run=run)
    assert list(out.glob("*.jpg")) == []


def test_extract_frames_bad_duration_raises_media_error(tmp_path):
    with pytest.raises(MediaError):
        extract_frames(tmp_path / "v.mp4", tmp_path / "f", 5, run=FakeRun(duration="N/A"))


def test_extract_frames_missing_ffmpeg_raises_media_error(tmp_path):
    def run(argv, **kwargs):
        raise FileNotFoundError("ffprobe")

    with pytest.raises(MediaError):
        extract_frames(tmp_path / "v.mp4", tmp_path / "f", 5, run=run)


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_download_writes_file(tmp_path):
    client = _client(lambda r: httpx.Response(200, content=b"abc"))
    dest = tmp_path / "sub" / "v.mp4"
    assert download("https://x/v.mp4", dest, client=client) == dest
    assert dest.read_bytes() == b"abc"


def test_download_refuses_oversized(tmp_path):
    client = _client(lambda r: httpx.Response(200, headers={"Content-Length": "90000000"}, content=b"x"))
    dest = tmp_path / "v.mp4"
    with pytest.raises(MediaError):
        download("https://x/v.mp4", dest, client=client)
    assert not dest.exists()


def test_download_stops_at_max_bytes_without_header(tmp_path):
    client = _client(lambda r: httpx.Response(200, content=b"x" * 100))
    dest = tmp_path / "v.mp4"
    with pytest.raises(MediaError):
        download("https://x/v.mp4", dest, client=client, max_bytes=50)
    assert not dest.exists()


def test_download_http_error_leaves_no_file(tmp_path):
    client = _client(lambda r: httpx.Response(404))
    dest = tmp_path / "v.mp4"
    with pytest.raises(MediaError):
        download("https://x/v.mp4", dest, client=client)
    assert not dest.exists()


def test_transcript_prefers_subtitle(tmp_path):
    fal = FakeGateway()
    assert transcript(_sample("hi there"), tmp_path / "v.mp4", fal) == "hi there"
    assert fal.calls == []


def test_transcript_uses_whisper_when_no_subtitle(tmp_path):
    fal = FakeGateway([{"text": "hello"}])
    assert transcript(_sample(), tmp_path / "v.mp4", fal) == "hello"
    assert fal.calls == [("trends_transcribe", {"audio_url": "https://fake/v.mp4"})]


def test_transcript_gateway_error_returns_none(tmp_path):
    fal = FakeGateway(fail_on_call=0)
    assert transcript(_sample(), tmp_path / "v.mp4", fal) is None


def test_transcript_upload_error_returns_none(tmp_path):
    class BadUpload(FakeGateway):
        def upload(self, path):
            raise GatewayError("nope")

    assert transcript(_sample(), tmp_path / "v.mp4", BadUpload()) is None


def test_extract_frames_timeout_raises_media_error_and_cleans(tmp_path):
    out = tmp_path / "f"
    inner = FakeRun()

    def run(argv, **kwargs):
        assert kwargs["timeout"] in (30, 60)
        if argv[0] == "ffmpeg" and len([c for c in inner.calls if c[0] == "ffmpeg"]) == 2:
            raise subprocess.TimeoutExpired(argv, 60)
        return inner(argv, **kwargs)

    with pytest.raises(MediaError):
        extract_frames(tmp_path / "v.mp4", out, 5, run=run)
    assert list(out.glob("*.jpg")) == []


def test_extract_frames_rejects_non_finite_duration(tmp_path):
    with pytest.raises(MediaError):
        extract_frames(tmp_path / "v.mp4", tmp_path / "f", 5, run=FakeRun(duration="inf"))


def test_extract_frames_passes_nostdin(tmp_path):
    run = FakeRun()
    extract_frames(tmp_path / "v.mp4", tmp_path / "f", 1, run=run)
    assert "-nostdin" in [c for c in run.calls if c[0] == "ffmpeg"][0]


@pytest.mark.parametrize("result", [{}, {"text": ""}, {"text": None}])
def test_transcript_missing_or_empty_text_returns_none(tmp_path, result):
    assert transcript(_sample(), tmp_path / "v.mp4", FakeGateway([result])) is None


def test_download_deadline_exceeded_leaves_no_file(tmp_path, monkeypatch):
    ticks = iter([0.0, 1.0, 500.0, 501.0])
    monkeypatch.setattr("keira.trends.media.time.monotonic", lambda: next(ticks))
    client = _client(lambda r: httpx.Response(200, content=iter([b"x", b"y", b"z"])))
    dest = tmp_path / "v.mp4"
    with pytest.raises(MediaError):
        download("https://x/v.mp4", dest, client=client, max_seconds=120.0)
    assert not dest.exists()


def test_download_sends_given_headers(tmp_path):
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, content=b"abc")

    download("https://x/v.mp4", tmp_path / "v.mp4", client=_client(handler), headers={"Authorization": "Bearer t"})
    assert seen["auth"] == "Bearer t"
