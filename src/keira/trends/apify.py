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

    def _log_usage(self, usd: float, label: str) -> None:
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

    def _abandon(self, run_id: str, max_usd: float, label: str) -> None:
        """Best-effort abort of a run we give up on; its cost is still recorded."""
        try:
            self._request("POST", f"{APIFY_BASE}/actor-runs/{run_id}/abort")
        except ApifyError:
            pass
        try:
            usd = _usage(_data(self._request("GET", f"{APIFY_BASE}/actor-runs/{run_id}")), max_usd)
        except ApifyError:
            usd = max_usd
        self._log_usage(usd, label)

    def run_actor(self, actor: str, run_input: dict, *, max_usd: float, label: str) -> list[dict]:
        actor_id = actor.replace("/", "~")
        resp = self._request(
            "POST",
            f"{APIFY_BASE}/acts/{actor_id}/runs",
            params={"waitForFinish": 300, "maxTotalChargeUsd": max_usd},
            json=run_input,
        )
        run = _data(resp)
        if "id" not in run:
            raise ApifyError("malformed apify run response: no run id")
        run_id = str(run["id"])
        deadline = time.monotonic() + MAX_WAIT_S
        while run.get("status") not in TERMINAL:
            if time.monotonic() > deadline:
                self._abandon(run_id, max_usd, label)
                raise ApifyError(f"run {run_id} did not finish within 20 minutes")
            try:
                run = _data(
                    self._request(
                        "GET",
                        f"{APIFY_BASE}/actor-runs/{run_id}",
                        params={"waitForFinish": POLL_WAIT_S},
                    )
                )
            except ApifyError as e:
                self._abandon(run_id, max_usd, label)
                raise ApifyError(f"polling run {run_id} failed: {e}") from None
        self._log_usage(_usage(run, max_usd), label)
        if run.get("status") != "SUCCEEDED":
            raise ApifyError(f"run {run_id} ended with status {run.get('status')}")
        if "defaultDatasetId" not in run:
            raise ApifyError(f"run {run_id} has no defaultDatasetId")
        dataset_id = run["defaultDatasetId"]
        try:
            items = self._request(
                "GET",
                f"{APIFY_BASE}/datasets/{dataset_id}/items",
                params={"clean": "true"},
            ).json()
        except ValueError:
            raise ApifyError(f"run {run_id} dataset items are not JSON") from None
        if not isinstance(items, list):
            raise ApifyError(f"run {run_id} dataset items are not a list")
        return items


def _data(resp: httpx.Response) -> dict:
    """The run object of an Apify run response; anything else is an ApifyError."""
    try:
        run = resp.json()["data"]
    except (KeyError, ValueError, TypeError) as e:
        raise ApifyError(f"malformed apify run response: {type(e).__name__}") from None
    if not isinstance(run, dict):
        raise ApifyError("malformed apify run response: data is not an object")
    return run


def _usage(run: dict, fallback: float) -> float:
    """The run's reported cost; the conservative fallback (max_usd) when it can't be read."""
    try:
        return float(run["usageTotalUsd"])
    except (KeyError, ValueError, TypeError):
        return fallback
