from pathlib import Path

from keira.character import Character, Scene, build_prompt
from keira.fal_gateway import GatewayError
from keira.lora import LoraInfo


def render(gateway, character: Character, lora: LoraInfo, scene: Scene, out_path: Path, *, image_size: str = "portrait_4_3"
) -> Path:
    result = gateway.run(
        "lora_render",
        {
            "prompt": build_prompt(character, scene, use_trigger=True),
            "loras": [{"path": lora.url, "scale": 1.0}],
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
