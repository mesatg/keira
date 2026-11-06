import json
import os
import threading
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from keira.content import DayPlan, PlannedItem, WeeklyArc


_STATUS_LOCK = threading.RLock()  # webhook and publish tick share status.json in one process


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def save_arc(data_dir: Path, arc: WeeklyArc) -> None:
    _atomic_write(Path(data_dir) / "arcs" / f"{arc.week_start.isoformat()}.json", arc.model_dump_json(indent=2))


def load_arc(data_dir: Path, week_start: date) -> WeeklyArc | None:
    path = Path(data_dir) / "arcs" / f"{week_start.isoformat()}.json"
    if not path.exists():
        return None
    try:
        return WeeklyArc.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError:
        return None  # saved by an older schema: re-plan the week


def day_dir(data_dir: Path, d: date) -> Path:
    return Path(data_dir) / "days" / d.isoformat()


def save_plan(data_dir: Path, plan: DayPlan) -> None:
    _atomic_write(day_dir(data_dir, plan.date) / "plan.json", plan.model_dump_json(indent=2))


def load_plan(data_dir: Path, d: date) -> DayPlan | None:
    path = day_dir(data_dir, d) / "plan.json"
    if not path.exists():
        return None
    return DayPlan.model_validate_json(path.read_text(encoding="utf-8"))


def item_path(data_dir: Path, d: date, item_id: str, stage: Literal["raw", "final", "jpeg"]) -> Path:
    name = {"raw": f"{item_id}.raw.png", "final": f"{item_id}.png", "jpeg": f"{item_id}.jpg"}[stage]
    return day_dir(data_dir, d) / "items" / name


def item_status(data_dir: Path, d: date) -> dict[str, dict]:
    path = day_dir(data_dir, d) / "status.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def mark_item(
    data_dir: Path, d: date, item_id: str, status: Literal["ready", "failed"], note: str = ""
) -> None:
    with _STATUS_LOCK:
        statuses = item_status(data_dir, d)
        entry: dict = {"status": status}
        if note:
            entry["note"] = note
        statuses[item_id] = entry
        _write_status(data_dir, d, statuses)


def _write_status(data_dir: Path, d: date, statuses: dict[str, dict]) -> None:
    _atomic_write(
        day_dir(data_dir, d) / "status.json",
        json.dumps(statuses, ensure_ascii=False, indent=2),
    )


def update_item(data_dir: Path, d: date, item_id: str, **fields: object) -> bool:
    """Merge fields into an existing status entry (None removes a field). False if the item has no entry."""
    with _STATUS_LOCK:
        statuses = item_status(data_dir, d)
        if item_id not in statuses:
            return False
        for key, value in fields.items():
            if value is None:
                statuses[item_id].pop(key, None)
            else:
                statuses[item_id][key] = value
        _write_status(data_dir, d, statuses)
        return True


def drop_item(data_dir: Path, d: date, item_id: str) -> None:
    with _STATUS_LOCK:
        statuses = item_status(data_dir, d)
        if statuses.pop(item_id, None) is not None:
            _write_status(data_dir, d, statuses)


def _read_life_log(data_dir: Path) -> dict[date, str]:
    path = Path(data_dir) / "life_log.jsonl"
    if not path.exists():
        return {}
    entries: dict[date, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        entries[date.fromisoformat(row["date"])] = row["text"]
    return entries


def append_life_log(data_dir: Path, d: date, text: str) -> None:
    entries = _read_life_log(data_dir)
    entries[d] = text
    body = "".join(
        json.dumps({"date": k.isoformat(), "text": v}, ensure_ascii=False) + "\n"
        for k, v in sorted(entries.items())
    )
    _atomic_write(Path(data_dir) / "life_log.jsonl", body)


def recent_life_log(data_dir: Path, before: date, days: int = 14) -> list[tuple[date, str]]:
    entries = _read_life_log(data_dir)
    recent = [(k, v) for k, v in entries.items() if k < before and (before - k).days <= days]
    return sorted(recent, key=lambda kv: kv[0], reverse=True)


def pinned_dir(data_dir: Path, d: date) -> Path:
    """A hand-made post for LA day d: post.json (feed items) and one final <id>.png per item."""
    return Path(data_dir) / "pinned" / d.isoformat()


def load_pinned_post(data_dir: Path, d: date) -> list[PlannedItem] | None:
    path = pinned_dir(data_dir, d) / "post.json"
    if not path.exists():
        return None
    items = [PlannedItem.model_validate(x) for x in json.loads(path.read_text(encoding="utf-8"))]
    return [i for i in items if i.kind == "feed"] or None
