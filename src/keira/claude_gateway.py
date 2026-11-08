import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import anthropic
from pydantic import BaseModel, ValidationError

from keira.config import CLAUDE_MODEL, CLAUDE_PRICES, Settings


class ClaudeError(Exception):
    pass


class ClaudeUnavailable(ClaudeError):
    """Transient API/connection failure (not a content verdict); safe to retry later."""


class ClaudeGateway:
    """The only place that talks to Claude; every response is logged to the cost ledger."""

    def __init__(self, settings: Settings, ledger_path: Path | None = None):
        if not settings.anthropic_api_key:
            raise ClaudeError("ANTHROPIC_API_KEY is not set (put it in .env)")
        self._client = anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=3)
        self.ledger_path = ledger_path or settings.data_dir / "ledger.jsonl"

    def _append_ledger(self, entry: dict) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def parse(
        self,
        kind: str,
        *,
        system: str,
        content: list[dict] | str,
        schema: type[BaseModel],
        effort: str,
        extra: dict | None = None,
    ) -> BaseModel:
        try:
            response = self._client.messages.create(
                model=CLAUDE_MODEL,
                max_tokens=16000,
                system=system,
                messages=[{"role": "user", "content": content}],
                output_config={
                    "effort": effort,
                    "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)},
                },
            )
        except anthropic.APIError as e:
            raise ClaudeUnavailable(str(e)) from e
        input_tokens = response.usage.input_tokens
        output_tokens = response.usage.output_tokens
        usd = (
            input_tokens * CLAUDE_PRICES["input_per_mtok"]
            + output_tokens * CLAUDE_PRICES["output_per_mtok"]
        ) / 1e6
        try:
            self._append_ledger(
                {
                    **(extra or {}),
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "service": "anthropic",
                    "kind": kind,
                    "model": CLAUDE_MODEL,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "usd": usd,
                }
            )
        except OSError as e:
            print(
                f"warning: paid {kind} call (anthropic) succeeded but the ledger write failed: {e}",
                file=sys.stderr,
            )
        if response.stop_reason == "refusal":
            category = getattr(response.stop_details, "category", None)
            raise ClaudeError(f"refusal: {category}")
        if response.stop_reason == "max_tokens":
            raise ClaudeError("max_tokens")
        text = next((b.text for b in response.content if getattr(b, "type", None) == "text"), None)
        if text is None:
            raise ClaudeError("invalid output: no text block")
        try:
            return schema.model_validate_json(text)
        except ValidationError as e:
            raise ClaudeError(f"invalid output: {e}") from e
