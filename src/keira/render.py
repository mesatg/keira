from pathlib import Path

from keira.character import Character, Scene, build_prompt
from keira.fal_gateway import GatewayError, NsfwRefused
from keira.lora import LoraInfo


def render(gateway, character: Character, lora: LoraInfo, scene: Scene, out_path: Path, *, image_size: str = "portrait_4_3",
           lora_scale: float = 1.0) -> Path:
    """lora_scale below 1 lets the prompt shape more of the picture (other people, build) while keeping her face."""
    result = gateway.run(
        "lora_render",
        {
            "prompt": build_prompt(character, scene, use_trigger=True),
            "loras": [{"path": lora.url, "scale": lora_scale}],
            "image_size": image_size,
            "num_images": 1,
            "output_format": "png",
            "enable_safety_checker": True,
        },
    )
    try:
        url = result["images"][0]["url"]
        nsfw = result.get("has_nsfw_concepts", [False])[0]
    except (KeyError, IndexError, TypeError) as e:
        raise GatewayError(f"malformed result: {e!r}: {result!r}") from e
    if nsfw:
        raise NsfwRefused("nsfw")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".part")
    try:
        gateway.download(url, tmp)
        tmp.replace(out_path)
    except GatewayError as e:
        raise GatewayError(f"download failed: {url}: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)
    return out_path


DEFAULT_MAKEUP = "natural minimal makeup"


def needs_reference_render(scene: Scene) -> bool:
    """Special looks (themed makeup) come out far too faint through the LoRA, which
    only ever saw natural makeup; the reference model renders them natively."""
    return scene.keira_visible and scene.makeup.strip().lower() != DEFAULT_MAKEUP


def render_reference(gateway, scene: Scene, reference_url: str, out_path: Path, *, aspect_ratio: str) -> Path:
    from keira.dataset.generate import PROMPT_PREFIX

    prompt = (
        f"{PROMPT_PREFIX}{scene.framing}. Setting: {scene.setting}, {scene.lighting}. "
        f"She wears {scene.outfit} and {scene.earrings}. Expression and body language: {scene.expression}. "
        f"Makeup, on her own natural skin tone (no face paint): {scene.makeup}. "
        "Keep her slim build and body proportions exactly as in the reference photo. "
        "A candid smartphone photo, natural relaxed moment, realistic, tasteful, non-explicit, no brand names, no logos."
    )
    result = gateway.run(
        "reference_edit",
        {"prompt": prompt, "image_url": reference_url, "aspect_ratio": aspect_ratio,
         "output_format": "png", "safety_tolerance": "2"},
    )
    try:
        url = result["images"][0]["url"]
        nsfw = result.get("has_nsfw_concepts", [False])[0]
    except (KeyError, IndexError, TypeError) as e:
        raise GatewayError(f"malformed result: {e!r}: {result!r}") from e
    if nsfw:
        raise GatewayError("nsfw")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".part")
    try:
        gateway.download(url, tmp)
        tmp.replace(out_path)
    except GatewayError as e:
        raise GatewayError(f"download failed: {url}: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)
    return out_path
