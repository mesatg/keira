import unicodedata
from datetime import datetime

from keira.trends.models import SampleVideo, TrendSignal


def normalize_key(text: str) -> str:
    text = text.lower().replace("#", "")
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).strip()


def _int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _float(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _sum(values: list[int | None]) -> int | None:
    present = [v for v in values if v is not None]
    return sum(present) if present else None


def _tiktok_video(item: dict) -> SampleVideo | None:
    url = _text(item.get("videoUrl"))
    if not url:
        return None
    return SampleVideo(
        url=url,
        download_url=None,
        views=_int(item.get("playCount")),
        likes=_int(item.get("likeCountVideo")),
        comments=_int(item.get("commentCount")),
        shares=_int(item.get("shareCount")),
        caption=_text(item.get("videoDesc")),
    )


def _tiktok_signal(item: dict, country: str, now: datetime) -> TrendSignal | None:
    kind = item.get("type")
    title = _text(item.get("name"))
    fields: dict = dict(
        platform="tiktok",
        country=country,
        views=None,
        likes=None,
        comments=None,
        shares=None,
        posts_7d=None,
        growth_7d=None,
        sample_videos=[],
        seen_at=now,
    )
    if kind == "hashtag":
        key = normalize_key(title)
        if not key:
            return None
        period = item.get("period")
        weekly = period is None or period == 7
        momentum = _float(item.get("momentumPct"))
        fields.update(
            kind="hashtag",
            key=key,
            title=title,
            views=_int(item.get("videoViews")),
            posts_7d=_int(item.get("publishedVideoCount")) if weekly else None,
            # momentumPct is a percentage; growth_7d is a fraction (0.05 = +5 %)
            growth_7d=momentum / 100 if weekly and momentum is not None else None,
        )
    elif kind == "sound":
        sound_id = item.get("soundId")
        if sound_id in (None, ""):
            return None
        fields.update(kind="sound", key=f"sound:{sound_id}", title=title)
        # exampleVideoUrl is a video using the sound; it seeds the sample fetch (postURLs)
        example = _text(item.get("exampleVideoUrl"))
        if example:
            fields["sample_videos"] = [
                SampleVideo(url=example, download_url=None, views=None, likes=None, comments=None, shares=None)
            ]
    elif kind == "video":
        video = _tiktok_video(item)
        if video is None:
            return None
        fields.update(
            kind="video",
            key=video.url,
            title=title or video.caption,
            views=video.views,
            likes=video.likes,
            comments=video.comments,
            shares=video.shares,
            sample_videos=[video],
        )
    else:
        return None
    return TrendSignal(**fields)


def from_tiktok_trends(items: list[dict], country: str, now: datetime) -> list[TrendSignal]:
    """Map one country's mixed actor output; kinds with no rows are simply no data."""
    signals = []
    for item in items:
        try:
            signal = _tiktok_signal(item, country, now)
        except (AttributeError, TypeError, ValueError):
            continue
        if signal is not None:
            signals.append(signal)
    return signals


def from_tiktok_samples(items: list[dict]) -> list[SampleVideo]:
    videos = []
    for item in items:
        try:
            url = _text(item.get("webVideoUrl"))
            if not url:
                continue
            media = item.get("mediaUrls")
            download = _text(media[0]) if isinstance(media, list) and media else ""
            videos.append(
                SampleVideo(
                    url=url,
                    download_url=download or None,
                    views=_int(item.get("playCount")),
                    likes=_int(item.get("diggCount")),
                    comments=_int(item.get("commentCount")),
                    shares=_int(item.get("shareCount")),
                    caption=_text(item.get("text")),
                )
            )
        except (AttributeError, TypeError, ValueError):
            continue
    return videos


def from_instagram(items: list[dict], hashtag: str, now: datetime) -> list[TrendSignal]:
    videos = []
    seen_urls: set[str] = set()
    for item in items:
        try:
            url = _text(item.get("url"))
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            views = _int(item.get("videoPlayCount"))
            if views is None:
                views = _int(item.get("igPlayCount"))
            videos.append(
                SampleVideo(
                    url=url,
                    download_url=_text(item.get("videoUrl")) or None,
                    views=views,
                    likes=_int(item.get("likesCount")),
                    comments=_int(item.get("commentsCount")),
                    shares=_int(item.get("sharesCount")),
                    caption=_text(item.get("caption")),
                )
            )
        except (AttributeError, TypeError, ValueError):
            continue
    key = normalize_key(hashtag)
    if not videos or not key:
        return []
    return [
        TrendSignal(
            platform="instagram",
            country=None,
            kind="hashtag",
            key=key,
            title=hashtag.strip(),
            views=_sum([v.views for v in videos]),
            likes=_sum([v.likes for v in videos]),
            comments=_sum([v.comments for v in videos]),
            shares=_sum([v.shares for v in videos]),
            posts_7d=None,
            growth_7d=None,
            sample_videos=videos,
            seen_at=now,
        )
    ]
