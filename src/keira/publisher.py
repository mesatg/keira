import secrets
from datetime import date
from pathlib import Path

from keira import store


def ensure_media_tokens(data_dir: Path, d: date) -> None:
    """Give every ready item without one a random 32-hex media token."""
    for item_id, entry in store.item_status(data_dir, d).items():
        if entry.get("status") == "ready" and not entry.get("media_token"):
            store.update_item(data_dir, d, item_id, media_token=secrets.token_hex(16))
