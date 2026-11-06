import json
import logging
import re
import secrets
import threading
import time as _time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, TypeVar

from keira import store
from keira.compose import ensure_jpeg
from keira.config import IG_QUOTA_STOP_RATIO
from keira.instagram import InstagramError
from keira.schedule import LA
from keira.whatsapp import WhatsAppError

log = logging.getLogger(__name__)

T = TypeVar("T")
TRIES = 3
RETRY_GAP_S = 10
MAX_LATE = timedelta(hours=6)
POST_SHARED = "📸 Post paylaşıldı, hikayeyi paylaşabilirsiniz efendim."
SHARE_NUDGE = "⏰ Efendim, post hâlâ hikayede yok."
SHARE_NUDGE_AFTER = timedelta(minutes=30)
UNCERTAIN = "uncertain publish, check Instagram"
BLOCKING_DECISIONS = {"rejected", "regenerate"}
_PUBLISH_LOCK = threading.Lock()
_TOKEN_RE = re.compile(r"[0-9a-f]{32}")
_cache: dict[str, tuple[Path, date, str]] = {}


def ensure_media_tokens(data_dir: Path, d: date) -> None:
    """Give every ready item without one a random 32-hex media token."""
    for item_id, entry in store.item_status(data_dir, d).items():
        if entry.get("status") == "ready" and not entry.get("media_token"):
            store.update_item(data_dir, d, item_id, media_token=secrets.token_hex(16))


def _token_matches(data_dir: Path, token: str, d: date, item_id: str) -> bool:
    return store.item_status(data_dir, d).get(item_id, {}).get("media_token") == token


def _jpeg_of(png: Path) -> Path | None:
    if not png.exists():
        return None
    try:
        return ensure_jpeg(png)
    except (OSError, ValueError):
        log.warning("could not make a JPEG for %s", png.name)
        return None


def media_path(data_dir: Path, token: str) -> Path | None:
    """Final JPEG (made from the final PNG when missing) for a media token, or None. Only 32 lowercase hex chars are ever looked up."""
    if not _TOKEN_RE.fullmatch(token):
        return None
    data_dir = Path(data_dir)
    hit = _cache.get(token)
    if hit and hit[0].is_relative_to(data_dir) and _token_matches(data_dir, token, hit[1], hit[2]):
        return _jpeg_of(hit[0])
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
                return _jpeg_of(path)
    return None


# --- publishing -----------------------------------------------------------------------------


def _alert(wa, text: str) -> None:
    try:
        wa.send_text(text)
    except WhatsAppError:
        pass  # the alert is best effort; the error is also kept in status.json


def _alert_once_per_day(data_dir: Path, wa, key: str, day: date, text: str) -> None:
    path = Path(data_dir) / "alerts.json"
    try:
        sent = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError:
        sent = {}
    if sent.get(key) == day.isoformat():
        return
    sent[key] = day.isoformat()
    store._atomic_write(path, json.dumps(sent))
    _alert(wa, text)


def _quota_ok(data_dir: Path, ig, wa, today: date) -> bool:
    try:
        usage, total = ig.publishing_usage()
    except InstagramError as e:
        log.warning("instagram quota check failed: %s", e)
        _alert_once_per_day(data_dir, wa, "quota_check", today, f"Instagram kota kontrolü başarısız: {e}")
        return False  # cannot tell: try again next tick
    if total and usage >= IG_QUOTA_STOP_RATIO * total:
        _alert_once_per_day(
            data_dir, wa, "quota", today, f"⚠️ Instagram yayın limiti doldu ({usage}/{total}), yayın durduruldu."
        )
        return False
    return True


def _with_retries(action: Callable[[], T], sleep: Callable[[float], None]) -> T:
    """Retry the harmless create/wait steps only; publishing itself is never retried."""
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


def _fail(data_dir: Path, wa, d: date, ids: list[str], label: str, error: str) -> None:
    for item_id in ids:
        store.update_item(data_dir, d, item_id, publish_error=error)
    _alert(wa, f"⚠️ {label} ({d.isoformat()}) yayınlanamadı: {error}")


def _fresh(data_dir: Path, d: date, item_id: str) -> dict:
    return store.item_status(data_dir, d).get(item_id, {})


def _story_gate(entry: dict) -> str:
    """'skip', 'uncertain' or 'go' from a story's current status entry (decision and publish state)."""
    if entry.get("status") != "ready" or entry.get("published_id"):
        return "skip"
    if entry.get("publish_state") == "publishing" and not entry.get("publish_error"):
        return "uncertain"
    if entry.get("publish_error") or entry.get("decision") in BLOCKING_DECISIONS:
        return "skip"
    return "go"


def _publish_story(data_dir: Path, ig, d: date, item_id: str, url: str, sleep) -> bool:
    """False when a decision arrived while the container was being prepared (nothing is published)."""
    def prepare() -> str:
        container = ig.create_story(url)
        ig.wait_finished(container)
        return container

    container = _with_retries(prepare, sleep)
    if _story_gate(_fresh(data_dir, d, item_id)) != "go":
        return False
    if not store.update_item(data_dir, d, item_id, publish_state="publishing"):
        return False  # the item vanished (regenerated): publish nothing
    media_id = ig.publish(container)  # never retried: a repeat could post twice
    store.update_item(data_dir, d, item_id, published_id=media_id, publish_state=None)
    return True


def _publish_stories(d, now_la, plan, *, data_dir, ig, wa, base_url, sleep) -> tuple[list[str], bool]:
    published: list[str] = []
    stories = sorted((i for i in plan.items if i.kind == "story"), key=lambda i: _item_num(i.id))
    for item in stories:
        try:
            gate = _story_gate(_fresh(data_dir, d, item.id))
            if gate == "uncertain":
                _fail(data_dir, wa, d, [item.id], item.id, UNCERTAIN)
            if gate != "go":
                continue
            # No decision yet: QA-passed stories publish at their own time (the deadline rule).
            due = datetime.combine(d, item.la_time, tzinfo=LA)
            if now_la < due:
                continue
            if now_la - due > MAX_LATE:
                _fail(data_dir, wa, d, [item.id], item.id, "too late")
                continue
            if not _quota_ok(data_dir, ig, wa, now_la.date()):
                return published, True
            entry = _fresh(data_dir, d, item.id)  # re-read: a decision may have arrived meanwhile
            if _story_gate(entry) != "go":
                continue
            try:
                if not _publish_story(data_dir, ig, d, item.id, _url(base_url, entry["media_token"]), sleep):
                    continue
            except Exception as e:  # noqa: BLE001
                if _fresh(data_dir, d, item.id).get("publish_state") == "publishing":
                    _fail(data_dir, wa, d, [item.id], item.id, UNCERTAIN)
                else:
                    _fail(data_dir, wa, d, [item.id], item.id, str(e) or type(e).__name__)
                continue
            published.append(item.id)
        except Exception as e:  # noqa: BLE001
            log.exception("story %s of %s failed", item.id, d)
            _fail(data_dir, wa, d, [item.id], item.id, str(e) or type(e).__name__)
    return published, False


def _carousel_ids(data_dir: Path, d: date, post_ids: list[str]) -> list[str]:
    """Ready post items that are not rejected or being regenerated, in id order."""
    status = store.item_status(data_dir, d)
    return [
        i for i in post_ids
        if status.get(i, {}).get("status") == "ready" and status[i].get("decision") not in BLOCKING_DECISIONS
    ]


def _publish_carousel(
    data_dir: Path, ig, d: date, post_ids: list[str], ids: list[str], urls: list[str], caption: str, sleep
) -> bool:
    def prepare() -> str:
        children = []
        for url in urls:
            child = ig.create_image(url, carousel_item=True)
            ig.wait_finished(child)
            children.append(child)
        parent = ig.create_carousel(children, caption)
        ig.wait_finished(parent)
        return parent

    parent = _with_retries(prepare, sleep)
    if _carousel_ids(data_dir, d, post_ids) != ids or _fresh(data_dir, d, "post_1").get("decision") != "approved":
        return False  # a decision arrived meanwhile: abandon, leave everything unpublished
    marked = [i for i in ids if store.update_item(data_dir, d, i, publish_state="publishing")]
    if len(marked) != len(ids):
        for i in marked:
            store.update_item(data_dir, d, i, publish_state=None)
        return False  # an item vanished (regenerated): publish nothing
    media_id = ig.publish(parent)  # never retried
    for i in ids:
        store.update_item(data_dir, d, i, published_id=media_id, publish_state=None)
    return True


def _nudge_story_share(d: date, now_la: datetime, plan, *, data_dir: Path, ig, wa) -> None:
    """30 minutes after Şükrü said the post is up, nudge once if no new story went live since."""
    feeds = sorted((i for i in plan.items if i.kind == "feed"), key=lambda i: _item_num(i.id))
    if not feeds:
        return
    entry = _fresh(data_dir, d, feeds[0].id)
    asked = entry.get("share_asked_at")
    if not asked or entry.get("share_nudge"):
        return
    asked_at = datetime.fromisoformat(asked)
    if now_la - asked_at < SHARE_NUDGE_AFTER:
        return
    ours = {e.get("published_id") for e in store.item_status(data_dir, d).values()}
    try:
        shared = any(sid not in ours and ts >= asked_at for sid, ts in ig.live_stories())
    except InstagramError as e:
        log.warning("story check failed: %s", e)
        shared = False  # cannot tell: nudge anyway, a reminder too many is harmless
    store.update_item(data_dir, d, feeds[0].id, share_nudge="shared" if shared else "sent")
    if not shared:
        _alert(wa, SHARE_NUDGE)


def _publish_posts(
    d, now_la, plan, *, data_dir, ig, wa, base_url, publish_posts, sleep
) -> tuple[list[str], bool]:
    posts = sorted((i for i in plan.items if i.kind == "feed"), key=lambda i: _item_num(i.id))
    post_ids = [i.id for i in posts]
    status = store.item_status(data_dir, d)
    ready = [i for i in post_ids if status.get(i, {}).get("status") == "ready"]
    if not ready or any(status[i].get("published_id") for i in ready):
        return [], False
    if any(status[i].get("publish_state") == "publishing" for i in ready):
        if not any(status[i].get("publish_error") for i in ready):
            _fail(data_dir, wa, d, ready, "post", UNCERTAIN)
        return [], False
    if any(status[i].get("publish_error") for i in ready):
        return [], False
    first = status.get("post_1", {})
    approved = first.get("status") == "ready" and first.get("decision") == "approved"
    if publish_posts and approved:
        if now_la < datetime.combine(d, posts[0].la_time, tzinfo=LA):
            return [], False
        ids = _carousel_ids(data_dir, d, post_ids)
        if len(ids) < 2:
            _fail(data_dir, wa, d, ready, "post", "a carousel needs at least 2 photos that are not rejected")
            return [], False
        if not _quota_ok(data_dir, ig, wa, now_la.date()):
            return [], True
        fresh = store.item_status(data_dir, d)  # re-read after the quota call
        ids = _carousel_ids(data_dir, d, post_ids)
        if len(ids) < 2 or fresh.get("post_1", {}).get("decision") != "approved":
            return [], False
        caption = next(i.caption for i in posts if i.id == "post_1") or ""
        urls = [_url(base_url, fresh[i]["media_token"]) for i in ids]
        try:
            if not _publish_carousel(data_dir, ig, d, post_ids, ids, urls, caption, sleep):
                return [], False
            store.update_item(data_dir, d, posts[0].id, share_asked_at=now_la.isoformat())
            _alert(wa, POST_SHARED)
        except Exception as e:  # noqa: BLE001
            if any(_fresh(data_dir, d, i).get("publish_state") == "publishing" for i in ids):
                _fail(data_dir, wa, d, ids, "post", UNCERTAIN)
            else:
                _fail(data_dir, wa, d, ids, "post", str(e) or type(e).__name__)
            return [], False
        return ["post_1"], False
    if publish_posts and d < now_la.date() and not first.get("held_reported"):
        for i in ready:
            store.update_item(data_dir, d, i, held_reported=True)
        _alert(wa, f"ℹ️ {d.isoformat()} postu onaylanmadığı için yayınlanmadı.")
    return [], False


def _publish_day(d: date, now_la: datetime, *, data_dir, ig, wa, base_url, publish_posts, sleep):
    """Returns (published item ids, quota_blocked)."""
    plan = store.load_plan(data_dir, d)
    if plan is None:
        return [], False
    ensure_media_tokens(data_dir, d)
    kw = dict(data_dir=data_dir, ig=ig, wa=wa, base_url=base_url, sleep=sleep)
    published, blocked = _publish_stories(d, now_la, plan, **kw)
    if blocked:
        return published, True
    try:
        more, blocked = _publish_posts(d, now_la, plan, publish_posts=publish_posts, **kw)
    except Exception as e:  # noqa: BLE001
        log.exception("posts of %s failed", d)
        feed = [i.id for i in plan.items if i.kind == "feed"]
        _fail(data_dir, wa, d, feed, "post", str(e) or type(e).__name__)
        return published, False
    try:
        _nudge_story_share(d, now_la, plan, data_dir=data_dir, ig=ig, wa=wa)
    except Exception:  # noqa: BLE001
        log.exception("story share nudge for %s failed", d)
    return published + more, blocked


def publish_due(
    now_utc: datetime,
    *,
    data_dir: Path,
    ig,
    wa,
    base_url: str,
    publish_posts: bool = False,
    sleep: Callable[[float], None] = _time.sleep,
    run_regen: Callable[[date], None] | None = None,
) -> list[str]:
    """Publish everything due at now_utc; safe to run every minute. Returns the item ids published.

    Overlapping ticks are refused (non-blocking lock). When run_regen is given, regenerations whose
    note window expired are triggered here as well.
    """
    if not _PUBLISH_LOCK.acquire(blocking=False):
        return []
    regen_days: list[date] = []
    published: list[str] = []
    try:
        data_dir = Path(data_dir)
        now_la = now_utc.astimezone(LA)
        if run_regen is not None:
            from keira import approval  # local import: approval imports this module

            try:
                regen_days = approval.flush_expired(data_dir, now_utc)
            except Exception:  # noqa: BLE001
                log.exception("expired regeneration flush failed")
        for d in (now_la.date() - timedelta(days=1), now_la.date()):
            try:
                done, blocked = _publish_day(
                    d, now_la, data_dir=data_dir, ig=ig, wa=wa, base_url=base_url,
                    publish_posts=publish_posts, sleep=sleep,
                )
            except Exception as e:  # noqa: BLE001
                log.exception("publishing day %s failed", d)
                try:
                    _alert_once_per_day(
                        data_dir, wa, f"day:{d.isoformat()}", d,
                        f"⚠️ {d.isoformat()} yayını başarısız: {type(e).__name__}",
                    )
                except Exception:  # noqa: BLE001
                    log.exception("day-failure alert failed")
                continue
            published += done
            if blocked:
                break
    finally:
        _PUBLISH_LOCK.release()
    for regen_day in regen_days:  # outside the lock: run_regen may take long
        try:
            run_regen(regen_day)
        except Exception:  # noqa: BLE001
            log.exception("run_regen failed for %s", regen_day)
    return published
