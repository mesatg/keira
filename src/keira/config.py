from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]

REFERENCE_IMAGE = ROOT / "references/keira-reference.webp"
CHARACTER_FILE = ROOT / "character/keira.yaml"
LORA_FILE = ROOT / "models/keira_lora.json"

ENDPOINTS = {
    "reference_edit": "fal-ai/flux-pro/kontext",
    "lora_train": "fal-ai/flux-lora-fast-training",
    "lora_render": "fal-ai/flux-lora",
}

# Estimated USD price per call.
PRICES_USD = {"reference_edit": 0.04, "lora_train": 2.00, "lora_render": 0.035}

CLAUDE_MODEL = "claude-opus-5-5"
# USD per million tokens.
CLAUDE_PRICES = {"input_per_mtok": 4.0, "output_per_mtok": 20.0}


class Settings(BaseSettings):
    """Environment variables take precedence over the .env file."""

    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    fal_key: str = ""
    anthropic_api_key: str = ""
    data_dir: Path = ROOT / "data"
