import json
import logging
import os
import threading
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Literal

from keira import store
from keira.publisher import UNCERTAIN, ensure_media_tokens
from keira.schedule import TR, to_tr
from keira.whatsapp import WhatsAppError

log = logging.getLogger(__name__)
ALREADY_PUBLISHED = "Zaten paylaşıldı efendim"
UNCERTAIN_MSG = "Paylaşım durumu belirsiz, Instagram'dan kontrol eder misiniz efendim"
NOTHING_CHANGED = "Değişiklik yok efendim"
SUNDAY_NOTE = "📌 Bugün post ve videolarla ilgilenmeniz gerekiyor efendim."
SUNDAY_NOTE_SENT = "sunday_note_sent"

Decision = Literal["approved", "rejected", "regenerate"]
PENDING_TTL = timedelta(minutes=30)
NO_NOTE_WORDS = {"yok", "tamam", "-"}
KNOWN_ACTIONS = {"approve", "approve_all", "reject", "regen", "review"}


def user_day(now_utc: datetime) -> date:
    """The day the user-facing messages are about: today's date in Istanbul."""
    return now_utc.astimezone(TR).date()


def is_story(item_id: str) -> bool:
    """WhatsApp approval covers stories only: posts are prepared and approved in the Claude Code chat."""
    return item_id.startswith("story_")


def ready_stories(data_dir: Path, d: date) -> dict[str, dict]:
    return {
        i: e for i, e in store.item_status(data_dir, d).items() if is_story(i) and e.get("status") == "ready"
    }


def _ready_ids(data_dir: Path, d: date) -> list[str]:
    return list(ready_stories(data_dir, d))


def _append_note_to_plan(data_dir: Path, d: date, item_id: str, note: str) -> None:
    plan = store.load_plan(data_dir, d)
    if plan is None:
        return
    for item in plan.items:
        if item.id == item_id:
            item.scene.setting = f"{item.scene.setting}; creator note: {note}"
            store.save_plan(data_dir, plan)
            return


def _regenerate(data_dir: Path, d: date, item_id: str, note: str) -> None:
    old = store.day_dir(data_dir, d) / "items" / "old"
    old.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    for stage in ("raw", "final"):
        src = store.item_path(data_dir, d, item_id, stage)
        if src.exists():
            os.replace(src, old / f"{stamp}.{src.name}")
    store.item_path(data_dir, d, item_id, "jpeg").unlink(missing_ok=True)
    store.drop_item(data_dir, d, item_id)
    if note:
        _append_note_to_plan(data_dir, d, item_id, note)


def _refusal(entry: dict) -> str | None:
    """Reply text when an item can no longer be changed (published, or publishing state unknown)."""
    if entry.get("published_id"):
        return ALREADY_PUBLISHED
    if entry.get("publish_state") == "publishing" or entry.get("publish_error") == UNCERTAIN:
        return UNCERTAIN_MSG
    return None


def apply_decision(
    data_dir: Path, d: date, item_id: str | None, decision: Decision, note: str = ""
) -> tuple[list[str], list[str]]:
    """Returns (applied ids, ids refused because published or in an uncertain publish). item_id=None = every ready story.

    Only stories are decided here: a post id is neither applied nor refused (posts are approved in chat).
    A published item is never touched. Nothing overrides a pending regenerate, and
    approve-all never overrides an explicit reject.
    """
    data_dir = Path(data_dir)
    statuses = store.item_status(data_dir, d)
    ids = _ready_ids(data_dir, d) if item_id is None else [item_id]
    applied: list[str] = []
    refused: list[str] = []
    for iid in ids:
        entry = statuses.get(iid)
        if entry is None or not is_story(iid):
            continue
        if _refusal(entry):
            refused.append(iid)
            continue
        current = entry.get("decision")
        if decision != "regenerate":
            if current == "regenerate":
                continue
            if decision == "approved" and item_id is None and current == "rejected":
                continue
        if decision == "regenerate":
            _regenerate(data_dir, d, iid, note)
        else:
            store.update_item(data_dir, d, iid, decision=decision, decision_note=note or None)
        applied.append(iid)
    return applied, refused


_PENDING_LOCK = threading.Lock()


def _pending_file(data_dir: Path) -> Path:
    return Path(data_dir) / "pending_regen.json"


def _read_pending(data_dir: Path) -> dict[str, str]:
    path = _pending_file(data_dir)
    if not path.exists():
        return {}
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in body.items()} if isinstance(body, dict) else {}
    except ValueError:
        return {}


def _write_pending(data_dir: Path, pending: dict[str, str]) -> None:
    store._atomic_write(_pending_file(data_dir), json.dumps(pending))


def _split_key(key: str) -> tuple[date, str] | None:
    day, _, item_id = key.partition(":")
    try:
        return date.fromisoformat(day), item_id
    except ValueError:
        return None


def set_pending(data_dir: Path, d: date, item_id: str, now: datetime | None = None) -> None:
    """Remember that item_id of day d waits for a creator note until now + 30 min."""
    expiry = (now or datetime.now(timezone.utc)) + PENDING_TTL
    with _PENDING_LOCK:
        pending = _read_pending(Path(data_dir))
        pending[f"{d.isoformat()}:{item_id}"] = expiry.isoformat()
        _write_pending(Path(data_dir), pending)


def _live_pending(data_dir: Path, now: datetime) -> list[tuple[datetime, date, str, str]]:
    out = []
    for key, expiry in _read_pending(data_dir).items():
        parts = _split_key(key)
        try:
            exp = datetime.fromisoformat(expiry)
        except ValueError:
            continue
        if parts and exp > now:
            out.append((exp, parts[0], parts[1], key))
    return sorted(out)


def pending_note(data_dir: Path, d: date, now: datetime | None = None) -> str | None:
    """Id of the item of day d that is waiting for its creator note (30 min window), else None."""
    live = [p for p in _live_pending(Path(data_dir), now or datetime.now(timezone.utc)) if p[1] == d]
    return live[-1][2] if live else None


def flush_expired(data_dir: Path, now: datetime | None = None) -> list[date]:
    """Regenerate (without a note) every pending item whose note window has passed; returns their dates."""
    data_dir = Path(data_dir)
    now = now or datetime.now(timezone.utc)
    dates: list[date] = []
    with _PENDING_LOCK:
        pending = _read_pending(data_dir)
        live = {p[3] for p in _live_pending(data_dir, now)}
        for key in [k for k in pending if k not in live]:
            parts = _split_key(key)
            if parts is None:
                del pending[key]
                continue
            try:
                applied, _ = apply_decision(data_dir, parts[0], parts[1], "regenerate")
            except Exception:  # noqa: BLE001
                log.exception("expired regeneration of %s failed; will retry", key)
                continue  # key stays pending for a later flush
            del pending[key]
            if applied and parts[0] not in dates:
                dates.append(parts[0])
        _write_pending(data_dir, pending)
    return dates


def approval_buttons(d: date) -> list[tuple[str, str]]:
    return [(f"approve_all:{d.isoformat()}", "✅ Hepsini onayla"), (f"review:{d.isoformat()}", "👀 Tek tek bakayım")]


def summary_text(data_dir: Path, d: date) -> str:
    path = store.day_dir(data_dir, d) / "summary_tr.md"
    if path.exists():
        return path.read_text(encoding="utf-8")
    return f"{d.isoformat()} için hazır içerik yok."


DECISION_LABELS = {"approved": "✅ onaylı", "rejected": "❌ reddedildi", "regenerate": "🔄 yeniden üretiliyor"}


def decision_status_text(data_dir: Path, d: date) -> str | None:
    """Where every ready story stands, or None while any of them still waits for a decision."""
    ready = ready_stories(data_dir, d)
    if not ready or any(not e.get("decision") and not e.get("published_id") for e in ready.values()):
        return None
    plan = store.load_plan(data_dir, d)
    times = {i.id: f"{to_tr(d, i.la_time):%H:%M} TR / {i.la_time:%H:%M} LA" for i in plan.items} if plan else {}
    lines = []
    for item_id, entry in sorted(ready.items(), key=lambda kv: times.get(kv[0], "")):
        state = "📤 paylaşıldı" if entry.get("published_id") else DECISION_LABELS.get(entry["decision"], entry["decision"])
        lines.append(f"{times.get(item_id, '')} {item_id}: {state}".strip())
    footer = "Onaylılar saatinde paylaşılacak." if any(
        e.get("decision") == "approved" and not e.get("published_id") for e in ready.values()
    ) else ""
    return "\n".join(["Kararların kayıtlı:", *lines, footer]).strip()


SUMMARY_SEEN = "summary_seen"


def summary_seen(data_dir: Path, d: date) -> bool:
    """The user already asked for (and got) the day's summary, or already decided on a story."""
    if (store.day_dir(data_dir, d) / SUMMARY_SEEN).exists():
        return True
    return any(e.get("decision") for i, e in store.item_status(data_dir, d).items() if is_story(i))


def _mark_summary_seen(data_dir: Path, d: date) -> None:
    day = store.day_dir(data_dir, d)
    if day.is_dir():
        (day / SUMMARY_SEEN).touch()


def resend_summary(data_dir: Path, wa, d: date) -> None:
    """Free-form messages only work inside the 24h window a user message opens: answer with today's summary.

    Once every item has a decision there is nothing to ask: answer with where each item stands instead.
    """
    status = decision_status_text(data_dir, d)
    if status:
        _reply(wa, status)
        return
    _reply(wa, summary_text(data_dir, d))
    _mark_summary_seen(data_dir, d)
    if _ready_ids(data_dir, d):
        try:
            wa.send_buttons("Onay", approval_buttons(d))
        except WhatsAppError as e:
            log.warning("WhatsApp reply failed: %s", e)


def review(data_dir: Path, d: date, wa, base_url: str, *, undecided_only: bool = False) -> int:
    """Send each ready, unpublished story to WhatsApp with approve / reject / regenerate buttons."""
    data_dir = Path(data_dir)
    ensure_media_tokens(data_dir, d)
    plan = store.load_plan(data_dir, d)
    by_id = {i.id: i for i in plan.items} if plan else {}
    sent = 0
    statuses = store.item_status(data_dir, d)
    # in the order they will be published
    order = sorted(statuses, key=lambda i: (by_id[i].la_time if i in by_id else time.max, i))
    for item_id in order:
        entry = statuses[item_id]
        if not is_story(item_id) or entry.get("status") != "ready" or entry.get("published_id"):
            continue
        if undecided_only and entry.get("decision"):
            continue
        item = by_id.get(item_id)
        when = f"{to_tr(d, item.la_time):%H:%M} TR / {item.la_time:%H:%M} LA" if item else ""
        label = (item.caption or item.overlay_text or "") if item else ""
        caption = f"{item_id} - {when}\n{label}".strip()
        wa.send_image_with_buttons(
            f"{base_url.rstrip('/')}/media/{entry['media_token']}",
            caption,
            [
                (f"approve:{d.isoformat()}:{item_id}", "✅ Onayla"),
                (f"reject:{d.isoformat()}:{item_id}", "❌ Reddet"),
                (f"regen:{d.isoformat()}:{item_id}", "🔄 Yeniden"),
            ],
        )
        sent += 1
    return sent


def _reply(wa, text: str) -> None:
    try:
        wa.send_text(text)
    except WhatsAppError as e:
        log.warning("WhatsApp reply failed: %s", e)


def _send_sunday_note(data_dir: Path, wa, d: date, now: datetime) -> None:
    """On a Sunday, once every ready story of the day has a decision, tell the user once: posts and videos wait in chat."""
    if d != user_day(now) or d.weekday() != 6:
        return
    marker = store.day_dir(data_dir, d) / SUNDAY_NOTE_SENT
    if marker.exists() or decision_status_text(data_dir, d) is None:
        return
    try:
        wa.send_text(SUNDAY_NOTE)
    except WhatsAppError as e:
        log.warning("WhatsApp Sunday note failed: %s", e)  # no marker: the next decision retries it
        return
    marker.touch()


def _refusal_text(data_dir: Path, d: date, refused: list[str]) -> str:
    if not refused:
        return NOTHING_CHANGED
    return _refusal(store.item_status(data_dir, d).get(refused[0], {})) or NOTHING_CHANGED


def handle_incoming(
    data_dir: Path, wa, kind: str, value: str, now: datetime | None = None, base_url: str = ""
) -> date | None:
    """Apply one incoming button/text and reply in Turkish; returns the date to regenerate, if any.

    Reply failures are logged and never stop the decision or the regeneration trigger.
    """
    data_dir = Path(data_dir)
    now = now or datetime.now(timezone.utc)
    if kind == "button":
        action, _, rest = value.partition(":")
        if action not in KNOWN_ACTIONS:
            resend_summary(data_dir, wa, user_day(now))
            return None
        try:
            if action in ("approve_all", "review"):
                d, item_id = date.fromisoformat(rest), None
            else:
                day, _, item_id = rest.partition(":")
                d = date.fromisoformat(day)
        except ValueError:
            return None
        if action in ("approve", "approve_all", "reject"):
            decision: Decision = "rejected" if action == "reject" else "approved"
            applied, refused = apply_decision(data_dir, d, item_id, decision)
            if applied:
                _reply(wa, "❌ Reddedildi efendim" if decision == "rejected" else "✅ Onaylandı efendim")
                _send_sunday_note(data_dir, wa, d, now)
            else:
                _reply(wa, _refusal_text(data_dir, d, refused))
        elif action == "review":
            review(data_dir, d, wa, base_url)
        elif action == "regen" and item_id:
            entry = store.item_status(data_dir, d).get(item_id)
            if entry is None:
                return None
            if not is_story(item_id):
                _reply(wa, NOTHING_CHANGED)
                return None
            reason = _refusal(entry)
            if reason:
                _reply(wa, reason)
                return None
            set_pending(data_dir, d, item_id, now)  # first, so a crash cannot strand the decision
            store.update_item(data_dir, d, item_id, decision="regenerate")
            _reply(wa, "🔄 Yeniden üretiliyor efendim. Not eklemek için şimdi yazın, yoksa 'yok' yazın.")
            _send_sunday_note(data_dir, wa, d, now)
        return None
    with _PENDING_LOCK:
        live = _live_pending(data_dir, now)
        if not live:
            resend_summary(data_dir, wa, user_day(now))
            return None
        _, d, item_id, key = live[-1]
        pending = _read_pending(data_dir)
        pending.pop(key, None)
        _write_pending(data_dir, pending)
    text = value.strip()
    applied, refused = apply_decision(data_dir, d, item_id, "regenerate", "" if text.lower() in NO_NOTE_WORDS else text)
    if not applied:
        _reply(wa, _refusal_text(data_dir, d, refused))
        return None
    _reply(wa, "🔄 Yeniden üretiliyor efendim…")
    return d
