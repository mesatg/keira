from datetime import date, time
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
    "trends_transcribe": "fal-ai/whisper",
}

# Estimated USD price per call.
PRICES_USD = {"reference_edit": 0.04, "lora_train": 2.00, "lora_render": 0.035, "trends_transcribe": 0.01}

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

# Weekly reels trend research (Apify). TREND_COUNTRIES maps country code -> region.
TREND_COUNTRIES = {
    "US": "us",
    "GB": "europe",
    "DE": "europe",
    "FR": "europe",
    "IT": "europe",
    "ES": "europe",
    "NL": "europe",
    "SE": "europe",
    "NO": "europe",
    "DK": "europe",
    "TR": "europe",
    "KR": "asia",
    "JP": "asia",
}
TREND_IG_HASHTAGS = [
    "grwm",
    "outfittransition",
    "koreanstyle",
    "ootd",
    "pov",
    "fashiontok",
    "outfitideas",
    "dayinmylife",
    "thrifthaul",
    "streetstyle",
]
TREND_ANALYZE_TOP = 18
TREND_WEEKLY_LIMIT_USD = 20.0

APIFY_BASE = "https://api.apify.com/v2"
APIFY_ACTORS = {
    "tiktok_trends": "automation-lab/tiktok-trends-scraper",
    "tiktok_videos": "clockworks/tiktok-scraper",
    "ig_hashtag": "apify/instagram-hashtag-scraper",
}
APIFY_LIMITS = {
    "tiktok_hashtags": 20,
    "tiktok_sounds": 15,
    "tiktok_videos": 15,
    "ig_per_hashtag": 30,
    "samples_per_idea": 3,
}
# USD per result, Free-plan rates, read 2026-11-06 from
# https://apify.com/automation-lab/tiktok-trends-scraper (Free 0.015/item now; from 2026-11-21 0.0062
# Explore / 0.002 Creative Center rows; current higher rate kept as the conservative estimate),
# https://apify.com/clockworks/tiktok-scraper (only the headline "from 1.70/1000" is readable and the
# /pricing page gave no per-tier figure; 0.003 is a conservative guess above it),
# https://apify.com/apify/instagram-hashtag-scraper (Free plan 2.60/1000).
# tiktok_video_download: per-video charge of clockworks' shouldDownloadVideos add-on. Its pricing tab
# gave no figure (2026-11-06); 0.002 is a placeholder, verify at go-live.
APIFY_UNIT_USD = {
    "tiktok_trends": 0.015,
    "tiktok_videos": 0.003,
    "tiktok_video_download": 0.002,
    "ig_hashtag": 0.0026,
}
# Per-run start fee of the tiktok_trends actor (automation-lab/tiktok-trends-scraper, 2026-11-06).
APIFY_RUN_START_USD = 0.05


class Settings(BaseSettings):
    """Environment variables take precedence over the .env file."""

    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    fal_key: str = ""
    anthropic_api_key: str = ""
    elevenlabs_api_key: str = ""
    kei_voice_id: str = ""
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
    apify_token: str = ""
    publish_posts: bool = False
    # No story planning, story messages or story insights before this date (posts still publish).
    stories_paused_until: date | None = None

# Reels production limits.
REEL_CAP_USD = 5.0
REEL_PLAN_MAX_USD = 3.5
REEL_MAX_SECONDS = 60
REEL_SCENE_ATTEMPTS = 3
REEL_QA_EST_USD = 0.05
REEL_PLAN_EST_USD = 0.35  # one high-effort planning call can cost this much
REEL_RESERVE_USD = 0.20
