import json
import os
from datetime import datetime, timezone
from pathlib import Path

import fal_client
import httpx

from keira.config import ENDPOINTS, PRICES_USD, Settings


class GatewayError(Exception):
    pass


class FalGateway:
    """The only place that talks to fal.ai; every successful run is logged to a cost ledger."""

    def __init__(self, settings: Settings, ledger_path: Path | None = None):
        if not settings.fal_key:
            raise GatewayError("FAL_KEY is not set (put it in .env)")
        os.environ["FAL_KEY"] = settings.fal_key
        self.ledger_path = ledger_path or settings.data_dir / "ledger.jsonl"

    def upload(self, path: Path) -> str:
        try:
            return fal_client.upload_file(path)
        except Exception as e:
            raise GatewayError(str(e)) from e

    def run(self, kind: str, arguments: dict) -> dict:
        endpoint = ENDPOINTS[kind]
        try:
            result = fal_client.subscribe(endpoint, arguments=arguments, with_logs=False)
        except Exception as e:
            raise GatewayError(str(e)) from e
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "kind": kind,
            "endpoint": endpoint,
            "usd": PRICES_USD[kind],
        }
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        return result

    def download(self, url: str, dest: Path) -> Path:
        try:
            resp = httpx.get(url, timeout=120, follow_redirects=True)
            resp.raise_for_status()
        except Exception as e:
            raise GatewayError(str(e)) from e
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(resp.content)
        return dest

    def spent_usd(self) -> float:
        if not self.ledger_path.exists():
            return 0.0
        lines = self.ledger_path.read_text(encoding="utf-8").splitlines()
        return sum(json.loads(line)["usd"] for line in lines if line.strip())
