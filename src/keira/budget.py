import json
from datetime import date, datetime, timezone
from pathlib import Path

from keira.schedule import LA

TREND_KINDS = {"trends", "trends_analysis", "trends_transcribe"}
REELS_KINDS = {"reels_plan", "reels_keyframe", "reels_video", "reels_voice", "reels_qa"}
HARD_STOP_KINDS = {"video", "voice"} | TREND_KINDS | REELS_KINDS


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

    def _rows(self, *, production_only: bool = False) -> list[tuple[date, float, str]]:
        if not self.ledger_path.exists():
            return []
        out: list[tuple[date, float, str]] = []
        for line in self.ledger_path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or "usd" not in row or row.get("event") == "enqueued":
                    continue
                if production_only and row.get("kind") in TREND_KINDS | REELS_KINDS:
                    continue
                ts = datetime.fromisoformat(row["ts"])
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                out.append((ts.astimezone(LA).date(), float(row["usd"]), str(row.get("kind") or "unknown")))
            except (ValueError, TypeError, KeyError):
                continue
        return out

    def _spends(self, *, production_only: bool = False) -> list[tuple[date, float]]:
        return [(d, usd) for d, usd, _ in self._rows(production_only=production_only)]

    def month_spend(self, today: date) -> float:
        return sum(
            usd for d, usd in self._spends() if (d.year, d.month) == (today.year, today.month)
        )

    def month_summary(self, month: str) -> dict:
        """Spend of one LA month (YYYY-MM) grouped by kind, for the read-only admin view."""
        year, mon = (int(part) for part in month.split("-"))
        by_kind: dict[str, float] = {}
        for d, usd, kind in self._rows():
            if (d.year, d.month) == (year, mon):
                by_kind[kind] = by_kind.get(kind, 0.0) + usd
        total = round(sum(by_kind.values()), 2)
        return {
            "month": month,
            "total_usd": total,
            "by_kind": {k: round(v, 2) for k, v in by_kind.items()},
            "monthly_limit": self.monthly_limit,
            "remaining_usd": round(self.monthly_limit - total, 2),
        }

    def day_spend(self, today: date) -> float:
        """Production spend today; trend kinds have their own weekly limit (ruling R22)."""
        return sum(usd for d, usd in self._spends(production_only=True) if d == today)

    def can_spend(self, today: date, usd: float, kind: str) -> bool:
        if kind not in TREND_KINDS | REELS_KINDS and self.day_spend(today) + usd > self.daily_cap:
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


def spent_for(ledger_path: Path, reel_id: str) -> float:
    """Total spend of the ledger rows tagged with reel_id (fal and Claude); enqueued rows never count."""
    path = Path(ledger_path)
    if not path.exists():
        return 0.0
    total = 0.0
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("event") == "enqueued":
                continue
            if row.get("reel_id") != reel_id or "usd" not in row:
                continue
            total += float(row["usd"])
        except (ValueError, TypeError):
            continue
    return total
