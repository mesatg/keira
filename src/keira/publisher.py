import json
import re
import secrets
import time as _time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

from keira import store
from keira.config import IG_QUOTA_STOP_RATIO
from keira.instagram import InstagramError
from keira.schedule import FEED_TIME, LA
from keira.whatsapp import WhatsAppError

TRIES = 3
RETRY_GAP_S = 10
_TOKEN_RE = re.compile(r"[0-9a-f]{32}")
_cache: dict[str, tuple[Path, date, str]] = {}


def ensure_media_tokens(data_dir: Path, d: date) -> None:
    """Give every ready item without one a random 32-hex media token."""
    for item_id, entry in store.item_status(data_dir, d).items():
        if entry.get("status") == "ready" and not entry.get("media_token"):
            store.update_item(data_dir, d, item_id, media_token=secrets.token_hex(16))


def _token_matches(data_dir: Path, token: str, d: date, item_id: str) -> bool:
    return store.item_status(data_dir, d).get(item_id, {}).get("media_token") == token


def media_path(data_dir: Path, token: str) -> Path | None:
    """Final PNG for a media token, or None. Only 32 lowercase hex chars are ever looked up."""
    if not _TOKEN_RE.fullmatch(token):
        return None
    data_dir = Path(data_dir)
    hit = _cache.get(token)
    if hit and hit[0].is_relative_to(data_dir) and _token_matches(data_dir, token, hit[1], hit[2]):
        return hit[0] if hit[0].exists() else None
    _cache.pop(token, None)
    for status_file in sorted((data_dir / "days").glob("*/status.json")):
        try:
            d = date.fromisoformat(status_file.parent.name)
        except ValueError:
            continue
        for item_id, entry in store.item_status(data_dir, d).items():
            if entry.get("media_token") == token and entry.get("status") == "ready":
                path = store.item_path(data_dir, d, item_id, "final")
                _cache[token] = (path, d, item_id)
                return path if path.exists() else None
    return None


# --- publishing -----------------------------------------------------------------------------


def _alert(wa, text: str) -> None:
    try:
        wa.send_text(text)
    except WhatsAppError:
        pass  # the alert is best effort; the error is also kept in status.json


def _alert_once_per_day(data_dir: Path, wa, key: str, today: date, text: str) -> None:
    path = Path(data_dir) / "alerts.json"
    try:
        sent = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError:
        sent = {}
    if sent.get(key) == today.isoformat():
        return
    sent[key] = today.isoformat()
    store._atomic_write(path, json.dumps(sent))
    _alert(wa, text)


def _quota_ok(data_dir: Path, ig, wa, today: date) -> bool:
    try:
        usage, total = ig.publishing_usage()
    except InstagramError:
        return False  # cannot tell: try again next tick
    if total and usage >= IG_QUOTA_STOP_RATIO * total:
        _alert_once_per_day(
            data_dir, wa, "quota", today, f"⚠️ Instagram yayın limiti doldu ({usage}/{total}), yayın durduruldu."
        )
        return False
    return True


def _with_retries(action: Callable[[], str], sleep: Callable[[float], None]) -> str:
    for attempt in range(TRIES):
        try:
            return action()
        except InstagramError:
            if attempt == TRIES - 1:
                raise
            sleep(RETRY_GAP_S)
    raise AssertionError("unreachable")


def _item_num(item_id: str) -> int:
    return int(item_id.rsplit("_", 1)[1])


def _url(base_url: str, token: str) -> str:
    return f"{base_url.rstrip('/')}/media/{token}"


def _publish_story(ig, url: str) -> str:
    container = ig.create_story(url)
    ig.wait_finished(container)
    return ig.publish(container)


def _publish_carousel(ig, urls: list[str], caption: str) -> str:
    children = []
    for url in urls:
        child = ig.create_image(url, carousel_item=True)
        ig.wait_finished(child)
        children.append(child)
    parent = ig.create_carousel(children, caption)
    ig.wait_finished(parent)
    return ig.publish(parent)


def _fail(data_dir: Path, wa, d: date, ids: list[str], label: str, error: str) -> None:
    for item_id in ids:
        store.update_item(data_dir, d, item_id, publish_error=error)
    _alert(wa, f"⚠️ {label} ({d.isoformat()}) yayınlanamadı: {error}")


def _publish_day(
    d: date, now_la: datetime, *, data_dir, ig, wa, base_url, publish_posts, sleep
) -> tuple[list[str], bool]:
    """Returns (published item ids, quota_blocked)."""
    plan = store.load_plan(data_dir, d)
    if plan is None:
        return [], False
    ensure_media_tokens(data_dir, d)
    status = store.item_status(data_dir, d)
    published: list[str] = []
    today = now_la.date()

    stories = sorted((i for i in plan.items if i.kind == "story"), key=lambda i: _item_num(i.id))
    first_story = min((i.la_time for i in stories), default=None)
    for item in stories:
        entry = status.get(item.id, {})
        if entry.get("status") != "ready" or entry.get("published_id") or entry.get("publish_error"):
            continue
        decision = entry.get("decision")
        if decision == "rejected":
            continue
        if now_la < datetime.combine(d, item.la_time, tzinfo=LA):
            continue
        # No decision: the deadline rule publishes QA-passed stories from the day's first story time.
        if decision != "approved" and (first_story is None or now_la < datetime.combine(d, first_story, tzinfo=LA)):
            continue
        if not _quota_ok(data_dir, ig, wa, today):
            return published, True
        try:
            media_id = _with_retries(lambda: _publish_story(ig, _url(base_url, entry["media_token"])), sleep)
        except InstagramError as e:
            _fail(data_dir, wa, d, [item.id], item.id, str(e))
            continue
        store.update_item(data_dir, d, item.id, published_id=media_id)
        published.append(item.id)

    posts = sorted((i for i in plan.items if i.kind == "feed"), key=lambda i: _item_num(i.id))
    ready_posts = [i for i in posts if status.get(i.id, {}).get("status") == "ready"]
    first = status.get("post_1", {})
    if ready_posts and not any(status[i.id].get("published_id") for i in ready_posts):
        approved = first.get("status") == "ready" and first.get("decision") == "approved"
        if publish_posts and approved and not first.get("publish_error") \
                and now_la >= datetime.combine(d, FEED_TIME, tzinfo=LA):
            ids = [i.id for i in ready_posts]
            if len(ids) < 2:
                _fail(data_dir, wa, d, ids, "post", "a carousel needs at least 2 ready photos")
            elif not _quota_ok(data_dir, ig, wa, today):
                return published, True
            else:
                caption = next(i.caption for i in posts if i.id == "post_1") or ""
                urls = [_url(base_url, status[i]["media_token"]) for i in ids]
                try:
                    media_id = _with_retries(lambda: _publish_carousel(ig, urls, caption), sleep)
                except InstagramError as e:
                    _fail(data_dir, wa, d, ids, "post", str(e))
                else:
                    for i in ids:
                        store.update_item(data_dir, d, i, published_id=media_id)
                    published.append("post_1")
        elif d < today and not first.get("held_reported") and not first.get("publish_error"):
            for i in ready_posts:
                store.update_item(data_dir, d, i.id, held_reported=True)
            _alert(wa, f"ℹ️ {d.isoformat()} postu onaylanmadığı için yayınlanmadı.")
    return published, False


def publish_due(
    now_utc: datetime,
    *,
    data_dir: Path,
    ig,
    wa,
    base_url: str,
    publish_posts: bool = False,
    sleep: Callable[[float], None] = _time.sleep,
) -> list[str]:
    """Publish everything due at now_utc; safe to run every minute. Returns the item ids published."""
    data_dir = Path(data_dir)
    now_la = now_utc.astimezone(LA)
    published: list[str] = []
    for d in (now_la.date() - timedelta(days=1), now_la.date()):
        done, blocked = _publish_day(
            d, now_la, data_dir=data_dir, ig=ig, wa=wa, base_url=base_url,
            publish_posts=publish_posts, sleep=sleep,
        )
        published += done
        if blocked:
            break
    return published
