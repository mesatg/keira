import json
from datetime import UTC, datetime
from pathlib import Path

from keira.trends.sources import (
    from_instagram,
    from_tiktok_samples,
    from_tiktok_trends,
    normalize_key,
)

FIX = Path(__file__).parent / "fixtures" / "trends"
NOW = datetime(2026, 11, 8, 1, 0, tzinfo=UTC)


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def test_normalize_key():
    assert normalize_key("#Été") == normalize_key("ete") == "ete"
    assert normalize_key("  #GRWM ") == "grwm"


def test_tiktok_hashtag_fixture_maps_fields():
    [s] = from_tiktok_trends([load("tiktok_hashtag.json")], "US", NOW)
    assert (s.platform, s.kind, s.country, s.key) == ("tiktok", "hashtag", "US", "example")
    assert s.title == "#example"
    assert (s.views, s.posts_7d, s.growth_7d) == (100000000, 50000, 0.05)
    assert s.likes is None and s.sample_videos == [] and s.seen_at == NOW


def test_tiktok_sound_key_uses_sound_id():
    [s] = from_tiktok_trends([load("tiktok_sound.json")], "US", NOW)
    assert s.kind == "sound"
    assert s.key == "sound:7000000000000000000"


def test_tiktok_sound_example_video_becomes_sample():
    [s] = from_tiktok_trends([load("tiktok_sound.json")], "US", NOW)
    [v] = s.sample_videos
    assert v.url == "https://www.tiktok.com/@user/video/7000000000000000001"
    assert v.download_url is None and v.views is None


def test_tiktok_sound_without_example_has_no_samples():
    item = load("tiktok_sound.json")
    del item["exampleVideoUrl"]
    [s] = from_tiktok_trends([item], "US", NOW)
    assert s.sample_videos == []
    assert s.title == "Track Title"


def test_tiktok_video_key_is_url_and_sample():
    [s] = from_tiktok_trends([load("tiktok_video.json")], "US", NOW)
    url = "https://www.tiktok.com/@user/video/7000000000000000000"
    assert (s.kind, s.key) == ("video", url)
    assert (s.views, s.likes, s.comments, s.shares) == (1000000, 50000, 1200, 900)
    assert [v.url for v in s.sample_videos] == [url]
    assert s.sample_videos[0].download_url is None


def test_tiktok_missing_fields_are_none():
    item = {"type": "hashtag", "name": "#Bare"}
    [s] = from_tiktok_trends([item], "DE", NOW)
    assert s.key == "bare"
    assert s.views is None and s.posts_7d is None and s.growth_7d is None


def test_tiktok_non_weekly_period_drops_posts_and_growth():
    item = {**load("tiktok_hashtag.json"), "period": 30}
    [s] = from_tiktok_trends([item], "US", NOW)
    assert s.views == 100000000
    assert s.posts_7d is None and s.growth_7d is None


def test_tiktok_empty_country_run_is_no_data():
    assert from_tiktok_trends([], "NL", NOW) == []


def test_tiktok_samples_map_clockworks_item():
    [v] = from_tiktok_samples([load("tiktok_sample.json")])
    assert v.url.endswith("/video/7543693751290481942")
    assert v.download_url.endswith(".mp4")
    assert (v.views, v.likes, v.comments, v.shares) == (145900, 23400, 46, 145)
    assert v.caption.startswith("ootd") and v.subtitle is None


def test_tiktok_samples_empty_media_urls_gives_none():
    item = {**load("tiktok_sample.json"), "mediaUrls": []}
    assert from_tiktok_samples([item])[0].download_url is None


def test_instagram_groups_reels_under_hashtag():
    reel = load("ig_reel.json")
    reels = [
        reel,
        {**reel, "url": "https://www.instagram.com/p/B/"},
        {**reel, "url": "https://www.instagram.com/p/C/", "videoUrl": None,
         "videoPlayCount": None, "igPlayCount": None},
    ]
    [s] = from_instagram(reels, "#OOTD", NOW)
    assert (s.platform, s.kind, s.country, s.key) == ("instagram", "hashtag", None, "ootd")
    assert len(s.sample_videos) == 3
    assert s.views == 2133 * 2
    assert s.likes == 289 * 3 and s.shares == 17 * 3
    assert s.sample_videos[0].download_url.endswith("example.mp4")
    assert s.sample_videos[2].download_url is None


def test_instagram_duplicate_urls_counted_once():
    reel = load("ig_reel.json")
    [s] = from_instagram([reel, dict(reel)], "ootd", NOW)
    assert len(s.sample_videos) == 1 and s.views == 2133


def test_instagram_no_reels_is_no_data():
    assert from_instagram([], "ootd", NOW) == []


def test_malformed_item_is_skipped():
    items = [{}, load("tiktok_hashtag.json"), {"type": "hashtag", "name": 5}]
    assert [s.key for s in from_tiktok_trends(items, "US", NOW)] == ["example"]
    assert len(from_tiktok_samples([{}, load("tiktok_sample.json")])) == 1
    assert len(from_instagram([{}, load("ig_reel.json")], "ootd", NOW)[0].sample_videos) == 1
