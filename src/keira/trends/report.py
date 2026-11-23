"""Weekly trend report: storage under data/trends/<week>/ and the HTML page."""
import re
import secrets
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from urllib.parse import quote, urlparse

from keira.schedule import TR
from keira.store import _atomic_write
from keira.trends.models import TrendIdea, TrendReport

_FRAME_RE = re.compile(r"^frame_\d+\.jpg$")
_ID_RE = re.compile(r"^[a-z0-9-]{1,60}$")
_WEEK_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

PART_LABELS = {"spread": "Yayılım", "platform": "İki platform", "growth": "Büyüme", "engagement": "Etkileşim"}
LIFECYCLE_LABELS = {"rising": "yükseliyor", "peak": "zirvede", "declining": "geç kalındı", "unknown": "bilinmiyor"}
STATUS_LABELS = {"running": "çalışıyor", "done": "tamam", "partial": "kısmi", "failed": "başarısız"}

CSS = """
body{font-family:system-ui,sans-serif;margin:0;background:#f6f4f1;color:#222;line-height:1.45}
.wrap{max-width:760px;margin:0 auto;padding:12px}
h1{font-size:1.4rem}h2{font-size:1.15rem;margin:0 0 6px}
.meta{color:#555;font-size:.9rem}
.card{background:#fff;border-radius:10px;padding:12px;margin:12px 0;box-shadow:0 1px 3px #0002}
.score{font-weight:700}.late{color:#b00020;font-weight:600}
.frames{display:flex;gap:4px;overflow-x:auto}
.frames img{height:140px;border-radius:6px}
dt{font-weight:600;margin-top:6px}dd{margin:0}
.tablewrap{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:.85rem;background:#fff}
td,th{border:1px solid #ddd;padding:4px 6px;text-align:left;vertical-align:top}
a{color:#0b57d0;word-break:break-all}
"""


def trend_week(now_utc: datetime) -> str:
    """The week's name: the TR date of the Sunday on or before now (on Sunday, today's TR date)."""
    d = now_utc.astimezone(TR).date()
    return (d - timedelta(days=(d.weekday() + 1) % 7)).isoformat()


def trends_dir(data_dir: Path, week: str) -> Path:
    return Path(data_dir) / "trends" / week


def save_report(data_dir: Path, report: TrendReport) -> None:
    _atomic_write(trends_dir(data_dir, report.week) / "report.json", report.model_dump_json(indent=2))


def load_report(data_dir: Path, week: str) -> TrendReport | None:
    if not _WEEK_RE.fullmatch(week):
        return None
    path = trends_dir(data_dir, week) / "report.json"
    if not path.exists():
        return None
    try:
        return TrendReport.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # ValidationError is a ValueError
        return None


def list_weeks(data_dir: Path) -> list[str]:
    root = Path(data_dir) / "trends"
    if not root.is_dir():
        return []
    weeks = [p.name for p in root.iterdir() if _WEEK_RE.fullmatch(p.name) and (p / "report.json").exists()]
    return sorted(weeks, reverse=True)


def new_token() -> str:
    return secrets.token_urlsafe(24)


def frame_path(data_dir: Path, week: str, idea_id: str, name: str) -> Path | None:
    if not (_WEEK_RE.fullmatch(week) and _ID_RE.fullmatch(idea_id) and _FRAME_RE.fullmatch(name)):
        return None
    path = trends_dir(data_dir, week) / "frames" / idea_id / name
    return path if path.is_file() else None


def _flags(countries: list[str]) -> str:
    out = []
    for c in countries:
        c = c.upper()
        if len(c) == 2 and c.isalpha():
            out.append("".join(chr(0x1F1E6 + ord(ch) - ord("A")) for ch in c))
        else:
            out.append(escape(c))
    return " ".join(out)


def _life(idea: TrendIdea) -> str:
    return LIFECYCLE_LABELS[idea.lifecycle]


def _links(idea: TrendIdea) -> list[str]:
    seen: list[str] = []
    for sig in idea.signals:
        for v in sig.sample_videos:
            if v.url not in seen:
                seen.append(v.url)
    return seen


def _is_http(url: str) -> bool:
    try:
        return urlparse(url).scheme.lower() in ("http", "https")
    except ValueError:  # malformed scraped URL, e.g. "http://[bad"
        return False


def _link_html(urls: list[str]) -> str:
    out = []
    for n, u in enumerate(urls, 1):
        if _is_http(u):
            out.append(f'<a href="{escape(u, quote=True)}" rel="noopener noreferrer">{n}</a>')
        else:
            out.append(escape(u))  # untrusted scraped data: never a clickable non-http link
    return " ".join(out)


def _parts_html(idea: TrendIdea) -> str:
    items = []
    for key, val in idea.score_parts.items():
        label = escape(PART_LABELS.get(key, key))
        shown = "veri yok" if val is None else f"{val:g}"
        items.append(f"{label}: {shown}")
    return " · ".join(items)


def _card(idea: TrendIdea, week: str, token: str) -> str:
    a = idea.analysis
    assert a is not None
    t = quote(token, safe="")
    base = f"/trends/{quote(week, safe='')}/frames/{quote(idea.id, safe='')}"
    imgs = "".join(
        f'<img loading="lazy" alt="" src="{escape(base + "/" + quote(name, safe=""), quote=True)}?t={t}">'
        for name in idea.frame_names
    )
    lang = "evet" if a.audio.language_bound else "hayır"
    fields = [
        ("Özet", a.summary),
        ("Hook", a.hook),
        ("Yapı", a.structure),
        ("Neden işe yarıyor", a.why_it_works),
        ("Kei versiyonu", a.kei_version),
        ("Ses", f"{a.audio.name} ({a.audio.kind}, dile bağlı: {lang})"),
        ("Üretim", f"{a.production.difficulty}, {a.production.technique}, ~${a.production.est_trial_usd:.2f} deneme"),
        ("Kei uyumu", a.kei_fit),
    ]
    dl = "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in fields)
    note = f'<p class="meta">{escape(idea.analysis_note)}</p>' if idea.analysis_note else ""
    late = ' <span class="late">geç kalındı</span>' if idea.lifecycle == "declining" else ""
    return (
        '<section class="card">'
        f"<h2>{escape(idea.title)}</h2>"
        f'<p><span class="score">Puan: {idea.score:g}</span> ({_parts_html(idea)})</p>'
        f'<p class="meta">Ülkeler: {_flags(idea.countries)} · Platformlar: {escape(", ".join(idea.platforms))}'
        f" · {escape(_life(idea))}{late}</p>"
        f'<p class="meta">Örnekler: {_link_html(_links(idea))}</p>'
        f'<div class="frames">{imgs}</div><dl>{dl}</dl>{note}</section>'
    )


LIFECYCLE_ORDER = {"peak": 0, "rising": 1, "unknown": 2, "declining": 3}


def display_order(ideas: list[TrendIdea]) -> list[TrendIdea]:
    """Peak trends first (they are this week's moment), then rising, unknown and declining; by score within each."""
    return sorted(ideas, key=lambda i: (LIFECYCLE_ORDER.get(i.lifecycle, 2), -i.score))


def _row(rank: int, idea: TrendIdea) -> str:
    return (
        f'<tr class="row" data-id="{escape(idea.id)}">'
        f"<td>{rank}</td><td>{escape(idea.title)}</td><td>{idea.score:g}</td>"
        f"<td>{_flags(idea.countries)}</td><td>{escape(', '.join(idea.platforms))}</td>"
        f"<td>{escape(_life(idea))}</td><td>{_link_html(_links(idea))}</td></tr>"
    )


def _page(title: str, body: str) -> str:
    return (
        '<!doctype html><html lang="tr"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(title)}</title><style>{CSS}</style></head>"
        f'<body><div class="wrap">{body}</div></body></html>'
    )


def render_html(report: TrendReport) -> str:
    ordered = display_order(report.ideas)
    analysed = [i for i in ordered if i.analysis is not None]
    notes = "".join(f"<li>{escape(n)}</li>" for n in report.notes)
    header = (
        f"<h1>Trend raporu {escape(report.week)}</h1>"
        f'<p class="meta">Durum: {escape(STATUS_LABELS[report.status])} · {len(report.ideas)} trend · '
        f"{len(analysed)} detaylı · harcama: ${report.spent_usd:.2f}</p>"
        + (f"<ul>{notes}</ul>" if notes else "")
    )
    cards = "".join(_card(i, report.week, report.token) for i in analysed)
    rows = "".join(_row(n, i) for n, i in enumerate(ordered, 1))
    table = (
        "<h2>Tüm trendler</h2>"
        '<div class="tablewrap"><table><thead><tr><th>#</th><th>Başlık</th><th>Puan</th><th>Ülkeler</th>'
        f"<th>Platformlar</th><th>Yaşam döngüsü</th><th>Linkler</th></tr></thead><tbody>{rows}</tbody></table></div>"
    )
    return _page(f"Trend raporu {report.week}", header + cards + table)


def render_index(reports: list[TrendReport]) -> str:
    items = "".join(
        f'<li><a href="/trends/{quote(r.week, safe="")}?t={quote(r.token, safe="")}">{escape(r.week)}</a>'
        f" — {len(r.ideas)} trend ({escape(STATUS_LABELS[r.status])})</li>"
        for r in reports
    )
    return _page("Trend raporları", f"<h1>Trend raporları</h1><ul>{items}</ul>")
