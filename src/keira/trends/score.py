"""Merge trend signals into ideas and score them."""

import hashlib
import re
from collections import Counter
from statistics import median

from keira.config import TREND_COUNTRIES
from keira.trends.models import TrendIdea, TrendSignal
from keira.trends.sources import normalize_key

_ID_MAX = 60


def _norm(group: list[TrendSignal]) -> str:
    return min(normalize_key(s.key) for s in group)


def _make_id(kind: str, nkey: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", nkey).strip("-")
    base = f"{kind}-{slug}" if slug else kind
    if slug == nkey and len(base) <= _ID_MAX:
        return base
    digest = hashlib.sha1(f"{kind}:{nkey}".encode("utf-8")).hexdigest()[:8]
    return f"{base[:_ID_MAX - 9].rstrip('-')}-{digest}"


def _group(signals: list[TrendSignal]) -> list[list[TrendSignal]]:
    """Group by (kind, key). Sounds also join a group of another platform with an
    equal non-empty normalized title, except generic "original ..." titles."""
    groups: dict[tuple[str, str], list[TrendSignal]] = {}
    sound_titles: dict[str, tuple[str, str]] = {}
    for s in signals:
        if s.kind == "hashtag":
            gk = (s.kind, normalize_key(s.key))
        else:
            gk = (s.kind, s.key)
        if s.kind == "sound" and gk not in groups:
            title_key = normalize_key(s.title)
            if title_key and not title_key.startswith("original"):
                target = sound_titles.get(title_key)
                if target is not None and s.platform not in {x.platform for x in groups[target]}:
                    gk = target
                else:
                    sound_titles.setdefault(title_key, gk)
        groups.setdefault(gk, []).append(s)
    return list(groups.values())


def _engagement_rate(group: list[TrendSignal]) -> float | None:
    seen: set[str] = set()
    rates = []
    for s in group:
        for v in s.sample_videos:
            if v.url in seen:
                continue
            seen.add(v.url)
            if not v.views or v.views <= 0:
                continue
            if v.likes is None and v.comments is None and v.shares is None:
                continue
            interactions = (v.likes or 0) + (v.comments or 0) + 2 * (v.shares or 0)
            rates.append(interactions / v.views)
    return median(rates) if rates else None


def _build(group: list[TrendSignal], *, ig_available: bool) -> TrendIdea:
    first = group[0]
    countries = sorted({s.country for s in group if s.country})
    regions = sorted({TREND_COUNTRIES[c] for c in countries if c in TREND_COUNTRIES})
    platforms = sorted({s.platform for s in group})

    spread = 30 * (0.7 * min(len(countries), 5) / 5 + 0.3 * (1 if len(regions) >= 2 else 0))
    if len(platforms) >= 2:
        platform = 20.0
    else:
        platform = 10.0 if not ig_available else 0.0

    growths = [s.growth_7d for s in group if s.growth_7d is not None]
    if not growths:
        growth_part, growth, lifecycle = None, 12.5, "unknown"
    else:
        g = median(growths)
        if g >= 0.2:
            growth, lifecycle = 25.0, "rising"
        elif g > -0.1:
            growth, lifecycle = 12.5, "peak"
        else:
            growth, lifecycle = 5.0, "declining"
        growth_part = growth

    er = _engagement_rate(group)
    engage = 12.5 if er is None else 25 * min(er / 0.15, 1)
    engage_part = None if er is None else engage

    titles = Counter(s.title for s in group)
    best = max(titles.values())
    title = next(s.title for s in group if titles[s.title] == best)

    return TrendIdea(
        id=_make_id(first.kind, _norm(group)),
        title=title,
        kind=first.kind,
        signals=group,
        countries=countries,
        regions=regions,
        platforms=platforms,
        score=round(spread + platform + growth + engage, 1),
        score_parts={"spread": round(spread, 1), "platform": platform,
                     "growth": growth_part,
                     "engagement": None if engage_part is None else round(engage_part, 1)},
        lifecycle=lifecycle,
    )


def build_ideas(signals: list[TrendSignal], *, ig_available: bool) -> list[TrendIdea]:
    groups = sorted(_group(signals), key=lambda g: (g[0].kind, _norm(g)))
    ideas = [_build(g, ig_available=ig_available) for g in groups]
    seen: set[str] = set()
    for idea in ideas:  # groups are sorted, so collision suffixes are order-independent
        base, n = idea.id, 2
        while idea.id in seen:
            suffix = f"-{n}"
            idea.id = base[:_ID_MAX - len(suffix)] + suffix
            n += 1
        seen.add(idea.id)
    return sorted(ideas, key=lambda i: i.score, reverse=True)
