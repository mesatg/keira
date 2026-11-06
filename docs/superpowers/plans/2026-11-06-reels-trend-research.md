# Reels Trend Research Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A weekly, unfiltered TikTok + Instagram trend report (13 countries), with Claude analysing the top 18 trends. The report is served as a token-protected page, and Şükrü sends its link on Sunday at 10:00 TR together with the morning approval messages.

**Architecture:**
- A new package `src/keira/trends/` holds small, pure units (models, sources, score, report) plus three gateway-backed units (apify, media, analyze).
- `trends/scan.py` orchestrates one scan.
- `jobs.py` schedules the scan (Sunday 04:00 TR, with a retry at 07:00 TR) and the Sunday 10:00 TR announcement.
- `app.py` serves the report and its frames, and adds admin endpoints.
- Every paid call is written to `data/ledger.jsonl`.

**Tech Stack:** Python 3.11, httpx (Apify REST), the existing ClaudeGateway and FalGateway (fal Whisper), ffmpeg (subprocess), FastAPI, APScheduler 3, pydantic 2, pytest (`uv run pytest -q`).

**Spec:** `docs/superpowers/specs/2026-11-06-reels-trend-research-design.md`

## Global Constraints

**Regions:**
- US → `us`
- GB, DE, FR, IT, ES, NL, SE, NO, DK, TR → `europe`
- KR, JP → `asia`

**Analysis and budget limits:**
- Deep analysis covers the top **18** ideas (`TREND_ANALYZE_TOP = 18`).
- Each analysed idea gets 2–3 sample videos and 5 frames per video.
- Weekly scan limit: **5 $** (`TREND_WEEKLY_LIMIT_USD = 5.0`). If the pre-scan estimate exceeds it, the scan does not start and Şükrü tells the user.
- Ledger kinds `trends` (Apify), `trends_analysis` (Claude) and `trends_transcribe` (fal) are added to `HARD_STOP_KINDS`.

**Score weights:**

| Part | Max points |
|---|---|
| Spread | 30 |
| Both platforms | 20 |
| Growth | 25 |
| Engagement | 25 |

Missing data for a part counts as neutral, which is half of that part's points, and is flagged "veri yok".

**Unfiltered:**
- The report and the page list **every** idea.
- Nothing is dropped.
- No automatic choice is made.

**Schedule:**
- Scan: Sunday 04:00 TR, plus one retry at 07:00 TR only if the 04:00 run failed.
- Announcement: Sunday 10:00 TR, right after the morning approval messages. It is sent on its own if the morning summary was already seen.
- It is sent once (`announced_at`).

**Announcement fallbacks:**
- A failed send stays pending and is sent on the user's next incoming WhatsApp message.
- If the report is not ready at 10:00, send `📊 Trend raporu hâlâ hazırlanıyor, bitince linki atacağım.` and announce when the scan ends.
- If the scan failed, send `⚠️ Bu haftanın trend taraması başarısız: {reason}`.

**Announcement text:**

```
📊 Haftanın trend raporu hazır: {n} trend, {k}'i detaylı incelendi. İlk 3: {t1}, {t2}, {t3}. Link: {base}/trends/{week}?t={token}
```

If there are notes, add a line `Not: {notes joined by "; "}`.

**Storage:** Everything lives under `data/trends/<week>/`, where `<week>` is the Sunday's TR date in ISO format.
- `report.json`
- `frames/<idea_id>/*.jpg`
- `raw/*.json`

**Safety and secrets:**
- Tests never call a real or paid API.
- `.env` values are never printed.
- `APIFY_TOKEN` is supplied by the user and is never pasted into chat.

## Review Focus

1. **Daily cap:** Production spend on the same LA day can push `BudgetGuard.can_spend` over the 5 $ daily cap. In that case the scan must refuse and alert, not crash. This is tested in Task 7.
2. **Reruns:** The 07:00 retry and an admin rerun must not run a second paid scan when the 04:00 scan already succeeded. This is tested in Task 7.
3. **Report page access:**
   - A wrong token, a missing token, or a path-traversal frame name (`../report.json`) must return 404.
   - No idea text may inject HTML. Everything is escaped.
   - This is tested in Task 8.
4. **Merging:** Hashtags that differ only by case, `#` or accents (`#Été`, `ete`) must merge. Unrelated keys must stay separate. This is tested in Task 3.
5. **Sunday user flow:** The user may have already opened the morning summary early on Sunday. The trend announcement must still go out at 10:00. This is tested in Task 8.

---

### Task 1: Config, settings and ApifyGateway

**Files:**
- Modify: `src/keira/config.py`
- Modify: `src/keira/budget.py`
- Create: `src/keira/trends/__init__.py` (empty)
- Create: `src/keira/trends/apify.py`
- Test: `tests/test_trends_apify.py`

**Interfaces:**
- Produces:
  - `Settings.apify_token: str = ""`
  - config constants:
    - `TREND_COUNTRIES: dict[str, str]` (country code → region)
    - `TREND_IG_HASHTAGS: list[str]`
    - `TREND_ANALYZE_TOP = 18`
    - `TREND_WEEKLY_LIMIT_USD = 5.0`
    - `APIFY_ACTORS: dict[str, str]`, with keys `tiktok_trends`, `tiktok_videos`, `ig_hashtag`
    - `APIFY_LIMITS: dict[str, int]`, with keys `tiktok_hashtags`, `tiktok_sounds`, `tiktok_videos`, `ig_per_hashtag`, `samples_per_idea`
    - `APIFY_UNIT_USD: dict[str, float]` (per result)
  - `ENDPOINTS["trends_transcribe"] = "fal-ai/whisper"` and its entry in `PRICES_USD`
  - `class ApifyError(Exception)`
  - `ApifyGateway(settings, ledger_path=None, client: httpx.Client | None = None)`
  - `ApifyGateway.run_actor(actor: str, run_input: dict, *, max_usd: float, label: str) -> list[dict]`

- [ ] **Step 1: Choose the actors and their prices (free; read their store pages only).**
  - Open the Apify store pages and README for:
    - `automation-lab/tiktok-creative-center-scraper` (country-filtered trending hashtags, sounds and videos)
    - `clockworks/tiktok-scraper` (sample videos by hashtag, with downloadable video URLs)
    - `apify/instagram-hashtag-scraper` (reels per hashtag)
  - From those pages, record each actor's input field names, output field names and per-result price.
  - Pick a different actor only if one of these is gone or lacks a country filter.
  - Set the constants:
    - `APIFY_LIMITS = {"tiktok_hashtags": 20, "tiktok_sounds": 15, "tiktok_videos": 15, "ig_per_hashtag": 30, "samples_per_idea": 3}`
    - `TREND_IG_HASHTAGS = ["grwm", "outfittransition", "koreanstyle", "ootd", "pov", "fashiontok", "outfitideas", "dayinmylife", "thrifthaul", "streetstyle"]`
  - Copy one example output item per actor (and per item type) from the README into `tests/fixtures/trends/` as `tiktok_hashtag.json`, `tiktok_sound.json`, `tiktok_video.json`, `tiktok_sample.json` and `ig_reel.json`. Task 2 uses these files.

- [ ] **Step 2: Write the failing tests.** Use `httpx.MockTransport`.

```python
def test_run_actor_returns_items_and_logs_usage(tmp_path):
    # POST /v2/acts/automation-lab~tiktok-creative-center-scraper/runs?waitForFinish=300&maxTotalChargeUsd=1.5
    #   -> {"data": {"id": "r1", "status": "SUCCEEDED", "defaultDatasetId": "ds1", "usageTotalUsd": 0.42}}
    # GET /v2/datasets/ds1/items?clean=true -> [{"a": 1}]
    items = gw.run_actor("automation-lab/tiktok-creative-center-scraper", {"x": 1}, max_usd=1.5, label="tiktok:US")
    assert items == [{"a": 1}]
    row = json.loads((tmp_path / "ledger.jsonl").read_text().splitlines()[-1])
    assert row["service"] == "apify" and row["kind"] == "trends" and row["usd"] == 0.42 and row["label"] == "tiktok:US"
    assert request_seen.headers["Authorization"] == "Bearer TOKEN"   # token never in the URL

def test_run_actor_failed_status_raises_and_still_logs(tmp_path):  # status "FAILED", usage 0.1 -> ApifyError, ledger usd 0.1
def test_run_actor_http_error_raises(tmp_path):  # 500 -> ApifyError whose message holds no token
def test_missing_token_raises():  # ApifyGateway(Settings(apify_token="", _env_file=None)) -> ApifyError
def test_trend_kinds_hard_stop():  # {"trends", "trends_analysis", "trends_transcribe"} <= HARD_STOP_KINDS
```

- [ ] **Step 3: Run the tests.** `uv run pytest tests/test_trends_apify.py -q`. Expected: FAIL (import error).

- [ ] **Step 4: Implement.**
  - **Actor IDs:** `/` in the actor ID becomes `~` in the URL.
  - **Polling:** If the run status is still `RUNNING` after `waitForFinish`, poll `GET /v2/actor-runs/{id}?waitForFinish=60` until it reaches a terminal state, up to 20 minutes.
  - **Ledger:** Write the `usageTotalUsd` of every finished run to the ledger, whatever its status.
  - **Errors:** Raise `ApifyError` for any status other than `SUCCEEDED`.
  - **Budget:** Add the three kinds to `HARD_STOP_KINDS`.

- [ ] **Step 5: Run the tests.** `uv run pytest tests/test_trends_apify.py tests/test_budget.py -q`. Expected: PASS.

- [ ] **Step 6: Commit.** Message: `feat: Apify gateway and trend config`.

---

### Task 2: Trend models and source normalisation

**Files:**
- Create: `src/keira/trends/models.py`
- Create: `src/keira/trends/sources.py`
- Test: `tests/test_trends_sources.py` (uses the fixtures from Task 1)

**Interfaces:**
- Produces (pydantic models, in `models.py`):
  - `SampleVideo(url: str, download_url: str | None, views: int | None, likes: int | None, comments: int | None, shares: int | None, caption: str = "", subtitle: str | None = None)`
  - `TrendSignal(platform: Literal["tiktok", "instagram"], country: str | None, kind: Literal["hashtag", "sound", "video"], key: str, title: str, views: int | None, likes: int | None, comments: int | None, shares: int | None, posts_7d: int | None, growth_7d: float | None, sample_videos: list[SampleVideo], seen_at: datetime)`
  - `TrendAnalysis`:
    - `summary`, `hook`, `structure`, `why_it_works` and `kei_version`, all `str`
    - `audio: AudioNote(name: str, kind: Literal["speech", "music", "mixed", "none"], language_bound: bool)`
    - `production: ProductionNote(difficulty: Literal["easy", "medium", "hard"], technique: Literal["t2v", "i2v", "motion_transfer"], est_trial_usd: float)`
    - `kei_fit: Literal["low", "medium", "high"]`
  - `TrendIdea(id: str, title: str, kind: str, signals: list[TrendSignal], countries: list[str], regions: list[str], platforms: list[str], score: float, score_parts: dict[str, float | None], lifecycle: Literal["rising", "peak", "declining", "unknown"], analysis: TrendAnalysis | None = None, analysis_note: str | None = None)`
  - `TrendReport(week: str, token: str, status: Literal["running", "done", "partial", "failed"], started_at: datetime, finished_at: datetime | None, attempts: int, notes: list[str], ideas: list[TrendIdea], spent_usd: float, announced_at: datetime | None = None, announce_pending: bool = False, failure: str | None = None)`
- Produces (functions, in `sources.py`):
  - `normalize_key(text: str) -> str`: lowercase, strip `#`, remove accents (unicodedata NFKD, then drop combining marks), trim.
  - `from_tiktok_trends(items: list[dict], country: str, now: datetime) -> list[TrendSignal]`
  - `from_tiktok_samples(items: list[dict]) -> list[SampleVideo]`
  - `from_instagram(items: list[dict], hashtag: str, now: datetime) -> list[TrendSignal]`: one `hashtag` signal per queried hashtag, with its reels as `sample_videos` and the summed counts.

- [ ] **Step 1: Write the failing tests.**

```python
def test_normalize_key():
    assert normalize_key("#Été") == normalize_key("ete") == "ete"
    assert normalize_key("  #GRWM ") == "grwm"

def test_tiktok_hashtag_fixture_maps_fields():   # kind "hashtag", country "US", key normalized, counts int or None
def test_tiktok_sound_key_uses_sound_id():       # key == f"sound:{id}", title == sound title
def test_tiktok_missing_fields_are_none():       # an item without views/growth -> None, no exception
def test_instagram_groups_reels_under_hashtag(): # 3 reels -> 1 signal, sample_videos len 3, views summed, country None
def test_malformed_item_is_skipped():            # {} in the list -> skipped, others kept
```

- [ ] **Step 2: Run the tests.** `uv run pytest tests/test_trends_sources.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement** `models.py` and `sources.py`. Map the fields exactly as the fixture files from Task 1 show them.

- [ ] **Step 4: Run the tests.** Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat: trend signal models and source mapping`.

---

### Task 3: Merge and score

**Files:**
- Create: `src/keira/trends/score.py`
- Test: `tests/test_trends_score.py`

**Interfaces:**
- Consumes: `TrendSignal`, `TrendIdea` and `TREND_COUNTRIES` from earlier tasks.
- Produces: `build_ideas(signals: list[TrendSignal], *, ig_available: bool) -> list[TrendIdea]`. The result is sorted by score, highest first. `id` is `f"{kind}-{key}"` made URL-safe (`[a-z0-9-]`, max 60 chars).

**Merge rules:**
- Signals with the same `(kind, key)` merge.
- Sounds across platforms merge only when `normalize_key(title)` is equal. Otherwise they stay separate.
- `video`-kind TikTok signals stay as their own ideas, keyed by URL.

**Scoring:**

```python
spread   = 30 * (0.7 * min(len(countries), 5) / 5 + 0.3 * (1 if len(regions) >= 2 else 0))
platform = 20 if both platforms else (10 if not ig_available else 0)        # IG source down -> neutral
growth   = None -> 12.5 ("veri yok"), lifecycle "unknown"
           median growth_7d >= 0.2 -> 25, "rising"
           -0.1 < g < 0.2         -> 12.5, "peak"
           g <= -0.1              -> 5, "declining"
er       = median over sample videos with views > 0 of (likes + comments + 2*shares) / views
engage   = None -> 12.5 ("veri yok"), else 25 * min(er / 0.15, 1)
score    = round(sum, 1); score_parts records each part (None where neutral)
```

- [ ] **Step 1: Write the failing tests.**

```python
def test_same_hashtag_in_three_countries_merges():   # 1 idea, countries ["DE", "KR", "US"], regions {"asia", "europe", "us"}
def test_accented_hashtags_merge():                   # "#Été" (FR) + "ete" (IG) -> 1 idea, platforms both
def test_different_keys_stay_separate():
def test_spread_full_at_five_countries_two_regions(): # score_parts["spread"] == 30
def test_single_country_spread():                     # == 30 * 0.7 * 1 / 5 == 4.2
def test_platform_neutral_when_ig_down():             # ig_available=False -> 10
def test_growth_lifecycle_thresholds():               # 0.5 -> rising 25; 0.0 -> peak 12.5; -0.3 -> declining 5; None -> unknown 12.5
def test_engagement_caps_at_25():
def test_missing_data_is_neutral_not_zero():
def test_sorted_by_score_desc_and_nothing_dropped():  # len(ideas) == number of distinct keys
```

- [ ] **Step 2: Run the tests.** `uv run pytest tests/test_trends_score.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement** `build_ideas`.

- [ ] **Step 4: Run the tests.** Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat: merge trend signals into scored ideas`.

---

### Task 4: Sample media (download, frames, transcript) and ffmpeg in the image

**Files:**
- Create: `src/keira/trends/media.py`
- Modify: `Dockerfile`. Add `RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*` before `WORKDIR`.
- Test: `tests/test_trends_media.py`

**Interfaces:**
- Produces:
  - `download(url: str, dest: Path, *, client: httpx.Client | None = None, max_bytes: int = 80_000_000) -> Path`
  - `extract_frames(video: Path, out_dir: Path, n: int = 5, *, run=subprocess.run) -> list[Path]`. Frames are taken evenly spaced: first `ffprobe` reads the duration, then `ffmpeg -ss {t} -frames:v 1 -vf scale=720:-2` writes `frame_{i}.jpg`.
  - `transcript(sample: SampleVideo, video: Path, fal) -> str | None`. It returns `sample.subtitle` if set. Otherwise it uploads the video with `fal.upload` and calls `fal.run("trends_transcribe", {"audio_url": url})`, returning the `text`. Any `GatewayError` returns `None`.
  - `class MediaError(Exception)`

- [ ] **Step 1: Write the failing tests.** Use a fake `run` that records argv and writes the frame files. Use a FakeGateway for fal.

```python
def test_extract_frames_spaced_evenly():           # duration 10.0, n=5 -> -ss values 1.0, 3.0, 5.0, 7.0, 9.0; returns 5 paths
def test_extract_frames_ffmpeg_failure_raises_media_error():
def test_download_refuses_oversized(tmp_path):     # Content-Length 90_000_000 -> MediaError, no file left
def test_transcript_prefers_subtitle():            # fal.calls == []
def test_transcript_uses_whisper_when_no_subtitle():
def test_transcript_gateway_error_returns_none():
```

- [ ] **Step 2: Run the tests.** `uv run pytest tests/test_trends_media.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.** Stream the download with httpx and stop at `max_bytes`.

- [ ] **Step 4: Run the tests.** Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat: trend sample download, frames and transcript`.

---

### Task 5: Claude analysis

**Files:**
- Create: `src/keira/trends/analyze.py`
- Test: `tests/test_trends_analyze.py`

**Interfaces:**
- Consumes:
  - `ClaudeGateway.parse(kind, *, system, content, schema, effort)`
  - `TrendIdea` and `TrendAnalysis`
  - `load_character()` (for the persona summary)
- Produces: `analyze_idea(idea: TrendIdea, frames: list[Path], transcripts: list[str | None], claude, persona: str) -> TrendAnalysis`. It calls `claude.parse("trends_analysis", ..., schema=TrendAnalysis, effort="medium")`. On `ClaudeError` it retries once, then re-raises.

**Prompt rules:** fix these words in the `SYSTEM` constant.
- Describe what the video does.
- The hook is the first 1–2 seconds.
- Cover the structure: duration, scene count, cut pace, on-screen text pattern.
- Cover the audio: name, speech or music, whether it is tied to one language.
- Explain why it works.
- `kei_version` is one concrete scenario for Keira: a 24-year-old Korean fashion student in LA, posting in English, labelled AI. It is set in her own world (her Koreatown studio, Silver Lake vintage shop, LA streets).
- For production, choose the technique:
  - `motion_transfer` for dance or choreography
  - `i2v` when a still of her can be animated
  - `t2v` otherwise
- Estimate the trial cost.
- `kei_fit` is advisory only. Never refuse or skip a trend for poor fit.

**Content:**
- One text block with: title, countries, platforms, numbers, sample captions and transcripts.
- Then each frame as a base64 `image/jpeg` block, at most 15 frames.

- [ ] **Step 1: Write the failing tests** with `FakeClaude`.

```python
def test_analyze_sends_frames_and_numbers():   # call kind "trends_analysis", schema TrendAnalysis, 10 image blocks, text holds "US" and the views figure
def test_analyze_caps_frames_at_15():
def test_analyze_retries_once_then_raises():   # FakeClaude([ClaudeError("x"), ClaudeError("y")]) -> raises; 2 calls
def test_analyze_retry_succeeds():
```

- [ ] **Step 2: Run the tests.** `uv run pytest tests/test_trends_analyze.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the tests.** Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat: Claude trend analysis`.

---

### Task 6: Report storage and HTML

**Files:**
- Create: `src/keira/trends/report.py`
- Test: `tests/test_trends_report.py`

**Interfaces:**
- Produces:
  - `trends_dir(data_dir: Path, week: str) -> Path`
  - `save_report(data_dir, report: TrendReport) -> None`, an atomic write reusing `store._atomic_write`.
  - `load_report(data_dir, week: str) -> TrendReport | None`
  - `list_weeks(data_dir) -> list[str]` (newest first)
  - `new_token() -> str` (`secrets.token_urlsafe(24)`)
  - `render_html(report: TrendReport, base_url: str) -> str`
  - `render_index(reports: list[TrendReport]) -> str`
  - `announcement_text(report: TrendReport, base_url: str) -> str`. Its wording is the exact copy in Global Constraints. `k` is the number of ideas with an analysis. The top 3 are the first three titles.
  - `frame_path(data_dir, week: str, idea_id: str, name: str) -> Path | None`. It returns `None` unless `name` matches `^frame_\d+\.jpg$`, `idea_id` matches `^[a-z0-9-]{1,60}$`, and the file exists.

**HTML content:**
- **Header:** week, status, notes, total idea count, spend.
- **Cards:** one card per analysed idea, containing:
  - score, plus each part ("veri yok" where None)
  - country flags (regional-indicator emoji from the country codes)
  - platforms
  - lifecycle, with the label "geç kalındı" when declining
  - sample links
  - `<img>` frames, at `/trends/{week}/frames/{id}/{name}?t={token}`
  - every analysis field
  - `analysis_note` when there is one
- **Table:** a table of **all** ideas with rank, title, score, countries, platforms, lifecycle and links.

Rules: escape all text with `html.escape`. Inline CSS only, no external scripts. The page must be readable at phone width.

- [ ] **Step 1: Write the failing tests.**

```python
def test_save_and_load_roundtrip(tmp_path):
def test_html_lists_every_idea():                 # 40 ideas, 18 analysed -> 18 cards, 40 table rows
def test_html_escapes_text():                     # title "<script>x</script>" -> not present raw
def test_html_marks_missing_parts_and_declining():# "veri yok", "geç kalındı"
def test_announcement_text_exact():
def test_announcement_includes_notes_line():
def test_frame_path_rejects_traversal(tmp_path):  # "../report.json", "frame_1.png", idea "../x" -> None
def test_list_weeks_newest_first(tmp_path):
```

- [ ] **Step 2: Run the tests.** `uv run pytest tests/test_trends_report.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the tests.** Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat: trend report storage and page`.

---

### Task 7: Scan orchestration and budget

**Files:**
- Create: `src/keira/trends/scan.py`
- Modify: `tests/fakes.py`. Add `FakeApify(responses: dict[str, list[dict] | Exception], usd: float = 0.1)`. It is keyed by `label` and records calls. When a call succeeds it appends a ledger row of kind `trends` for its `usd`, so budget tests see real spend.
- Test: `tests/test_trends_scan.py`

**Interfaces:**
- Consumes: Tasks 1–6.
- Produces:
  - `estimate_usd() -> float`. It is computed from the limits and the per-result prices:
    - TikTok trend rows: (hashtags + sounds + videos) × 13 countries × the `tiktok_trends` unit price
    - Instagram reels: `ig_per_hashtag` × the number of hashtags × the `ig_hashtag` unit price
    - Sample videos: `TREND_ANALYZE_TOP` × `samples_per_idea` × the `tiktok_videos` unit price
    - Claude analysis: `TREND_ANALYZE_TOP` × `ANALYSIS_EST_USD` (0.08)
    - Transcripts: 54 × `PRICES_USD["trends_transcribe"]`
  - `scan_week(week: str, now_utc: datetime, *, data_dir, apify, claude, fal, guard: BudgetGuard, force: bool = False) -> TrendReport`
  - `SCAN_FAILED_NOTE = "⚠️ Bu haftanın trend taraması başarısız: {reason}"`

**`scan_week` behaviour:**

1. **Existing report.** If one exists with status `done` or `partial` and `force` is false, return it unchanged without any call. If one exists with status `failed` and `attempts >= 2`, and `force` is false, also return it.

2. **Budget check before starting.**
   - If `estimate_usd() > TREND_WEEKLY_LIMIT_USD`, save a `failed` report with failure `tahmini maliyet {x:.2f} $ haftalık 5 $ limitini aşıyor`.
   - If `guard.can_spend(la_today, estimate_usd(), "trends")` is false, save a `failed` report with failure `günlük/aylık bütçe limiti`.
   - In both cases make no Apify call.

3. **Collect.** Save the report with status `running` and `attempts + 1`. Then make one Apify call per TikTok country, labelled `tiktok:{CC}`, and one per Instagram hashtag, labelled `ig:{tag}`. Use `max_usd` = the remaining weekly budget. Save the raw items to `raw/{label}.json`.
   - A failed label adds the note `{CC} verisi alınamadı` or `Instagram #{tag} verisi alınamadı` and the scan continues.
   - If every TikTok label failed, the report status becomes `failed` with failure `Apify verisi alınamadı`.
   - `ig_available` is true when at least one Instagram label succeeded.

4. **Score.** Call `build_ideas(...)`.

5. **Deep analysis.** For each of the top `TREND_ANALYZE_TOP` ideas:
   - If the idea has no samples with `download_url`, fetch samples first. Make one `tiktok_videos` Apify call, labelled `samples:{id}`, with `samples_per_idea` items.
   - Download the samples, extract the frames and get the transcripts.
   - Call `analyze_idea`.
   - **Budget during analysis:** before each idea, if trend ledger spend since `started_at` plus `ANALYSIS_EST_USD` would exceed `TREND_WEEKLY_LIMIT_USD`, stop. Add the note `bütçe limiti: {k} trend incelendi` and set the status to `partial`.
   - **Failures:** a media failure, or a `ClaudeError` after the retry, sets `analysis_note = "inceleme yapılamadı"` and the scan continues.

6. **Finish.** Set the status to `done`, or `partial` if there is any note. Set `spent_usd`, which is the trend kinds in the ledger since `started_at`. Set `finished_at`. Save the report.

7. **Unexpected exceptions** set status `failed` with failure `type(e).__name__`, save the report, and return it.

- [ ] **Step 1: Write the failing tests.**

```python
def test_full_scan_writes_done_report(tmp_path):         # all labels ok -> status done, ideas sorted, 18 analysed (or fewer if fewer ideas)
def test_failed_country_adds_note_and_partial(tmp_path): # tiktok:JP raises -> "JP verisi alınamadı", status partial
def test_all_tiktok_failed_is_failed(tmp_path):
def test_ig_down_keeps_report_with_neutral_platform(tmp_path):
def test_estimate_over_limit_makes_no_calls(tmp_path, monkeypatch):  # monkeypatch APIFY_UNIT_USD high -> apify.calls == []
def test_daily_cap_refusal_is_failed_not_crash(tmp_path):            # ledger pre-filled with 4.9 $ same LA day
def test_done_report_is_not_rescanned(tmp_path):                     # second call: apify.calls unchanged
def test_failed_report_retries_once_then_stops(tmp_path):           # attempts 1 -> runs; attempts 2 -> returns without calls
def test_force_rescans(tmp_path):
def test_budget_stops_analysis_midway(tmp_path):                     # FakeClaude ledger rows push spend past 5 $ -> partial with "bütçe limiti"
def test_analysis_failure_marks_idea_and_continues(tmp_path):
```

- [ ] **Step 2: Run the tests.** `uv run pytest tests/test_trends_scan.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.** Inject `download` and `extract_frames` through module-level names so the tests can monkeypatch them.

- [ ] **Step 4: Run the tests.** Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat: weekly trend scan with budget limits`.

---

### Task 8: Jobs, announcement and app routes

**Files:**
- Create: `src/keira/trends/announce.py`
- Modify: `src/keira/jobs.py`
- Modify: `src/keira/app.py`
- Test: `tests/test_trends_jobs.py`

**Interfaces:**
- Consumes: `scan_week`, `load_report`, `save_report`, `announcement_text`, `render_html`, `render_index` and `frame_path`.
- Produces:
  - `trend_week(now_utc) -> str`: the TR date as an ISO string.
  - `announce_due(settings, wa, now_utc) -> None`: the Sunday 10:00 action.
  - `flush_pending(settings, wa) -> None`
  - `after_scan(settings, wa, report) -> None`
  - `Deps.scan: Callable[[str, datetime, bool], TrendReport] | None = None`
  - job name `"trend_scan"` added to `JOB_NAMES`

**Announcement behaviour:**

`announce_due`:
- **No report, or status `running`:** send `📊 Trend raporu hâlâ hazırlanıyor, bitince linki atacağım.` and set `announce_pending=True`. If there is no report yet, save a stub `running` report so the flag persists.
- **Status `failed`:** send `SCAN_FAILED_NOTE`.
- **Status `done` or `partial`, and `announced_at` is None:** send `announcement_text`.
  - On success, set `announced_at`.
  - On `WhatsAppError`, set `announce_pending=True`.

`after_scan`: when `announce_pending` is true and the scan finished, send the announcement or the failure note, then clear the flag.

`flush_pending`: if the latest report has `announce_pending` set, its status is final (not `running`), and it has not been announced, send the announcement.

**jobs.py:**
- `_run_job("trend_scan")` calls `deps.scan(trend_week(now), now, False)` and then `after_scan`.
- `_run_job("morning")` runs `morning(...)` as before, then calls `announce_due(...)` when `now_utc.astimezone(TR).weekday() == 6`. This happens even when `morning` returned early because the summary had already been seen.
- `schedule_all` adds two triggers:
  - `"trend_scan"`: `CronTrigger(day_of_week="sun", hour=4, minute=0, timezone=TR)`
  - `"trend_scan_retry"`: `CronTrigger(day_of_week="sun", hour=7, minute=0, timezone=TR)`, which runs the same job name `trend_scan`. Because `scan_week` is idempotent, the retry is a no-op after a success.
- `build_default_app` builds `Deps.scan` from the real gateways when `settings.apify_token` is set. When it is missing, `trend_scan` alerts `⚠️ APIFY_TOKEN yok, trend taraması yapılamadı.` once per week.

**app.py routes:**
- `GET /trends?t=` lists every week whose token matches. When none match, it returns 404.
- `GET /trends/{week}?t=` returns the report HTML. A wrong or missing token, or an unknown week, returns 404.
- `GET /trends/{week}/frames/{idea_id}/{name}?t=` returns the JPEG via `frame_path`, or 404.
- `POST /admin/trends/scan?force=false` (admin) runs the scan in the background.
- `POST /admin/trends/{week}/analyze/{idea_id}` (admin) runs a single-idea analysis in the background and saves the result into the report.
- In the webhook, after the incoming messages from `wa_to` are handled, call `flush_pending` inside a try/except.

- [ ] **Step 1: Write the failing tests.** Use `FakeWhatsApp`, `TestClient` and `settings_for` as in `tests/test_jobs.py`.

```python
def test_sunday_morning_sends_summary_then_trend_link(tmp_path):   # order: template, summary, buttons, announcement
def test_announce_even_when_summary_already_seen(tmp_path):
def test_weekday_morning_sends_no_trend_message(tmp_path):
def test_not_ready_sends_wait_message_then_link_after_scan(tmp_path):
def test_failed_scan_sends_failure_note(tmp_path):
def test_announced_only_once(tmp_path):
def test_whatsapp_failure_keeps_pending_and_webhook_flushes(tmp_path):
def test_trend_scan_triggers_sunday_04_and_07_tr():
def test_report_page_requires_token(tmp_path):      # no t -> 404, wrong t -> 404, right t -> 200 with title
def test_frame_route_rejects_traversal(tmp_path):    # ../report.json -> 404
def test_admin_scan_requires_admin(tmp_path):
def test_missing_apify_token_alerts_once(tmp_path):
```

- [ ] **Step 2: Run the tests.** `uv run pytest tests/test_trends_jobs.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the whole suite.** `uv run pytest -q`. Expected: all pass, with the previous 386 plus the new tests.

- [ ] **Step 5: Commit.** Message: `feat: Sunday trend scan, announcement and report page`.

---

### Task 9: Go-live (needs the user at each step)

These steps are not for subagents. The controller does them with the user, in this order:

1. The user opens an Apify account and adds `APIFY_TOKEN` to `.env` and to Railway (`railway variables --set` run by the user, or by the controller only after the user says yes). Never print the value.
2. The user gives an explicit "yes, deploy". Then run `railway up --ci` and check that `/health` returns 200.
3. Show the user `estimate_usd()` and get an explicit yes for the first real scan. Then call `POST /admin/trends/scan`.
4. Check the report page and send the link to the user. Record the real Apify spend against the estimate. If they differ by more than 30 %, propose updated `APIFY_UNIT_USD` values to the user.
5. Update the memory file `reels-trend-workflow.md` with the go-live date and the actual cost.
