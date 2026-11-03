import json
import logging
import os
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from keira import store
from keira.publisher import ensure_media_tokens
from keira.schedule import to_tr
from keira.whatsapp import WhatsAppError

log = logging.getLogger(__name__)
ALREADY_PUBLISHED = "Zaten paylaşıldı"

Decision = Literal["approved", "rejected", "regenerate"]
PENDING_TTL = timedelta(minutes=30)
NO_NOTE_WORDS = {"yok", "tamam", "-"}


def _ready_ids(data_dir: Path, d: date) -> list[str]:
    return [i for i, e in store.item_status(data_dir, d).items() if e.get("status") == "ready"]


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
    store.drop_item(data_dir, d, item_id)
    if note:
        _append_note_to_plan(data_dir, d, item_id, note)


def apply_decision(
    data_dir: Path, d: date, item_id: str | None, decision: Decision, note: str = ""
) -> tuple[list[str], list[str]]:
    """Returns (applied ids, ids refused because already published). item_id=None = every ready item.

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
        if entry is None:
            continue
        if entry.get("published_id"):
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
            del pending[key]
            if parts is None:
                continue
            applied, _ = apply_decision(data_dir, parts[0], parts[1], "regenerate")
            if applied and parts[0] not in dates:
                dates.append(parts[0])
        _write_pending(data_dir, pending)
    return dates


def review(data_dir: Path, d: date, wa, base_url: str) -> int:
    """Send each ready item to WhatsApp with approve / reject / regenerate buttons."""
    data_dir = Path(data_dir)
    ensure_media_tokens(data_dir, d)
    plan = store.load_plan(data_dir, d)
    by_id = {i.id: i for i in plan.items} if plan else {}
    sent = 0
    for item_id, entry in store.item_status(data_dir, d).items():
        if entry.get("status") != "ready":
            continue
        item = by_id.get(item_id)
        when = f"{to_tr(d, item.la_time):%H:%M} TR" if item else ""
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


def handle_incoming(
    data_dir: Path, wa, kind: str, value: str, now: datetime | None = None
) -> date | None:
    """Apply one incoming button/text and reply in Turkish; returns the date to regenerate, if any.

    Reply failures are logged and never stop the decision or the regeneration trigger.
    """
    data_dir = Path(data_dir)
    if kind == "button":
        action, _, rest = value.partition(":")
        try:
            if action == "approve_all":
                d, item_id = date.fromisoformat(rest), None
            else:
                day, _, item_id = rest.partition(":")
                d = date.fromisoformat(day)
        except ValueError:
            return None
        if action in ("approve", "approve_all", "reject"):
            decision: Decision = "rejected" if action == "reject" else "approved"
            applied, refused = apply_decision(data_dir, d, item_id, decision)
            if refused and not applied:
                _reply(wa, ALREADY_PUBLISHED)
            else:
                _reply(wa, "❌ Reddedildi" if decision == "rejected" else "✅ Onaylandı")
        elif action == "regen" and item_id:
            entry = store.item_status(data_dir, d).get(item_id)
            if entry is None:
                return None
            if entry.get("published_id"):
                _reply(wa, ALREADY_PUBLISHED)
                return None
            store.update_item(data_dir, d, item_id, decision="regenerate")
            set_pending(data_dir, d, item_id, now)
            _reply(wa, "🔄 Yeniden üretiliyor… Not eklemek için şimdi yazın, yoksa 'yok' yazın.")
        return None
    with _PENDING_LOCK:
        live = _live_pending(data_dir, now or datetime.now(timezone.utc))
        if not live:
            return None
        _, d, item_id, key = live[-1]
        pending = _read_pending(data_dir)
        pending.pop(key, None)
        _write_pending(data_dir, pending)
    text = value.strip()
    applied, refused = apply_decision(data_dir, d, item_id, "regenerate", "" if text.lower() in NO_NOTE_WORDS else text)
    if not applied:
        if refused:
            _reply(wa, ALREADY_PUBLISHED)
        return None
    _reply(wa, "🔄 Yeniden üretiliyor…")
    return d
