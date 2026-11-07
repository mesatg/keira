import io
from datetime import date, time

from PIL import Image

from keira import store
from keira.character import Scene
from keira.content import DayPlan, PlannedItem

D = date(2026, 11, 4)  # Wednesday, PST


def _scene() -> Scene:
    return Scene(setting="street", outfit="denim jacket", lighting="soft", framing="medium", expression="smile")


def _png(seed: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (8, 8), (len(seed) * 20 % 255, 100, 50, 255)).save(buf, format="PNG")
    return buf.getvalue()


def make_day(data_dir, d=D, stories=(time(8), time(11, 30)), posts=0, ready=True):
    """Write plan.json, status.json and final/raw PNGs for a fake day; items are all ready."""
    items = [
        PlannedItem(id=f"story_{i}", kind="story", la_time=t, scene=_scene(), overlay_text=f"hi {i}")
        for i, t in enumerate(stories, 1)
    ]
    for i in range(1, posts + 1):
        items.append(
            PlannedItem(
                id=f"post_{i}", kind="feed", la_time=time(12), scene=_scene(),
                caption="hello #virtualcreator" if i == 1 else None,
            )
        )
    store.save_plan(data_dir, DayPlan(date=d, arc_beat="b", items=items, life_log_entry="x"))
    for item in items:
        for stage in ("raw", "final"):
            path = store.item_path(data_dir, d, item.id, stage)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_png(item.id))
        if ready:
            store.mark_item(data_dir, d, item.id, "ready")
    return items


def approve_posts(data_dir, d=D):
    """Approve the day's post items the way a pin does (posts are approved in chat, never on WhatsApp)."""
    for item_id in store.item_status(data_dir, d):
        if item_id.startswith("post_"):
            store.update_item(data_dir, d, item_id, decision="approved")
