from datetime import date

from keira import store
from keira.content import DayPlan, WeeklyArc

D = date(2026, 10, 22)


def _plan(d=D, entry="x"):
    return DayPlan(date=d, arc_beat="beat", items=[], manual_tasks=["t"], life_log_entry=entry)


def test_arc_roundtrip_in_non_ascii_dir(tmp_path):
    data = tmp_path / "Masaüstü" / "data"
    arc = WeeklyArc(week_start=date(2026, 10, 19), title="Başlık ü", beats=["a"] * 7, post_day=2, reels_days=[0, 4])
    assert store.load_arc(data, arc.week_start) is None
    store.save_arc(data, arc)
    assert (data / "arcs" / "2026-10-19.json").exists()
    assert store.load_arc(data, arc.week_start) == arc


def test_plan_roundtrip_and_paths(tmp_path):
    assert store.load_plan(tmp_path, D) is None
    store.save_plan(tmp_path, _plan(entry="ğüşiöç"))
    assert store.load_plan(tmp_path, D).life_log_entry == "ğüşiöç"
    assert store.day_dir(tmp_path, D) == tmp_path / "days" / "2026-10-22"
    assert store.item_path(tmp_path, D, "story_1", "raw") == store.day_dir(tmp_path, D) / "items" / "story_1.raw.png"
    assert store.item_path(tmp_path, D, "post_1", "final") == store.day_dir(tmp_path, D) / "items" / "post_1.png"
    assert not list(tmp_path.rglob("*.tmp"))


def test_item_status(tmp_path):
    assert store.item_status(tmp_path, D) == {}
    store.mark_item(tmp_path, D, "story_1", "ready")
    store.mark_item(tmp_path, D, "post_1", "failed", "qa: wrong face")
    st = store.item_status(tmp_path, D)
    assert st["story_1"]["status"] == "ready"
    assert st["post_1"] == {"status": "failed", "note": "qa: wrong face"}
    store.mark_item(tmp_path, D, "post_1", "ready")
    assert store.item_status(tmp_path, D)["post_1"]["status"] == "ready"


def test_life_log_newest_first_window_and_replace(tmp_path):
    for n in range(1, 6):
        store.append_life_log(tmp_path, date(2026, 10, n), f"gün {n}")
    store.append_life_log(tmp_path, date(2026, 10, 3), "yeni 3")
    got = store.recent_life_log(tmp_path, before=date(2026, 10, 5), days=3)
    assert got == [(date(2026, 10, 4), "gün 4"), (date(2026, 10, 3), "yeni 3"), (date(2026, 10, 2), "gün 2")]
    lines = (tmp_path / "life_log.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 5
    assert store.recent_life_log(tmp_path, before=date(2026, 10, 1)) == []


def test_recent_life_log_missing_file(tmp_path):
    assert store.recent_life_log(tmp_path, before=D) == []


def test_load_arc_from_older_schema_returns_none(tmp_path):
    d = date(2026, 10, 26)
    p = tmp_path / "arcs" / f"{d.isoformat()}.json"
    p.parent.mkdir(parents=True)
    p.write_text('{"week_start": "2026-10-26", "title": "old", "beats": ["a","b","c","d","e","f","g"]}', encoding="utf-8")
    assert store.load_arc(tmp_path, d) is None
