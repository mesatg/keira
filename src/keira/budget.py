import json
from datetime import date, datetime, timezone
from pathlib import Path

from keira.schedule import LA

TREND_KINDS = {"trends", "trends_analysis", "trends_transcribe"}
HARD_STOP_KINDS = {"video", "voice"} | TREND_KINDS


class BudgetGuard:
    def __init__(
        self,
        ledger_path: Path,
        monthly_limit: float = 100.0,
        warn_at: float = 80.0,
        daily_cap: float = 5.0,
    ) -> None:
        self.ledger_path = Path(ledger_path)
        self.monthly_limit = monthly_limit
        self.warn_at = warn_at
        self.daily_cap = daily_cap

    def _spends(self, *, production_only: bool = False) -> list[tuple[date, float]]:
        if not self.ledger_path.exists():
            return []
        out: list[tuple[date, float]] = []
        for line in self.ledger_path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or "usd" not in row or row.get("event") == "enqueued":
                    continue
                if production_only and row.get("kind") in TREND_KINDS:
                    continue
                ts = datetime.fromisoformat(row["ts"])
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                out.append((ts.astimezone(LA).date(), float(row["usd"])))
            except (ValueError, TypeError, KeyError):
                continue
        return out

    def month_spend(self, today: date) -> float:
        return sum(
            usd for d, usd in self._spends() if (d.year, d.month) == (today.year, today.month)
        )

    def day_spend(self, today: date) -> float:
        """Production spend today; trend kinds have their own weekly limit (ruling R22)."""
        return sum(usd for d, usd in self._spends(production_only=True) if d == today)

    def can_spend(self, today: date, usd: float, kind: str) -> bool:
        if kind not in TREND_KINDS and self.day_spend(today) + usd > self.daily_cap:
            return False
        if kind in HARD_STOP_KINDS and self.month_spend(today) + usd > self.monthly_limit:
            return False
        return True

    def warning(self, today: date) -> str | None:
        spent = self.month_spend(today)
        if spent < self.warn_at:
            return None
        return (
            f"⚠️ Aylık harcama ${spent:.2f} — {self.warn_at:.0f} $ uyarı sınırı aşıldı "
            f"(limit {self.monthly_limit:.0f} $)."
        )
