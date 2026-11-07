# Final fix wave report (base 351d589)

Commits:
- 3938f30 fix: abandoned Apify runs are aborted and their cost recorded; malformed responses raise ApifyError
- a20e10f fix: trend spend is outside the production daily cap, still under the monthly limit (R22)
- 5d3004d fix: /trends archive lists every week for any valid week token (R23)
- 79688a8 fix: a failed trend re-analysis keeps the previous analysis and frames
- bc69dd5 fix: missing-APIFY_TOKEN alert is marked sent only after WhatsApp accepted it
- e85e1c3 fix: sounds with an empty normalized title never title-merge
- 176faac fix: unreadable Apify run usage is recorded conservatively as max_usd (I1 self-review follow-up)

## 1. I1 — apify.run_actor abandoned runs / malformed responses
Change (src/keira/trends/apify.py):
- New `_abandon(run_id, max_usd, label)`: best-effort `POST /actor-runs/{id}/abort` (token only in the Authorization header via `_request`), best-effort `GET /actor-runs/{id}` to read `usageTotalUsd`, ledger row with that usage or `max_usd` if unreadable. Called when the 20-minute deadline passes and when a poll request fails (HTTP error, transport error, malformed body); then ApifyError is raised.
- New `_data(resp)` turns any KeyError/ValueError/TypeError or non-dict `data` into ApifyError; missing run id and missing `defaultDatasetId` are ApifyError; dataset items that are not JSON or not a list are ApifyError.
- `_usage(run, fallback)`: missing/null/non-numeric `usageTotalUsd` records `max_usd` (conservative; previously 0.0). Ledger row for a finished run is written before status/dataset checks, so it is still written when the dataset part fails.
Tests (tests/test_trends_apify.py): test_run_actor_deadline_aborts_and_logs_real_usage, test_run_actor_poll_failure_aborts_and_logs_max_usd, test_run_actor_poll_transport_error_aborts_and_logs, test_run_actor_malformed_start_response_is_apify_error[4 cases], test_run_actor_missing_dataset_id_is_apify_error_but_logged, test_run_actor_malformed_items_is_apify_error, test_run_actor_unreadable_usage_logs_max_usd.
RED (old apify.py stashed): `uv run pytest -q tests/test_trends_apify.py` -> 9 failed, 7 passed. GREEN: 16 passed (17 after the follow-up test).

## 2. I2 — budget.py, ruling R22
Change: `TREND_KINDS = {"trends","trends_analysis","trends_transcribe"}`; `HARD_STOP_KINDS = {"video","voice"} | TREND_KINDS` (unchanged set). `day_spend` excludes trend-kind rows; `can_spend` skips the daily-cap check when kind is a trend kind; `month_spend` and the monthly hard stop still include trends.
Callers: scan._refusal and jobs.analyze_trend_idea both call `can_spend(..., "trends")` after/alongside their own weekly 5 $ check — now only the monthly limit applies from BudgetGuard. scan._refusal's message changed from "günlük/aylık bütçe limiti" to "aylık bütçe limiti" (daily is no longer checked). cli.py "today:" now shows production spend only (consistent with the cap it reports against).
Tests: tests/test_budget.py (existing tests unchanged, all pass) + test_trend_spend_does_not_reduce_production_daily_room, test_trend_can_spend_ignores_daily_cap_but_respects_monthly_limit. tests/test_trends_scan.py: the old daily-cap tests asserted the superseded behaviour and were replaced by test_production_daily_spend_does_not_block_scan, test_monthly_limit_refusal_is_failed_not_crash, test_forced_rerun_monthly_limit_keeps_good_report.
RED (old budget.py/scan.py stashed): 5 failed, 38 passed. GREEN: `uv run pytest -q tests/test_budget.py tests/test_trends_scan.py tests/test_trends_jobs.py tests/test_daily.py` -> 96 passed.

## 3. I3 — /trends?t=, ruling R23
Change (src/keira/app.py trends_index): if t matches any week's token, render_index of every loadable week (each link carries that week's own token); else 404.
Test (tests/test_trends_jobs.py): test_index_lists_only_matching_weeks (old behaviour) replaced by test_index_with_any_valid_token_lists_every_week — two weeks, both tokens open a page listing `/trends/2026-11-08?t=tok` and `/trends/2026-11-01?t=other`; no token / wrong token 404.
RED: 1 failed. GREEN: 1 passed.

## 4. M2 — scan.analyze_one atomic re-analysis
Change (src/keira/trends/scan.py): frames are built in `tmp/<idea_id>/frames`; only after analyze_idea succeeds is `frames/<idea_id>/` replaced and `idea.frame_names`/`analysis`/`analysis_note=None` set. New `_failed(idea, note)` sets the note only when there is no previous analysis (used for both ANALYSIS_FAILED and NO_SAMPLES); a failure never touches analysis, frame_names or the frames dir. The empty `week/tmp` parent is removed afterwards (keeps test_media_failure_marks_idea_and_continues green).
Tests: test_failed_reanalysis_keeps_previous_analysis_and_frames, test_failed_first_analysis_sets_note.
RED: 2 failed. GREEN: `uv run pytest -q tests/test_trends_scan.py tests/test_trends_jobs.py` -> 68 passed.

## 5. T8-2 — missing-APIFY_TOKEN alert marker
Change (src/keira/jobs.py trend_scan): `wa.send_text(NO_APIFY_TOKEN)` in try/except; on failure log and return without the marker, so the next trigger retries.
Test: test_missing_apify_token_alert_retried_when_send_fails (failing send -> no marker; next run sends again and writes the marker). Existing test_missing_apify_token_alerts_once still passes.
RED: 1 failed. GREEN: 32 passed (tests/test_trends_jobs.py).

## 6. T3 — score.py empty sound titles
Change: title merge only when the normalized title is non-empty (`if title_key and not title_key.startswith("original")`).
Test: test_sounds_with_empty_normalized_title_never_title_merge (" " vs "#" across tiktok/instagram stay 2 ideas).
RED: 1 failed. GREEN: 24 passed.

## Full suite
`uv run pytest -q` -> 555 passed, 1 warning in 79.81s.
The one warning is the pre-existing Pillow `getdata` DeprecationWarning in tests/test_compose.py (deferred minor, progress.md Task 8), not from this wave.

## Self-review
- I1: tightened after first commit — the poll used a bare `run.get("status")` probe; replaced by `_data()`; unreadable usage now records max_usd instead of 0.0 (conservative, matches the brief's intent).
- No network or paid calls in tests (httpx.MockTransport, fakes). Token never in URLs (asserted in the deadline test).
## Concerns
- Two pre-existing tests encoded superseded behaviour (daily-cap scan refusal; index listing only matching weeks) and were rewritten per R22/R23.
- Refusal text changed to "aylık bütçe limiti".
- If the frame swap fails between rmtree and replace (OSError), the previous analysis is kept but its frames are gone; very unlikely, not guarded.

## Fix: usage fallback
- apify.py: `_usage(run)` now returns None when unreadable. `_abandon` keeps the max_usd fallback (unreadable or poll failure). Finished runs (any terminal status) with unreadable usage log a stderr warning (no token) and record `min(max_usd, APIFY_RUN_START_USD + len(items) * unit_usd)`; the ledger row is written after the dataset read (items 0 on failed status/error). `run_actor` gained `unit_usd: float = 0.0`.
- scan.py `_run` passes `APIFY_UNIT_USD[actor_key]` (+ `tiktok_video_download` for tiktok_videos); tests/fakes.py FakeApify accepts `unit_usd`.
- Tests: abandon-path test updated; added SUCCEEDED/3 items/0.01 estimate, FAILED start-fee-only, cap-at-max_usd, and a scan-level no-starvation test (real gateway over MockTransport).
- Result: `uv run pytest -q` 560 passed (1 pre-existing Pillow DeprecationWarning in test_compose).
