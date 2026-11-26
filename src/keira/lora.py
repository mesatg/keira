import json
import os
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from keira.config import LORA_FILE
from keira.fal_gateway import GatewayError

MIN_IMAGES = 15
MAX_IMAGES = 60


class LoraInfo(BaseModel):
    url: str
    trigger_word: str
    trained_at: datetime
    image_count: int


def train_lora(
    gateway, train_dir: Path, trigger_word: str, lora_file: Path = LORA_FILE, *, force: bool = False
) -> LoraInfo:
    if Path(lora_file).exists() and not force:
        raise FileExistsError(
            f"{lora_file} already exists; training is paid, `--force` retrains"
        )
    pngs = sorted(Path(train_dir).glob("*.png"))
    if not MIN_IMAGES <= len(pngs) <= MAX_IMAGES:
        raise ValueError(
            f"training set must have {MIN_IMAGES} to {MAX_IMAGES} images, found {len(pngs)}"
        )
    missing = [p.with_suffix(".txt").name for p in pngs if not p.with_suffix(".txt").is_file()]
    if missing:
        raise ValueError(f"missing captions: {', '.join(missing)}")

    with tempfile.TemporaryDirectory() as tmp:
        zip_path = Path(tmp) / "keira_train.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for png in pngs:
                zf.write(png, png.name)
                caption = png.with_suffix(".txt")
                zf.write(caption, caption.name)
        url = gateway.upload(zip_path)

    result = gateway.run(
        "lora_train",
        {
            "images_data_url": url,
            "trigger_word": trigger_word,
            "steps": 1000,
            "create_masks": True,
        },
    )
    try:
        lora_url = result["diffusers_lora_file"]["url"]
    except (KeyError, TypeError):
        keys = sorted(result) if isinstance(result, dict) else type(result).__name__
        raw = json.dumps(result, default=str)[:2000]
        raise GatewayError(f"unexpected training result: keys={keys} raw={raw}") from None

    print(f"trained LoRA: {lora_url}", file=sys.stderr)
    info = LoraInfo(
        url=lora_url,
        trigger_word=trigger_word,
        trained_at=datetime.now(timezone.utc),
        image_count=len(pngs),
    )
    lora_file = Path(lora_file)
    lora_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = lora_file.with_name(lora_file.name + ".tmp")
    tmp_file.write_text(info.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp_file, lora_file)
    return info


def load_lora(lora_file: Path = LORA_FILE) -> LoraInfo:
    lora_file = Path(lora_file)
    if not lora_file.is_file():
        raise FileNotFoundError("run `keira lora train` first")
    return LoraInfo.model_validate_json(lora_file.read_text(encoding="utf-8"))
