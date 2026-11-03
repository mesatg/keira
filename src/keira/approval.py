import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from keira import store
from keira.publisher import ensure_media_tokens
from keira.schedule import to_tr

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
) -> None:
    """item_id=None applies to every ready item."""
    data_dir = Path(data_dir)
    ids = _ready_ids(data_dir, d) if item_id is None else [item_id]
    for iid in ids:
        if decision == "regenerate":
            _regenerate(data_dir, d, iid, note)
        else:
            store.update_item(data_dir, d, iid, decision=decision, decision_note=note or None)


def _pending_file(data_dir: Path) -> Path:
    return Path(data_dir) / "pending_regen.json"


def set_pending(data_dir: Path, d: date, item_id: str, now: datetime | None = None) -> None:
    body = {"date": d.isoformat(), "item_id": item_id, "ts": (now or datetime.now(timezone.utc)).isoformat()}
    store._atomic_write(_pending_file(data_dir), json.dumps(body))


def clear_pending(data_dir: Path) -> None:
    _pending_file(data_dir).unlink(missing_ok=True)


def _load_pending(data_dir: Path, now: datetime | None = None) -> tuple[date, str] | None:
    path = _pending_file(data_dir)
    if not path.exists():
        return None
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
        ts = datetime.fromisoformat(body["ts"])
        pending = (date.fromisoformat(body["date"]), body["item_id"])
    except (ValueError, KeyError, TypeError):
        return None
    if (now or datetime.now(timezone.utc)) - ts > PENDING_TTL:
        return None
    return pending


def pending_note(data_dir: Path, d: date, now: datetime | None = None) -> str | None:
    """Id of the item of day d that is waiting for its creator note (30 min window), else None."""
    pending = _load_pending(Path(data_dir), now)
    return pending[1] if pending and pending[0] == d else None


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


def handle_incoming(
    data_dir: Path, wa, kind: str, value: str, now: datetime | None = None
) -> date | None:
    """Apply one incoming button/text and reply in Turkish; returns the date to regenerate, if any."""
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
        if action in ("approve", "approve_all"):
            apply_decision(data_dir, d, item_id, "approved")
            wa.send_text("✅ Onaylandı")
        elif action == "reject":
            apply_decision(data_dir, d, item_id, "rejected")
            wa.send_text("❌ Reddedildi")
        elif action == "regen" and item_id:
            set_pending(data_dir, d, item_id, now)
            wa.send_text("🔄 Yeniden üretiliyor… Not eklemek için şimdi yazın, yoksa 'yok' yazın.")
        return None
    pending = _load_pending(data_dir, now)
    if pending is None:
        return None
    d, item_id = pending
    text = value.strip()
    apply_decision(data_dir, d, item_id, "regenerate", "" if text.lower() in NO_NOTE_WORDS else text)
    clear_pending(data_dir)
    wa.send_text("🔄 Yeniden üretiliyor…")
    return d
