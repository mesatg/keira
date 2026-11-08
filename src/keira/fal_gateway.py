import json
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import fal_client
import httpx

from keira.config import ENDPOINTS, PRICES_USD, Settings


class GatewayError(Exception):
    pass


class GatewayUnknownOutcome(GatewayError):
    """A request was sent to fal but its outcome could not be read; the catalog price is ledgered."""

    def __init__(self, message: str, request_id: str | None = None):
        super().__init__(message)
        self.request_id = request_id


class NsfwRefused(GatewayError):
    """fal flagged a finished, paid result as unsafe; the output must not be used."""


POLL_INTERVAL_S = 2.0
FAL_WAIT_LIMIT_S = 1800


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

    def _append_ledger(self, entry: dict) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def run(self, kind: str, arguments: dict) -> dict:
        endpoint = ENDPOINTS[kind]

        def on_enqueue(request_id: str) -> None:
            print(f"fal request {endpoint} {request_id}", file=sys.stderr)
            try:
                self._append_ledger(
                    {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "kind": kind,
                        "endpoint": endpoint,
                        "event": "enqueued",
                        "request_id": request_id,
                    }
                )
            except OSError as e:
                print(f"warning: could not record request id for {kind} ({endpoint}): {e}", file=sys.stderr)

        try:
            result = fal_client.subscribe(
                endpoint, arguments=arguments, with_logs=False, on_enqueue=on_enqueue
            )
        except Exception as e:
            raise GatewayError(str(e)) from e
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "kind": kind,
            "endpoint": endpoint,
            "usd": PRICES_USD[kind],
        }
        try:
            self._append_ledger(entry)
        except OSError as e:
            print(
                f"warning: paid {kind} call ({endpoint}) succeeded but the ledger write failed: {e}",
                file=sys.stderr,
            )
        return result

    def _already_charged(self, request_id: str) -> bool:
        if not self.ledger_path.exists():
            return False
        for line in self.ledger_path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("request_id") == request_id and row.get("event") != "enqueued":
                return True
        return False

    def _ledger_priced(
        self, kind: str, endpoint: str, usd: float, extra: dict | None, request_id: str | None
    ) -> None:
        """Charge a request once: a second charge attempt for the same request id is skipped."""
        entry = {
            **(extra or {}),
            "ts": datetime.now(timezone.utc).isoformat(),
            "kind": kind,
            "endpoint": endpoint,
            "usd": usd,
        }
        try:
            if request_id is not None:
                if self._already_charged(request_id):
                    return
                entry["request_id"] = request_id
            self._append_ledger(entry)
        except OSError as e:
            print(
                f"warning: paid {kind} call ({endpoint}) was charged but the ledger write failed: {e}",
                file=sys.stderr,
            )

    def _unknown(
        self, kind: str, endpoint: str, usd: float, extra: dict | None, request_id: str, why: Exception
    ) -> GatewayUnknownOutcome:
        self._ledger_priced(kind, endpoint, usd, extra, request_id)
        return GatewayUnknownOutcome(
            f"fal outcome unknown for {kind} ({endpoint}) request {request_id}: {why}", request_id
        )

    def _settle_after_wait(
        self, kind: str, endpoint: str, usd: float, extra: dict | None, request_id: str, outcome: Exception
    ):
        """Waiting failed after the request id existed: a job error is free, anything unreadable is charged."""
        try:
            status = fal_client.status(endpoint, request_id)
        except Exception:
            raise self._unknown(kind, endpoint, usd, extra, request_id, outcome) from outcome
        if isinstance(status, fal_client.Completed) and status.error:
            raise GatewayError(f"fal job failed: {status.error}") from outcome
        raise self._unknown(kind, endpoint, usd, extra, request_id, outcome) from outcome

    def run_priced(
        self,
        kind: str,
        endpoint: str,
        arguments: dict,
        usd: float,
        *,
        extra: dict | None = None,
        on_submit: Callable[[str], None] | None = None,
    ) -> dict:
        request_ids: list[str] = []

        def on_enqueue(request_id: str) -> None:
            request_ids.append(request_id)
            print(f"fal request {endpoint} {request_id}", file=sys.stderr)
            try:
                self._append_ledger(
                    {
                        **(extra or {}),
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "kind": kind,
                        "endpoint": endpoint,
                        "event": "enqueued",
                        "request_id": request_id,
                    }
                )
            except OSError as e:
                print(f"warning: could not record request id for {kind} ({endpoint}): {e}", file=sys.stderr)
            if on_submit is not None:
                try:
                    on_submit(request_id)
                except Exception as e:
                    print(f"warning: on_submit failed for {kind} ({endpoint}): {e}", file=sys.stderr)

        try:
            result = fal_client.subscribe(
                endpoint, arguments=arguments, with_logs=False, on_enqueue=on_enqueue, client_timeout=FAL_WAIT_LIMIT_S
            )
        except Exception as e:
            if not request_ids:
                raise GatewayError(str(e)) from e
            self._settle_after_wait(kind, endpoint, usd, extra, request_ids[0], e)
        self._ledger_priced(kind, endpoint, usd, extra, request_ids[0] if request_ids else None)
        return result

    def resume_priced(
        self, kind: str, endpoint: str, request_id: str, usd: float, *, extra: dict | None = None
    ) -> dict:
        """Wait for an already submitted request and fetch it; never opens a new request."""
        deadline = time.monotonic() + FAL_WAIT_LIMIT_S
        try:
            while True:
                status = fal_client.status(endpoint, request_id)
                if isinstance(status, fal_client.Completed):
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"not finished after {FAL_WAIT_LIMIT_S}s")
                time.sleep(POLL_INTERVAL_S)
        except Exception as e:
            raise self._unknown(kind, endpoint, usd, extra, request_id, e) from e
        if status.error:
            raise GatewayError(f"fal job failed: {status.error}")
        try:
            result = fal_client.result(endpoint, request_id)
        except Exception as e:
            raise self._unknown(kind, endpoint, usd, extra, request_id, e) from e
        self._ledger_priced(kind, endpoint, usd, extra, request_id)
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
        return sum(
            entry["usd"]
            for entry in (json.loads(line) for line in lines if line.strip())
            if entry.get("event") != "enqueued"
        )
