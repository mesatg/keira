import json
from dataclasses import dataclass, field
from pathlib import Path

from keira.character import Character, Scene, build_prompt
from keira.fal_gateway import GatewayError

V3_PREFIX = (
    "Same woman as in the image: keep her face and hair exactly the same. Her skin is clear with no moles and no "
    "beauty marks. Give her a new pose, expression, outfit and background as described; do not copy any text, signs "
    "or lettering from the original image. "
)
PROMPT_PREFIX = (
    "Same woman as in the image, keep her face, skin, beauty mark and hair exactly the same. "
    "Completely replace the background and clothing; do not copy any text, signs or lettering "
    "from the original image. "
)


@dataclass
class GenerationReport:
    saved: list[Path] = field(default_factory=list)
    skipped: list[Path] = field(default_factory=list)
    failed: list[tuple[int, str]] = field(default_factory=list)


def _write_manifest(path: Path, manifest: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def generate_candidates(
    gateway, character: Character, out_dir: Path, scenes: list[Scene], reference_url: str,
    *, prefix: str = PROMPT_PREFIX,
) -> GenerationReport:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.json"
    manifest: dict = {}
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    report = GenerationReport()

    for i, scene in enumerate(scenes, start=1):
        name = f"candidate_{i:02d}.png"
        final = out_dir / name
        if final.exists():
            report.skipped.append(final)
            continue
        prompt = prefix + build_prompt(character, scene, use_trigger=False)
        try:
            result = gateway.run(
                "reference_edit",
                {
                    "prompt": prompt,
                    "image_url": reference_url,
                    "aspect_ratio": "3:4",
                    "output_format": "png",
                    "safety_tolerance": "2",
                },
            )
            try:
                url = result["images"][0]["url"]
                nsfw = result.get("has_nsfw_concepts", [False])[0]
            except (KeyError, IndexError, TypeError) as e:
                report.failed.append((i, f"malformed result: {e!r}"))
                continue
            if nsfw:
                report.failed.append((i, "nsfw"))
                continue
            tmp = out_dir / f"{name}.part"
            error: GatewayError | None = None
            try:
                for _ in range(2):
                    try:
                        gateway.download(url, tmp)
                        tmp.replace(final)
                        error = None
                        break
                    except GatewayError as e:
                        error = e
            finally:
                tmp.unlink(missing_ok=True)
            if error is not None:
                report.failed.append((i, f"download failed: {url}: {error}"))
                continue
        except GatewayError as e:
            report.failed.append((i, str(e)))
            continue
        manifest[name] = {"prompt": prompt, "scene": scene.model_dump()}
        _write_manifest(manifest_path, manifest)
        report.saved.append(final)
    return report
