import math
import subprocess
import time
from pathlib import Path

import httpx

from keira.fal_gateway import GatewayError
from keira.trends.models import SampleVideo


class MediaError(Exception):
    pass


def download(
    url: str, dest: Path, *, client: httpx.Client | None = None, max_bytes: int = 80_000_000,
    max_seconds: float = 120.0, headers: dict[str, str] | None = None,
) -> Path:
    """Stream url to dest, refusing anything over max_bytes; never leaves a partial file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    own = client is None
    deadline = time.monotonic() + max_seconds
    http = client or httpx.Client(follow_redirects=True, timeout=60)
    try:
        with http.stream("GET", url, headers=headers) as response:
            response.raise_for_status()
            declared = response.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise MediaError(f"video too large: {declared} bytes")
            written = 0
            with dest.open("wb") as handle:
                for chunk in response.iter_bytes():
                    if time.monotonic() > deadline:
                        raise MediaError(f"download exceeded {max_seconds}s")
                    written += len(chunk)
                    if written > max_bytes:
                        raise MediaError(f"video exceeds {max_bytes} bytes")
                    handle.write(chunk)
    except MediaError:
        dest.unlink(missing_ok=True)
        raise
    except (httpx.HTTPError, OSError) as exc:
        dest.unlink(missing_ok=True)
        raise MediaError(f"download failed: {exc}") from exc
    finally:
        if own:
            http.close()
    return dest


def extract_frames(video: Path, out_dir: Path, n: int = 5, *, run=subprocess.run) -> list[Path]:
    """Write n evenly spaced frames as frame_{i}.jpg; removes partial output on failure."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    try:
        probe = run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video)],
            capture_output=True, text=True, check=False, timeout=30,
        )
        if probe.returncode != 0:
            raise MediaError(f"ffprobe failed: {probe.stderr}")
        try:
            duration = float(str(probe.stdout).strip())
        except ValueError as exc:
            raise MediaError(f"unreadable duration: {probe.stdout!r}") from exc
        if not math.isfinite(duration) or duration <= 0:
            raise MediaError("video has no duration")
        for i in range(n):
            t = round(duration * (2 * i + 1) / (2 * n), 3)
            target = out_dir / f"frame_{i}.jpg"
            written.append(target)
            result = run(
                ["ffmpeg", "-nostdin", "-y", "-ss", str(t), "-i", str(video), "-frames:v", "1",
                 "-vf", "scale=720:-2", str(target)],
                capture_output=True, text=True, check=False, timeout=60,
            )
            if result.returncode != 0 or not target.exists():
                raise MediaError(f"ffmpeg failed on frame {i}: {result.stderr}")
    except MediaError:
        _cleanup(written)
        raise
    except (OSError, subprocess.TimeoutExpired) as exc:
        _cleanup(written)
        raise MediaError(f"ffmpeg unavailable or timed out: {exc}") from exc
    return written


def _cleanup(paths: list[Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)


def transcript(sample: SampleVideo, video: Path, fal) -> str | None:
    if sample.subtitle:
        return sample.subtitle
    try:
        url = fal.upload(video)
        result = fal.run("trends_transcribe", {"audio_url": url})
    except GatewayError:
        return None
    text = result.get("text") if isinstance(result, dict) else None
    return text if isinstance(text, str) and text else None
