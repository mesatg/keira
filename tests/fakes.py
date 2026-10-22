from pathlib import Path

from keira.config import PRICES_USD
from keira.fal_gateway import GatewayError


class FakeGateway:
    """Test double for FalGateway; never touches fal_client or the network."""

    def __init__(self, results: list[dict] | None = None, fail_on_call: int | None = None):
        self.results = list(results or [])
        self.fail_on_call = fail_on_call
        self.calls: list[tuple[str, dict]] = []
        self._spent = 0.0

    def upload(self, path: Path) -> str:
        return "https://fake/" + path.name

    def run(self, kind: str, arguments: dict) -> dict:
        index = len(self.calls)
        self.calls.append((kind, arguments))
        if self.fail_on_call is not None and index == self.fail_on_call:
            raise GatewayError("fake failure")
        self._spent += PRICES_USD[kind]
        return self.results.pop(0)

    def download(self, url: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"img")
        return dest

    def spent_usd(self) -> float:
        return self._spent
