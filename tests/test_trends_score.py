import re
from datetime import datetime, timezone

from keira.trends.models import SampleVideo, TrendSignal
from keira.trends.score import build_ideas

NOW = datetime(2026, 11, 8, 1, 0, tzinfo=timezone.utc)


def sig(key="summer", country="US", platform="tiktok", kind="hashtag", title=None,
        growth=None, videos=None):
    return TrendSignal(
        platform=platform, country=country, kind=kind, key=key,
        title=title or key, views=None, likes=None, comments=None, shares=None,
        posts_7d=None, growth_7d=growth, sample_videos=videos or [], seen_at=NOW,
    )


def vid(url, views=1000, likes=0, comments=0, shares=0):
    return SampleVideo(url=url, download_url=None, views=views, likes=likes,
                       comments=comments, shares=shares)


def test_same_hashtag_in_three_countries_merges():
    ideas = build_ideas([sig(country=c) for c in ("US", "DE", "KR")], ig_available=True)
    assert len(ideas) == 1
    assert ideas[0].countries == ["DE", "KR", "US"]
    assert set(ideas[0].regions) == {"asia", "europe", "us"}


def test_accented_hashtags_merge():
    ideas = build_ideas(
        [sig(key="été", country="FR", title="#Été"),
         sig(key="ete", country=None, platform="instagram", title="ete")],
        ig_available=True,
    )
    assert len(ideas) == 1
    assert ideas[0].platforms == ["instagram", "tiktok"]
    assert ideas[0].title == "#Été"


def test_different_keys_stay_separate():
    ideas = build_ideas([sig(key="a"), sig(key="b")], ig_available=True)
    assert len(ideas) == 2


def test_sounds_merge_across_platforms_by_title_only():
    ideas = build_ideas(
        [sig(key="sound:1", kind="sound", title="Cool Song"),
         sig(key="sound:ig9", kind="sound", platform="instagram", country=None, title="cool song"),
         sig(key="sound:2", kind="sound", title="Other")],
        ig_available=True,
    )
    assert len(ideas) == 2
    assert {tuple(i.platforms) for i in ideas} == {("instagram", "tiktok"), ("tiktok",)}


def test_video_signals_stay_separate_keyed_by_url():
    ideas = build_ideas(
        [sig(key="https://t.co/a", kind="video"), sig(key="https://t.co/b", kind="video")],
        ig_available=True,
    )
    assert len(ideas) == 2
    assert all(i.id.startswith("video-") and len(i.id) <= 60 for i in ideas)
    assert len({i.id for i in ideas}) == 2


def test_id_is_url_safe_and_bounded():
    idea = build_ideas([sig(key="Été Çok Güzel!" * 10)], ig_available=True)[0]
    assert len(idea.id) <= 60
    assert set(idea.id) <= set("abcdefghijklmnopqrstuvwxyz0123456789-")


def test_spread_full_at_five_countries_two_regions():
    ideas = build_ideas([sig(country=c) for c in ("US", "DE", "FR", "KR", "JP")], ig_available=True)
    assert ideas[0].score_parts["spread"] == 30


def test_single_country_spread():
    idea = build_ideas([sig()], ig_available=True)[0]
    assert abs(idea.score_parts["spread"] - 4.2) < 1e-9


def test_platform_scores():
    both = build_ideas([sig(), sig(platform="instagram", country=None)], ig_available=True)[0]
    assert both.score_parts["platform"] == 20
    assert build_ideas([sig()], ig_available=False)[0].score_parts["platform"] == 10
    assert build_ideas([sig()], ig_available=True)[0].score_parts["platform"] == 0


def test_growth_lifecycle_thresholds():
    for g, life, pts in [(0.5, "rising", 25), (0.0, "peak", 12.5), (-0.3, "declining", 5)]:
        idea = build_ideas([sig(growth=g)], ig_available=True)[0]
        assert idea.lifecycle == life
        assert idea.score_parts["growth"] == pts


def test_growth_none_is_unknown_and_neutral():
    idea = build_ideas([sig(growth=None)], ig_available=True)[0]
    assert idea.lifecycle == "unknown"
    assert idea.score_parts["growth"] is None
    assert idea.score == round(4.2 + 0 + 12.5 + 12.5, 1)


def test_growth_uses_median_of_non_none():
    idea = build_ideas(
        [sig(country="US", growth=0.5), sig(country="DE", growth=None), sig(country="FR", growth=-0.3),
         sig(country="IT", growth=0.4)],
        ig_available=True,
    )[0]
    assert idea.lifecycle == "rising"


def test_engagement_caps_at_25():
    idea = build_ideas([sig(videos=[vid("u1", views=100, likes=100, shares=50)])], ig_available=True)[0]
    assert idea.score_parts["engagement"] == 25


def test_engagement_scales_and_dedupes_by_url():
    v = vid("u1", views=1000, likes=60, comments=15, shares=0)  # er 0.075 -> 12.5
    idea = build_ideas([sig(country="US", videos=[v]), sig(country="DE", videos=[v])], ig_available=True)[0]
    assert abs(idea.score_parts["engagement"] - 12.5) < 1e-9


def test_missing_data_is_neutral_not_zero():
    idea = build_ideas([sig(videos=[vid("u", views=0)])], ig_available=True)[0]
    assert idea.score_parts["growth"] is None
    assert idea.score_parts["engagement"] is None
    assert idea.score == round(4.2 + 0 + 12.5 + 12.5, 1)


def test_sorted_by_score_desc_and_nothing_dropped():
    signals = [sig(key="weak", country="US")] + [sig(key="strong", country=c, growth=0.5)
                                                   for c in ("US", "DE", "KR")] + [sig(key="mid", growth=0.0)]
    ideas = build_ideas(signals, ig_available=True)
    assert len(ideas) == 3
    assert [i.title for i in ideas][0] == "strong"
    assert [i.score for i in ideas] == sorted((i.score for i in ideas), reverse=True)


def test_title_is_most_common_ties_first_seen():
    ideas = build_ideas(
        [sig(title="B", country="US"), sig(title="A", country="DE"), sig(title="A", country="FR")],
        ig_available=True,
    )
    assert ideas[0].title == "A"
    ideas = build_ideas([sig(title="B", country="US"), sig(title="A", country="DE")], ig_available=True)
    assert ideas[0].title == "B"


def _snd(key, title, platform="tiktok", country="US"):
    return sig(key=key, kind="sound", title=title, platform=platform,
               country=country if platform == "tiktok" else None)


def test_same_platform_sounds_with_equal_title_stay_separate():
    assert len(build_ideas([_snd("sound:1", "Hit", country="US"), _snd("sound:2", "Hit", country="DE")],
                           ig_available=True)) == 2


def test_cross_platform_specific_title_merges():
    ideas = build_ideas([_snd("sound:1", "Hit"), _snd("sound:i1", "hit", "instagram")], ig_available=True)
    assert len(ideas) == 1


def test_generic_original_sounds_never_title_merge():
    ideas = build_ideas([_snd("sound:1", "original sound"), _snd("sound:2", "original sound", country="DE")],
                        ig_available=True)
    assert len(ideas) == 2
    ideas = build_ideas([_snd("sound:1", "original sound"), _snd("sound:i1", "original audio", "instagram")],
                        ig_available=True)
    assert len(ideas) == 2
    ideas = build_ideas([_snd("sound:1", "original sound"), _snd("sound:i1", "original sound", "instagram")],
                        ig_available=True)
    assert len(ideas) == 2


def test_sounds_with_empty_normalized_title_never_title_merge():
    ideas = build_ideas([_snd("sound:1", " "), _snd("sound:i1", "#", "instagram")], ig_available=True)
    assert len(ideas) == 2


def test_non_ascii_ids_differ_and_are_order_stable():
    a, b = sig(key="한국"), sig(key="日本")
    fwd = {i.title: i.id for i in build_ideas([a, b], ig_available=True)}
    rev = {i.title: i.id for i in build_ideas([b, a], ig_available=True)}
    assert fwd == rev
    assert fwd["한국"] != fwd["日本"]


def test_merged_accent_ids_are_order_independent():
    a = sig(key="#été", country="FR")
    b = sig(key="ete", country="DE")
    assert build_ideas([a, b], ig_available=True)[0].id == build_ideas([b, a], ig_available=True)[0].id


def test_long_video_urls_with_shared_prefix_get_distinct_ids():
    base = "https://www.tiktok.com/@someone/video/" + "1" * 40
    ideas = build_ideas([sig(key=base + "1", kind="video"), sig(key=base + "2", kind="video")],
                        ig_available=True)
    ids = [i.id for i in ideas]
    assert len(set(ids)) == 2
    assert all(re.fullmatch(r"[a-z0-9-]{1,60}", i) for i in ids)
