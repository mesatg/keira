from datetime import time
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

IG_API_VERSION = "v24.0"
IG_BASE = "https://graph.instagram.com"
WA_API_VERSION = "v24.0"
WA_BASE = "https://graph.facebook.com"
# Publisher stops and alerts at this share of the account's quota_total.
IG_QUOTA_STOP_RATIO = 0.9

# Europe/Istanbul wall-clock times for the user-facing jobs.
TR_PRODUCE = time(7, 0)
TR_MORNING = time(10, 0)
TR_REMINDER = time(16, 0)


class Settings(BaseSettings):
    """Environment variables take precedence over the .env file."""

    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    fal_key: str = ""
    anthropic_api_key: str = ""
    data_dir: Path = ROOT / "data"

    ig_access_token: str = ""
    ig_user_id: str = ""
    wa_token: str = ""
    wa_phone_number_id: str = ""
    wa_to: str = ""
    wa_verify_token: str = ""
    meta_app_secret: str = ""
    public_base_url: str = ""
    admin_token: str = ""
    publish_posts: bool = False
