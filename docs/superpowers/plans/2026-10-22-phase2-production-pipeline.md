# Phase 2 — Production Pipeline (stories + feed) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `keira day run --date YYYY-MM-DD` produces one full day of Keira content locally — a Claude-written plan that follows the weekly story arc, 4–6 QA-checked 9:16 stories with burned-in text, a 4:5 feed post on feed days, a "manual tasks" list, a life-log entry and a Turkish morning-summary preview — all inside the budget guard. Nothing is posted.

**Architecture:** One new gateway, `ClaudeGateway` (Anthropic SDK, structured outputs via `messages.parse`), mirrors `FalGateway`: every paid call goes through it and lands in the same `data/ledger.jsonl`. Phase 2 state is plain files under `data/` behind a small `store` module (Phase 3 moves it to Postgres). The orchestrator `daily.run_day` wires planner → render → QA (→ free mirror fix) → compose → store.

**Tech Stack:** Python 3.11, uv, `anthropic` (1.x), `fal-client`, `pydantic` v2, `Pillow`, `tzdata` (zoneinfo on Windows), `httpx`, `pytest`.

**Spec:** `docs/superpowers/specs/2026-10-22-keira-ai-influencer-design.md` (§2, §3, §4, §5, §8, §9.2, §10)

## Scope ruling

Spec §9.2 lists Planner, Generator (image + video + voice), QA, Memory, Budget Guard. This plan delivers everything for **stories and feed posts**. **Reels (video clips + ElevenLabs voice) are a separate Phase 2b plan**, because they add two new paid services and their own QA; the planner here already leaves room (it plans reels only as `manual_tasks` notes until 2b). Memory is file-based in Phase 2 per the Architecture line above.

## Global Constraints

- Claude model: `claude-opus-5-5`; adaptive thinking is always on (never send `thinking: disabled` or `budget_tokens`); planner effort `high`, QA effort `low`. Prices for the ledger: input $4 / 1M tokens, output $20 / 1M tokens.
- Secrets only in `.env`: `FAL_KEY=`, `ANTHROPIC_API_KEY=`; `.env.example` lists both empty. Never print or log a key.
- No test may reach fal.ai or the Anthropic API: tests use `FakeGateway` and `FakeClaude`.
- Times are stored as **America/Los_Angeles** local times; Turkish times are computed with zoneinfo (`Europe/Istanbul`). US DST ends **2026-11-01**; Türkiye has no DST.
- Story slots (LA): morning 08:00–09:00, midday 11:00–13:00, afternoon 15:00–17:00, evening 19:00–21:00; 4–6 stories/day, at least one per slot. Feed days: Monday, Wednesday, Friday at 12:00 LA, one image (no carousel in Phase 2).
- Story canvas 1080×1920 (9:16), feed canvas 1080×1350 (4:5). Renders use fal `image_size` `portrait_16_9` (stories) / `portrait_4_3` (feed) — both bill as 1 MP ($0.035) — then are resized/cropped with Pillow.
- Fixed traits never change; the beauty mark is on **her left cheek, just below the outer corner of her left eye** (viewer's right in a front-facing photo). Variable: jewelry, clothing, makeup, location, lighting.
- Raw renders contain no text; overlay text is added by the composer after QA. Overlay text ≤ 60 characters, English, casual; feed captions English, ≤ 2200 characters, end with the hashtag `#virtualcreator`.
- Persona boundaries (spec §2): no product-result claims, no politics/sensitive topics, no real named people, no tagging a specific business as visited; neighborhoods and public landmarks are fine.
- QA: at most 3 render attempts per item; an item failing all 3 is dropped and reported. If the **only** QA issue is the beauty mark on the wrong side, mirror the image horizontally (free) instead of re-rendering.
- Budget: monthly limit **100 USD** stops only video/voice, warning at **80 USD** (spec §5); plus a **daily safety cap of 5 USD** on every paid call — when reached, `run_day` stops making paid calls and reports what is missing.
- Feed posts are a single image in Phase 2 (spec §3 mentions carousels; they come with Phase 2b).
- Paths contain non-ASCII (`Masaüstü`): `pathlib.Path` and `encoding="utf-8"` everywhere.

## Review Focus

- A run is interrupted after some items are done → re-running the same date skips finished items and does not pay again. Test: `test_run_day_resumes_without_repaying` (Task 7).
- Claude returns a refusal or schema-invalid output → `ClaudeError` with the reason, no crash, nothing half-written. Test: `test_parse_refusal_raises` (Task 1), `test_run_day_planner_failure_writes_nothing` (Task 7).
- The date falls on the DST change (2026-11-01) → TR times are right on both sides. Test: `test_tr_times_across_dst` (Task 2).
- Budget hits the daily cap mid-day → no further paid calls; the summary lists what is missing. Test: `test_run_day_stops_at_daily_cap` (Task 7).
- QA flags only a flipped beauty mark → image is mirrored, not re-rendered (no extra fal call). Test: `test_qa_mirror_fix_costs_nothing` (Task 7).

---

## File Structure

```
src/keira/config.py          + anthropic_api_key, CLAUDE_MODEL, CLAUDE_PRICES, budget constants
src/keira/claude_gateway.py  ClaudeGateway, ClaudeError
src/keira/content.py         pydantic models: WeeklyArc, PlannedItem, DayPlan, QAResult
src/keira/schedule.py        slots, feed days, LA↔TR conversion
src/keira/store.py           file store for arcs, day plans, item status, life log
src/keira/budget.py          BudgetGuard
src/keira/weather.py         LA daily forecast (Open-Meteo, no key), None on failure
src/keira/planner.py         plan_week(), plan_day(), prompts
src/keira/compose.py         to_story(), to_feed(), mirror()
src/keira/qa.py              check_image()
src/keira/daily.py           run_day(), DayReport, summary_tr()
src/keira/render.py          + image_size keyword
src/keira/cli.py             + `week plan`, `day run`, `budget`
assets/fonts/Poppins-SemiBold.ttf   OFL font for overlays (+ OFL.txt)
tests/fakes.py               + FakeClaude
```

---

### Task 1: Claude gateway, settings and cost ledger

**Files:**
- Modify: `pyproject.toml` (add `anthropic`, `Pillow`, `tzdata`), `src/keira/config.py`, `.env.example`, `tests/fakes.py`
- Create: `src/keira/claude_gateway.py`
- Test: `tests/test_claude_gateway.py`

**Interfaces:**
- Consumes: ledger format from `FalGateway` (`data_dir/ledger.jsonl`, paid lines carry `usd`; `spent_usd()` ignores `event: "enqueued"` lines).
- Produces:
  - `config.Settings.anthropic_api_key: str = ""` (env `ANTHROPIC_API_KEY`)
  - `config.CLAUDE_MODEL = "claude-opus-5-5"`, `config.CLAUDE_PRICES = {"input_per_mtok": 4.0, "output_per_mtok": 20.0}`
  - `class ClaudeError(Exception)`
  - `class ClaudeGateway:` `__init__(self, settings, ledger_path: Path | None = None)`; `parse(self, kind: str, *, system: str, content: list[dict] | str, schema: type[BaseModel], effort: str) -> BaseModel`
  - `tests/fakes.FakeClaude(results: list[BaseModel | Exception])` with the same `parse` signature, recording `calls: list[dict]` (kind, system, content, schema, effort).

- [ ] **Step 1: Write failing tests**

```python
def test_requires_key(tmp_path):
    with pytest.raises(ClaudeError, match="ANTHROPIC_API_KEY"):
        ClaudeGateway(Settings(anthropic_api_key="", data_dir=tmp_path))

def test_parse_returns_model_and_ledgers_cost(tmp_path, monkeypatch):
    fake_resp = SimpleNamespace(parsed_output=Echo(text="hi"), stop_reason="end_turn", stop_details=None,
                                usage=SimpleNamespace(input_tokens=1000, output_tokens=500))
    gw = ClaudeGateway(Settings(anthropic_api_key="k", data_dir=tmp_path))
    monkeypatch.setattr(gw._client.messages, "parse", lambda **kw: fake_resp)
    assert gw.parse("plan_day", system="s", content="u", schema=Echo, effort="high").text == "hi"
    line = json.loads((tmp_path / "ledger.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert line["kind"] == "plan_day" and line["service"] == "anthropic"
    assert line["usd"] == pytest.approx(1000 * 4 / 1e6 + 500 * 20 / 1e6)

def test_parse_refusal_raises(tmp_path, monkeypatch):
    fake_resp = SimpleNamespace(parsed_output=None, stop_reason="refusal",
                                stop_details=SimpleNamespace(category="general_harms", explanation="x"),
                                usage=SimpleNamespace(input_tokens=10, output_tokens=0))
    gw = ClaudeGateway(Settings(anthropic_api_key="k", data_dir=tmp_path))
    monkeypatch.setattr(gw._client.messages, "parse", lambda **kw: fake_resp)
    with pytest.raises(ClaudeError, match="refusal"):
        gw.parse("qa", system="s", content="u", schema=Echo, effort="low")
    assert "usd" in (tmp_path / "ledger.jsonl").read_text(encoding="utf-8")  # refused calls still cost

def test_parse_wraps_api_errors(tmp_path, monkeypatch): ...  # anthropic.APIConnectionError → ClaudeError, no ledger line
```

- [ ] **Step 2: Run** `uv run pytest tests/test_claude_gateway.py -v` → FAIL.
- [ ] **Step 3: Implement.** `anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=3)`; call `self._client.messages.parse(model=CLAUDE_MODEL, max_tokens=16000, system=system, messages=[{"role": "user", "content": content}], output_format=schema, output_config={"effort": effort})`. Ledger line `{"ts", "service": "anthropic", "kind", "model", "input_tokens", "output_tokens", "usd"}` written for every response (refusals included) with the same OSError-tolerant append used in `FalGateway`; then raise `ClaudeError(f"refusal: {category}")` on `stop_reason == "refusal"`, `ClaudeError("max_tokens")` on truncation, `ClaudeError("no parsed output")` when `parsed_output is None`. Catch `anthropic.APIError` (and subclasses) → `ClaudeError(str(e))`. Add `ANTHROPIC_API_KEY=` to `.env.example`; add `FakeClaude` to `tests/fakes.py`.
- [ ] **Step 4: Run** `uv run pytest -v` → PASS. **Step 5: Commit** `feat: Claude gateway with structured output and cost ledger`.

---

### Task 2: Content models and schedule

**Files:**
- Create: `src/keira/content.py`, `src/keira/schedule.py`
- Test: `tests/test_content.py`, `tests/test_schedule.py`

**Interfaces:**
- Consumes: `character.Scene`.
- Produces (`content.py`, pydantic):
  - `WeeklyArc`: `week_start: date` (a Monday), `title: str`, `beats: list[str]` (exactly 7, Mon→Sun)
  - `PlannedItem`: `id: str` (`"story_1"`… / `"feed"`), `kind: Literal["story", "feed"]`, `la_time: time`, `scene: Scene`, `overlay_text: str | None` (≤ 60 chars, stories only), `caption: str | None` (feed only, ≤ 2200, ends with `#virtualcreator`)
  - `DayPlan`: `date: date`, `arc_beat: str`, `items: list[PlannedItem]`, `manual_tasks: list[str]`, `life_log_entry: str`
  - `QAResult`: `passed: bool`, `same_person: bool`, `beauty_mark: Literal["left_cheek", "right_cheek", "not_visible"]`, `issues: list[str]`
  - `validate_day_plan(plan: DayPlan) -> list[str]` — returns rule violations (empty = valid).
- Produces (`schedule.py`):
  - `LA = ZoneInfo("America/Los_Angeles")`, `TR = ZoneInfo("Europe/Istanbul")`
  - `STORY_SLOTS: dict[str, tuple[time, time]]` = morning 08:00–09:00, midday 11:00–13:00, afternoon 15:00–17:00, evening 19:00–21:00
  - `FEED_WEEKDAYS = {0, 2, 4}`, `FEED_TIME = time(12, 0)`
  - `slot_of(t: time) -> str | None`; `is_feed_day(d: date) -> bool`; `week_start(d: date) -> date`
  - `to_tr(d: date, t: time) -> datetime` (aware, Europe/Istanbul)

- [ ] **Step 1: Write failing tests**

```python
def test_tr_times_across_dst():
    assert to_tr(date(2026, 10, 31), time(8, 0)).strftime("%H:%M") == "18:00"
    assert to_tr(date(2026, 11, 2), time(8, 0)).strftime("%H:%M") == "19:00"

def test_feed_days_and_week_start():
    assert is_feed_day(date(2026, 10, 26)) and not is_feed_day(date(2026, 10, 27))
    assert week_start(date(2026, 11, 1)) == date(2026, 10, 26)

def test_validate_day_plan_rules():   # builds a valid 5-story Monday plan, then mutates it
    assert validate_day_plan(valid_monday) == []
    # each mutation yields a message containing the quoted word:
    # 3 stories → "4-6"; no evening story → "evening"; overlay 61 chars → "60";
    # Monday without feed → "feed"; feed on Tuesday → "feed"; caption without #virtualcreator → "#virtualcreator";
    # story at 14:00 (outside slots) → "slot"; duplicate ids → "duplicate"
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -v` → PASS. **Step 5: Commit** `feat: content models and LA/TR schedule`.

---

### Task 3: File store and budget guard

**Files:**
- Create: `src/keira/store.py`, `src/keira/budget.py`
- Test: `tests/test_store.py`, `tests/test_budget.py`

**Interfaces:**
- Consumes: `WeeklyArc`, `DayPlan` (Task 2); ledger lines (Task 1 / Phase 1).
- Produces (`store.py`, all paths under `data_dir`):
  - `save_arc(data_dir, arc) / load_arc(data_dir, week_start) -> WeeklyArc | None` — `arcs/<week_start>.json`
  - `day_dir(data_dir, d) -> Path` — `days/<YYYY-MM-DD>/`
  - `save_plan / load_plan(data_dir, d) -> DayPlan | None` — `plan.json`
  - `item_path(data_dir, d, item_id, stage: Literal["raw", "final"]) -> Path` — `items/<id>.raw.png` / `items/<id>.png`
  - `mark_item(data_dir, d, item_id, status: Literal["ready", "failed"], note: str = "")`, `item_status(data_dir, d) -> dict[str, dict]` — `status.json`
  - `append_life_log(data_dir, d, text)`, `recent_life_log(data_dir, before: date, days: int = 14) -> list[tuple[date, str]]` — `life_log.jsonl` (one entry per date; re-appending a date replaces it)
  - Every JSON write is atomic (temp file + replace).
- Produces (`budget.py`):
  - `BudgetGuard(ledger_path, monthly_limit=100.0, warn_at=80.0, daily_cap=5.0)`; `month_spend(today: date) -> float`; `day_spend(today: date) -> float`; `can_spend(today: date, usd: float, kind: str) -> bool` — False if `day_spend + usd > daily_cap` (every kind), or if `kind in {"video", "voice"}` and `month_spend + usd > monthly_limit` (spec §5: at 100 USD video/voice stop, story images continue); `warning(today) -> str | None` (Turkish text when month ≥ 80).
  - Spend dates use the ledger `ts` converted to LA date.

- [ ] **Step 1: Write failing tests** — round-trips for arc/plan/status/life log (including a `ü` in `data_dir`); `recent_life_log` returns newest-first, limited window, re-append replaces; `test_budget_daily_cap` (ledger with 4.90 today → `can_spend(today, 0.2, "render")` False, tomorrow True); `test_budget_month_limit_only_blocks_video_voice` (month at 99.99 → `can_spend(.., 0.05, "render")` True, `(.., 0.05, "video")` False); `test_budget_month_and_warning` (79 → no warning; 81 → warning contains "80"); enqueued lines and lines without `usd` are ignored.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS. **Step 5: Commit** `feat: file store and budget guard`.

---

### Task 4: Planner (weekly arc + day plan) and weather

**Files:**
- Create: `src/keira/planner.py`, `src/keira/weather.py`
- Modify: `character/keira.yaml` (beauty-mark trait — see Global Constraints)
- Test: `tests/test_planner.py`, `tests/test_weather.py`

**Interfaces:**
- Consumes: `ClaudeGateway.parse` / `FakeClaude`, `Character`, `WeeklyArc`, `DayPlan`, `validate_day_plan`, `schedule.*`, `store.recent_life_log` output.
- Produces:
  - `weather.la_forecast(d: date) -> str | None` — Open-Meteo `https://api.open-meteo.com/v1/forecast` (lat 34.05, lon −118.24, `daily=temperature_2m_max,temperature_2m_min,weather_code`, `timezone=America/Los_Angeles`, `start_date=end_date=d`); returns e.g. `"sunny, 18–27°C"`; any error/timeout (10 s) → `None`.
  - `SYSTEM_PROMPT: str` built once from the character file (persona, pillars, boundaries, transparency, fixed traits, the Phase 2 rules from Global Constraints) — stable text, no dates, so it caches.
  - `plan_week(claude, character, week_start: date, recent_log) -> WeeklyArc` (kind `"plan_week"`, effort `"high"`)
  - `plan_day(claude, character, d: date, arc: WeeklyArc, recent_log, weather: str | None) -> DayPlan` (kind `"plan_day"`, effort `"high"`). The user message gives: date + weekday, whether it is a feed day, the arc title and today's beat, the slot table, weather (or "unknown"), US holidays/observances the model knows for that date, the last 14 life-log entries. After parsing, run `validate_day_plan`; if it returns violations, call `parse` **once more** with the violations appended as a correction note; still invalid → `ClaudeError("invalid plan: …")`.
  - Reels are not generated in Phase 2: the prompt tells the model to put at most one reels idea per day into `manual_tasks` as `"Reels idea: …"`.

- [ ] **Step 1: Write failing tests (FakeClaude only)** — `test_plan_day_passes_context` (user content contains the date, `feed day: yes` on a Monday, the beat, the weather string, the newest life-log entry); `test_plan_day_retries_once_on_invalid` (first result invalid, second valid → 2 calls, second user content contains the violation text); `test_plan_day_gives_up_after_second_invalid` → `ClaudeError("invalid plan")`; `test_system_prompt_is_stable` (two builds equal; contains "left cheek", "#virtualcreator", "no politics"); weather tests monkeypatch `httpx.get` for success and for an exception (→ `None`).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement**, and change the `keira.yaml` trait to `"small beauty mark on her left cheek, just below the outer corner of her left eye"`; update any Phase 1 test that asserted the old wording. **Step 4: Run** `uv run pytest -v` → PASS. **Step 5: Commit** `feat: Claude planner for weekly arc and daily plan`.

---

### Task 5: Image composer and render sizes

**Files:**
- Create: `src/keira/compose.py`, `assets/fonts/Poppins-SemiBold.ttf`, `assets/fonts/OFL.txt`
- Modify: `src/keira/render.py` (keyword `image_size: str = "portrait_4_3"`)
- Test: `tests/test_compose.py`, `tests/test_render.py` (one new test)

**Interfaces:**
- Produces:
  - `render(..., *, image_size: str = "portrait_4_3")` — passes the value through; Phase 1 behavior unchanged by default.
  - `to_story(raw: Path, out: Path, overlay_text: str | None) -> Path` — cover-resize to 1080×1920 (LANCZOS, center crop), then, if text, draw it in Poppins SemiBold 54 px, white with a 3 px dark outline, centered horizontally, wrapped to ≤ 22 chars per line, block centered at y = 72% of height; saves PNG.
  - `to_feed(raw: Path, out: Path) -> Path` — cover-resize/center-crop to 1080×1350.
  - `mirror(path: Path) -> Path` — horizontal flip in place (atomic write).
- Download the font from `https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-SemiBold.ttf` and its `OFL.txt` from `https://github.com/google/fonts/raw/main/ofl/poppins/OFL.txt` into `assets/fonts/` (commit both).

- [ ] **Step 1: Write failing tests** — sizes are exactly (1080, 1920) / (1080, 1350) from a 576×1024 and a 768×1024 input; overlay changes pixels only in the lower half band and `None` changes nothing beyond resize; a 70-char overlay wraps to ≥ 3 lines without raising; `mirror` twice returns the original pixels; `render(..., image_size="portrait_16_9")` sends that value.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS. **Step 5: Commit** `feat: story/feed composer with text overlay`.

---

### Task 6: QA checker

**Files:**
- Create: `src/keira/qa.py`
- Test: `tests/test_qa.py`

**Interfaces:**
- Consumes: `ClaudeGateway.parse` / `FakeClaude`, `QAResult`, `REFERENCE_IMAGE`, `PlannedItem`.
- Produces:
  - `check_image(claude, reference: Path, candidate: Path, item: PlannedItem) -> QAResult` (kind `"qa"`, effort `"low"`). Content = `[reference image block, candidate image block, text]` (base64 image blocks; the `.webp` reference is sent as `image/webp`, candidates as `image/png`). The text asks: same person as the reference (face shape, eyes, nose, lips, hair)? beauty-mark position (her left cheek / her right cheek / not visible — explaining that her left is the viewer's right)? any visible text, letters, logos or signage? hands/fingers malformed? earrings mismatched between ears? anything sexualized or not matching the planned scene? `passed` must be false for any of these.
  - `only_mirror_issue(r: QAResult) -> bool` — True when `same_person` is True, `beauty_mark == "right_cheek"`, and `issues` has exactly one entry that mentions "beauty mark".

- [ ] **Step 1: Write failing tests** — content has 2 image blocks then 1 text block, media types `image/webp` and `image/png`; schema passed is `QAResult`; `only_mirror_issue` truth table (passes only the one case above).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS. **Step 5: Commit** `feat: Claude vision QA against the reference`.

---

### Task 7: Daily orchestrator, summary and CLI

**Files:**
- Create: `src/keira/daily.py`
- Modify: `src/keira/cli.py`
- Test: `tests/test_daily.py`, `tests/test_cli.py` (new cases)

**Interfaces:**
- Consumes: everything above.
- Produces:
  - `DayReport` (dataclass): `date`, `ready: list[str]`, `failed: list[tuple[str, str]]`, `skipped_budget: list[str]`, `manual_tasks: list[str]`, `spend_today: float`, `month_spend: float`, `warning: str | None`
  - `run_day(d: date, *, fal, claude, settings, character, lora, guard: BudgetGuard) -> DayReport`:
    1. `arc = load_arc(week_start(d))` or `plan_week(...)` + `save_arc`.
    2. `plan = load_plan(d)` or `plan_day(...)` + `save_plan` (a planner `ClaudeError` propagates; nothing else is written).
    3. For each item not `ready` in `item_status`: before each paid step check `guard.can_spend(d, estimate, kind)` (`"render"` 0.035, `"qa"` 0.03); if not allowed → `skipped_budget`. Up to 3 attempts: render to `raw` (`portrait_16_9` story / `portrait_4_3` feed) → `check_image` → pass: compose to `final`, `mark_item(ready)`; `only_mirror_issue`: `mirror(raw)`, compose, `mark_item(ready, note="mirrored")` with **no** new render or QA call; else retry. A fal `GatewayError` counts as a failed attempt. After 3 → `mark_item(failed, note=last issues)`.
    4. `append_life_log(d, plan.life_log_entry)`; write `summary_tr.md` (see below) into the day dir; return the report.
  - `summary_tr(plan, report) -> str` — the Turkish morning message from spec §4 step 2, e.g. `☀️ Keira'nın 26 Ekim günü — 5 story + 1 post`, `📖 Hikâye: <arc title>, <weekday>`, one line per item with **TR time** and overlay/caption start, `✋ Bugün elle:` list (or `yok`), `💸 Bugün: $x (ay: $y / $100)`, the budget warning if any, and failed/skipped items.
  - CLI: `keira week plan [--date D]`, `keira day run [--date D]` (default: tomorrow in LA), `keira budget`. `day run` prints the summary; user errors exit 2 as in Phase 1.

- [ ] **Step 1: Write failing tests (FakeGateway + FakeClaude, tmp data_dir)**

```python
def test_run_day_happy_path(tmp_path): ...   # Monday: 5 stories + feed ready; finals exist at 1080x1920 / 1080x1350; summary has "18:00" for an 08:00 story on 2026-10-26
def test_run_day_resumes_without_repaying(tmp_path): ...  # second run: zero new fal/claude calls
def test_qa_mirror_fix_costs_nothing(tmp_path): ...       # QA says right_cheek only → 1 render + 1 QA total, note "mirrored"
def test_item_fails_after_three_attempts(tmp_path): ...    # 3 renders, status failed, others still ready
def test_run_day_stops_at_daily_cap(tmp_path): ...        # ledger pre-filled to 4.99 today → no fal calls, all items in skipped_budget, summary lists them
def test_run_day_planner_failure_writes_nothing(tmp_path): ...  # FakeClaude raises ClaudeError on plan_day → no plan.json, no images, no life-log entry
def test_cli_day_run_without_anthropic_key_exits_2(...): ...
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -v` → all PASS, output pristine. **Step 5: Commit** `feat: daily run orchestrator and Turkish summary`.

---

### Task 8: Real dry run with the user (paid)

Run by the controller with the user, not by a subagent. Needs `ANTHROPIC_API_KEY` in `.env`. Estimated cost per day ≈ $0.35 fal + $0.25 Claude ≈ **$0.60**; fal balance after Phase 1 ≈ $5.90.

- [ ] **Step 1:** Verify `claude-opus-5-5`, `messages.parse` and the vision block format against the installed `anthropic` SDK with one tiny real call (≈ $0.01). Fix and re-test if anything differs.
- [ ] **Step 2:** `keira week plan` for the week of 2026-10-26; show the arc to the user.
- [ ] **Step 3:** `keira day run --date 2026-10-26` (Monday: stories + feed). Send the summary and a contact sheet of the finals to the user; ask for corrections to tone, overlays, scenes.
- [ ] **Step 4:** Apply prompt corrections (if any) as a normal reviewed change, then run the remaining days of the week **only with the user's go-ahead** (≈ $3.60 for 6 days). Phase 2 is done when the user accepts a full week of content.
- [ ] **Step 5:** Report total spend by service from the ledger.
