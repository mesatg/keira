import json
from datetime import date

from keira.budget import BudgetGuard

TODAY = date(2026, 10, 22)


def _ledger(tmp_path, rows, raw=()):
    p = tmp_path / "ledger.jsonl"
    lines = [json.dumps(r) for r in rows] + list(raw)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def _row(ts, usd, **kw):
    return {"ts": ts, "usd": usd, **kw}


def test_budget_missing_ledger(tmp_path):
    g = BudgetGuard(tmp_path / "none.jsonl")
    assert g.month_spend(TODAY) == 0 and g.day_spend(TODAY) == 0
    assert g.can_spend(TODAY, 1, "video") and g.warning(TODAY) is None


def test_budget_daily_cap(tmp_path):
    g = BudgetGuard(_ledger(tmp_path, [_row("2026-10-22T19:02:03+00:00", 4.90, kind="render")]))
    assert g.day_spend(TODAY) == 4.90
    assert not g.can_spend(TODAY, 0.2, "render")
    assert g.can_spend(date(2026, 10, 23), 0.2, "render")


def test_budget_month_limit_only_blocks_video_voice(tmp_path):
    g = BudgetGuard(_ledger(tmp_path, [_row("2026-10-05T12:00:00+00:00", 99.99)]))
    assert g.can_spend(TODAY, 0.05, "render")
    assert not g.can_spend(TODAY, 0.05, "video")
    assert not g.can_spend(TODAY, 0.05, "voice")


def test_budget_month_and_warning(tmp_path):
    g = BudgetGuard(_ledger(tmp_path, [_row("2026-10-05T12:00:00+00:00", 79.0)]))
    assert g.month_spend(TODAY) == 79.0
    assert g.warning(TODAY) is None
    g = BudgetGuard(_ledger(tmp_path, [_row("2026-10-05T12:00:00+00:00", 81.2)]))
    w = g.warning(TODAY)
    assert "80" in w and "81.20" in w and "100" in w


def test_budget_ignores_noise_and_other_months(tmp_path):
    p = _ledger(
        tmp_path,
        [
            {"ts": "2026-10-22T10:00:00+00:00", "event": "enqueued", "endpoint": "x"},
            {"ts": "2026-10-22T10:00:00+00:00", "service": "anthropic"},
            _row("2026-09-30T10:00:00+00:00", 50),
            _row("2026-10-22T10:00:00+00:00", 1.5, service="anthropic"),
        ],
        raw=["not json", "", '{"ts": "bad", "usd": 3}', '{"usd": 3}'],
    )
    g = BudgetGuard(p)
    assert g.month_spend(TODAY) == 1.5
    assert g.day_spend(TODAY) == 1.5


def test_budget_dates_use_la_timezone_and_naive_is_utc(tmp_path):
    p = _ledger(
        tmp_path,
        [
            _row("2026-10-23T05:00:00+00:00", 1.0),  # 22 Oct 22:00 LA
            _row("2026-10-23T08:00:00", 2.0),  # naive UTC -> 23 Oct 01:00 LA
            _row("2026-11-01T03:00:00+00:00", 4.0),  # 31 Oct 20:00 LA
        ],
    )
    g = BudgetGuard(p)
    assert g.day_spend(date(2026, 10, 22)) == 1.0
    assert g.day_spend(date(2026, 10, 23)) == 2.0
    assert g.month_spend(date(2026, 10, 22)) == 7.0


def test_trend_spend_does_not_reduce_production_daily_room(tmp_path):
    rows = [
        _row("2026-10-22T19:00:00+00:00", 2.0, kind="trends"),
        _row("2026-10-22T19:01:00+00:00", 1.5, kind="trends_analysis"),
        _row("2026-10-22T19:02:00+00:00", 1.0, kind="trends_transcribe"),
        _row("2026-10-22T19:03:00+00:00", 1.0, kind="render"),
    ]
    g = BudgetGuard(_ledger(tmp_path, rows))
    assert g.day_spend(TODAY) == 1.0
    assert g.can_spend(TODAY, 3.9, "render")
    assert g.month_spend(TODAY) == 5.5


def test_trend_can_spend_ignores_daily_cap_but_respects_monthly_limit(tmp_path):
    g = BudgetGuard(_ledger(tmp_path, [_row("2026-10-22T19:02:03+00:00", 4.90, kind="render")]))
    assert not g.can_spend(TODAY, 1.0, "render")
    for kind in ("trends", "trends_analysis", "trends_transcribe"):
        assert g.can_spend(TODAY, 1.0, kind)
    g = BudgetGuard(_ledger(tmp_path, [_row("2026-10-05T12:00:00+00:00", 99.5, kind="trends")]))
    assert not g.can_spend(TODAY, 1.0, "trends")
    assert not g.can_spend(TODAY, 1.0, "video")


def _guard(tmp_path, kinds_usd):
    return BudgetGuard(_ledger(tmp_path, [_row("2026-10-22T19:00:00+00:00", usd, kind=k) for k, usd in kinds_usd]))


def test_reels_kinds_skip_daily_cap_but_count_monthly(tmp_path):
    g = _guard(tmp_path, [("reels_video", 4.9)])
    assert g.day_spend(TODAY) == 0
    assert g.can_spend(TODAY, 4.9, "lora_render")
    assert g.month_spend(TODAY) == 4.9
    assert g.can_spend(TODAY, 4.9, "reels_video")


def test_reels_kinds_hard_stop_monthly(tmp_path):
    g = _guard(tmp_path, [("lora_render", 99.0)])
    assert not g.can_spend(TODAY, 2.0, "reels_video")


def test_month_summary_groups_by_kind(tmp_path):
    rows = [_row("2026-10-22T19:00:00+00:00", 1.0, kind="qa"), _row("2026-10-22T19:00:00+00:00", 0.5, kind="qa"),
            _row("2026-10-22T19:00:00+00:00", 2.0, kind="reels_video"),
            _row("2026-10-22T19:00:00+00:00", 9.0, kind="qa", event="enqueued"),
            _row("2026-09-30T19:00:00+00:00", 7.0, kind="qa")]
    s = BudgetGuard(_ledger(tmp_path, rows)).month_summary("2026-10")
    assert s["by_kind"] == {"qa": 1.5, "reels_video": 2.0}
    assert s["total_usd"] == 3.5 and s["remaining_usd"] == 96.5
    assert s["month"] == "2026-10" and s["monthly_limit"] == 100.0
