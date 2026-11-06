import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from keira.config import APIFY_BASE, Settings

POLL_WAIT_S = 60
MAX_WAIT_S = 20 * 60
TERMINAL = {"SUCCEEDED", "FAILED", "ABORTED", "TIMED-OUT"}


class ApifyError(Exception):
    pass


class ApifyGateway:
    """The only place that talks to Apify; every finished run's cost goes to the ledger."""

    def __init__(
        self,
        settings: Settings,
        ledger_path: Path | None = None,
        client: httpx.Client | None = None,
    ):
        if not settings.apify_token:
            raise ApifyError("APIFY_TOKEN is not set (put it in .env)")
        self._headers = {"Authorization": f"Bearer {settings.apify_token}"}
        self._client = client or httpx.Client(timeout=400)
        self.ledger_path = ledger_path or settings.data_dir / "ledger.jsonl"

    def _append_ledger(self, entry: dict) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        try:
            resp = self._client.request(method, url, headers=self._headers, **kwargs)
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            raise ApifyError(f"apify http {e.response.status_code} for {method} {e.request.url.path}") from None
        except httpx.HTTPError as e:
            raise ApifyError(f"apify request failed: {type(e).__name__}") from None
        return resp

    def run_actor(self, actor: str, run_input: dict, *, max_usd: float, label: str) -> list[dict]:
        actor_id = actor.replace("/", "~")
        resp = self._request(
            "POST",
            f"{APIFY_BASE}/acts/{actor_id}/runs",
            params={"waitForFinish": 300, "maxTotalChargeUsd": max_usd},
            json=run_input,
        )
        run = resp.json()["data"]
        deadline = time.monotonic() + MAX_WAIT_S
        while run.get("status") not in TERMINAL:
            if time.monotonic() > deadline:
                raise ApifyError(f"run {run.get('id')} did not finish within 20 minutes")
            run = self._request(
                "GET",
                f"{APIFY_BASE}/actor-runs/{run['id']}",
                params={"waitForFinish": POLL_WAIT_S},
            ).json()["data"]
        usd = float(run.get("usageTotalUsd") or 0.0)
        try:
            self._append_ledger(
                {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "service": "apify",
                    "kind": "trends",
                    "usd": usd,
                    "label": label,
                }
            )
        except OSError as e:
            print(
                f"warning: paid trends call (apify) finished but the ledger write failed: {e}",
                file=sys.stderr,
            )
        if run.get("status") != "SUCCEEDED":
            raise ApifyError(f"run {run.get('id')} ended with status {run.get('status')}")
        items = self._request(
            "GET",
            f"{APIFY_BASE}/datasets/{run['defaultDatasetId']}/items",
            params={"clean": "true"},
        ).json()
        return items
