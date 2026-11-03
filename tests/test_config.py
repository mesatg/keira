from datetime import time

from keira import config
from keira.config import ROOT, Settings

NEW_KEYS = {
    "IG_ACCESS_TOKEN": "ig_access_token",
    "IG_USER_ID": "ig_user_id",
    "WA_TOKEN": "wa_token",
    "WA_PHONE_NUMBER_ID": "wa_phone_number_id",
    "WA_TO": "wa_to",
    "WA_VERIFY_TOKEN": "wa_verify_token",
    "META_APP_SECRET": "meta_app_secret",
    "PUBLIC_BASE_URL": "public_base_url",
    "ADMIN_TOKEN": "admin_token",
}


def test_env_vars_populate_meta_fields(monkeypatch):
    for key in NEW_KEYS:
        monkeypatch.setenv(key, f"v-{key}")
    monkeypatch.setenv("PUBLISH_POSTS", "true")
    s = Settings()
    for key, field in NEW_KEYS.items():
        assert getattr(s, field) == f"v-{key}"
    assert s.publish_posts is True


def test_defaults_empty_and_publish_posts_off(monkeypatch):
    for key in [*NEW_KEYS, "PUBLISH_POSTS"]:
        monkeypatch.delenv(key, raising=False)
    s = Settings(_env_file=None)
    assert all(getattr(s, f) == "" for f in NEW_KEYS.values())
    assert s.publish_posts is False


def test_env_example_lists_every_new_key_empty():
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    for key in NEW_KEYS:
        assert f"{key}=" in lines


def test_meta_constants():
    assert config.IG_API_VERSION == "v24.0"
    assert config.IG_BASE == "https://graph.instagram.com"
    assert config.WA_BASE == "https://graph.facebook.com"
    assert config.WA_API_VERSION == "v24.0"
    assert config.TR_PRODUCE == time(7, 0)
    assert config.TR_MORNING == time(10, 0)
    assert config.TR_REMINDER == time(16, 0)
    assert config.IG_QUOTA_STOP_RATIO == 0.9
