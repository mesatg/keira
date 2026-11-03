# Phase 3 — WhatsApp Approval & Instagram Publishing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keira runs by herself in the cloud: every night the day is produced (`run_day`), at 10:00 TR the user gets the Turkish summary on WhatsApp with approve / reject / regenerate buttons, and approved items are published to Instagram at their LA times with the AI label — stories one by one, the weekly photo dump as a carousel.

**Architecture:** One FastAPI app on Railway with a persistent volume mounted at the data dir. Inside it: an APScheduler job set (produce, morning message, reminder, publish tick, token refresh), a WhatsApp webhook, and a `/media/{token}` route that serves finished images to Instagram (no external storage). All state stays in the existing file store; approvals and publish results are added to each day's `status.json`. Meta APIs are wrapped in two gateways (`InstagramGateway`, `WhatsAppGateway`) with fakes for tests, mirroring `FalGateway`.

**Tech Stack:** Python 3.11, FastAPI, uvicorn, APScheduler 3.x, httpx, existing `keira` package; Railway (Dockerfile, one volume).

**Spec:** `docs/superpowers/specs/2026-10-22-keira-ai-influencer-design.md` §4–§5, §9.3, plus the design changes the user approved on 2026-10-25: Instagram API with Instagram Login (no Facebook page), `is_ai_generated=true` on every container, the app serves its own media (no R2), file store on a Railway volume (no Postgres).

## Live account facts (set up with the user 2026-11-03)

- Instagram: @kei.inla, account_type BUSINESS, IG user id in `.env`, token generated 2026-11-03 (60 days).
- WhatsApp: Cloud API test number +1 555 152 7038 on app **keira-wa** in business portfolio **Esat Gözütok** (the kei.inla portfolio has a stuck WABA and cannot be used for WhatsApp). `META_APP_SECRET` is keira-wa's secret.
- Morning template: name `keira_morning`, category Utility (Bilgilendirme), language Turkish, no header/footer/buttons, body: `Günaydın efendim. Bugünkü içerik planınız için onay talebi oluşturuldu: {{1}}. Lütfen inceleyip onaylayın.` — `{{1}}` is the short count line, e.g. `5 story, 1 post`.
- Still to do at go-live: permanent `WA_TOKEN` via a system user in the Esat Gözütok portfolio; webhook URL + `WA_VERIFY_TOKEN` in keira-wa.

## Global Constraints

- Instagram endpoints on `https://graph.instagram.com/{IG_API_VERSION}`; `IG_API_VERSION` lives only in `config.py` and is verified against Meta docs in Task 8 before the first real call.
- Every Instagram media container (story, single image, carousel parent) is created with `is_ai_generated=true`; carousel children carry `is_carousel_item=true` and no AI flag (the flag goes on the parent).
- Instagram limit: the account's `content_publishing_limit` reports `quota_total` (100 per 24 h for @kei.inla on 2026-11-03; a carousel counts as one). The publisher stops and alerts at 90% of `quota_total`.
- Secrets only in env/`.env`: `IG_ACCESS_TOKEN`, `IG_USER_ID`, `WA_TOKEN`, `WA_PHONE_NUMBER_ID`, `WA_TO`, `WA_VERIFY_TOKEN`, `META_APP_SECRET`, `PUBLIC_BASE_URL`, `ADMIN_TOKEN` (plus the existing `FAL_KEY`, `ANTHROPIC_API_KEY`). Never logged or echoed in WhatsApp messages.
- WhatsApp webhook POSTs are rejected unless `X-Hub-Signature-256` matches HMAC-SHA256(`META_APP_SECRET`, raw body). Messages from any number other than `WA_TO` are ignored.
- Media URLs are `{PUBLIC_BASE_URL}/media/{token}` with a random 32-hex token per item; unknown tokens return 404; no directory listing.
- Times: schedules are expressed in Europe/Istanbul for the user-facing jobs (produce 07:00, morning message 10:00, reminder 16:00) and LA for publishing (each item's `la_time` on its date). DST rules from Phase 2 apply.
- Approval rules (spec §4): "approve all" or per item; regenerate takes an optional note and re-runs that item only; if no decision by the first story's publish time, QA-passed **stories** publish anyway and **posts** wait for approval (until the day ends, then they are dropped and reported).
- Budget guard from Phase 2 applies unchanged to regeneration; publishing is free.
- No test reaches Meta, fal or Anthropic; `FakeInstagram`, `FakeWhatsApp`, `FakeGateway`, `FakeClaude` only.

## Review Focus

- A webhook with a bad or missing signature, or from another phone number, changes nothing. Test: `test_webhook_rejects_bad_signature`, `test_webhook_ignores_other_numbers` (Task 4).
- The publish tick runs twice for the same minute (restart, overlap) → each item is published at most once. Test: `test_publish_tick_is_idempotent` (Task 5).
- Instagram returns an error for one story → retried 3 times, then the user is told; other items still publish. Test: `test_publish_failure_alerts_and_continues` (Task 5).
- No approval by the first slot → stories publish, posts wait, and the summary says so. Test: `test_unapproved_day_publishes_stories_only` (Task 5).
- The container is still processing when we try to publish → we poll status and only publish when `FINISHED`. Test: `test_waits_for_container_finished` (Task 2).

---

## File Structure

```
src/keira/config.py            + Meta settings, IG_API_VERSION, schedule constants
src/keira/instagram.py         InstagramGateway (containers, carousel, publish, status, token refresh, limit)
src/keira/whatsapp.py          WhatsAppGateway (template, text, image+buttons), parse_webhook(), verify_signature()
src/keira/approval.py          per-item decision state on top of store; apply_decision(); deadline rule
src/keira/publisher.py         publish_due(now) tick; media tokens
src/keira/app.py               FastAPI: /health, /media/{token}, /webhook (GET verify, POST), /admin/run (token-protected)
src/keira/jobs.py              APScheduler wiring: produce, morning, reminder, publish tick, token refresh
Dockerfile, railway.json       deploy
tests/fakes.py                 + FakeInstagram, FakeWhatsApp
```

---

### Task 1: Settings and Meta config

**Files:** Modify `src/keira/config.py`, `.env.example`, `pyproject.toml` (add `fastapi`, `uvicorn[standard]`, `apscheduler>=3.10,<4`); Test: `tests/test_config.py`

**Interfaces — Produces:**
- `Settings` gains `ig_access_token`, `ig_user_id`, `wa_token`, `wa_phone_number_id`, `wa_to`, `wa_verify_token`, `meta_app_secret`, `public_base_url`, `admin_token` (all `str = ""`).
- `IG_API_VERSION = "v24.0"`, `IG_BASE = "https://graph.instagram.com"`, `WA_BASE = "https://graph.facebook.com"`, `WA_API_VERSION = "v24.0"`.
- `TR_PRODUCE = time(7, 0)`, `TR_MORNING = time(10, 0)`, `TR_REMINDER = time(16, 0)`, `IG_DAILY_SAFETY_LIMIT = 45`.

- [ ] Test: env vars populate the new fields; `.env.example` lists every new key empty. Run → FAIL. Implement. Run → PASS. Commit `feat: Meta settings for phase 3`.

---

### Task 2: Instagram gateway

**Files:** Create `src/keira/instagram.py`; Modify `tests/fakes.py`; Test: `tests/test_instagram.py`

**Interfaces — Produces:**
- `class InstagramError(Exception)`
- `InstagramGateway(settings, client: httpx.Client | None = None)`; raises `InstagramError` if token or user id empty.
  - `create_story(image_url: str) -> str` — POST `/{user_id}/media` with `image_url`, `media_type=STORIES`, `is_ai_generated=true` → container id
  - `create_image(image_url: str, *, carousel_item: bool) -> str` — carousel items: `is_carousel_item=true`, no AI flag
  - `create_carousel(children: list[str], caption: str) -> str` — `media_type=CAROUSEL`, `children=",".join(ids)`, `caption`, `is_ai_generated=true`
  - `wait_finished(container_id: str, *, tries: int = 10, delay_s: float = 3.0) -> None` — GET `/{id}?fields=status_code` until `FINISHED`; `ERROR`/`EXPIRED` or tries exhausted → `InstagramError`
  - `publish(container_id: str) -> str` — POST `/{user_id}/media_publish` `creation_id` → media id
  - `publishing_usage() -> int` — GET `/{user_id}/content_publishing_limit?fields=quota_usage`
  - `refresh_token() -> tuple[str, int]` — GET `{IG_BASE}/refresh_access_token?grant_type=ig_refresh_token&access_token=…` → (new token, expires_in seconds)
  - All calls send `access_token` as a query param, timeout 30 s; non-2xx → `InstagramError` with Meta's `error.message` (never the token).
- `tests/fakes.FakeInstagram` with the same methods, recording calls, configurable failures and `status_sequence`.

- [ ] Tests with `httpx.MockTransport`: story container params include `media_type=STORIES` and `is_ai_generated=true`; carousel child has no AI flag and parent has it; `test_waits_for_container_finished` (IN_PROGRESS, IN_PROGRESS, FINISHED → 3 GETs); ERROR status raises; error body message surfaces without the token. Run → FAIL. Implement. Run → PASS. Commit `feat: Instagram publishing gateway`.

---

### Task 3: WhatsApp gateway and webhook parsing

**Files:** Create `src/keira/whatsapp.py`; Modify `tests/fakes.py`; Test: `tests/test_whatsapp.py`

**Interfaces — Produces:**
- `WhatsAppGateway(settings, client=None)`; POST `{WA_BASE}/{WA_API_VERSION}/{phone_number_id}/messages`, bearer `WA_TOKEN`.
  - `send_template(name: str, lang: str, body_params: list[str]) -> None` (business-initiated; template `keira_morning`, lang `tr`, one param = short headline)
  - `send_text(text: str) -> None` (≤ 4096 chars; longer text is split)
  - `send_image_with_buttons(image_url: str, caption: str, buttons: list[tuple[str, str]]) -> None` — interactive `button` message, header image, ≤ 3 buttons (id, title ≤ 20 chars)
  - `send_buttons(text: str, buttons: list[tuple[str, str]]) -> None`
- `verify_signature(app_secret: str, raw_body: bytes, header: str | None) -> bool` (constant-time compare)
- `parse_webhook(payload: dict) -> list[Incoming]` where `Incoming(from_number: str, kind: Literal["button", "text"], value: str)`; button replies give the button id, text gives the body; status callbacks are ignored.
- Button id format: `approve_all:{date}`, `review:{date}`, `ok:{date}:{item}`, `no:{date}:{item}`, `regen:{date}:{item}`.
- `FakeWhatsApp` records sent messages.

- [ ] Tests: message JSON shapes for each send; `verify_signature` true/false/None; `parse_webhook` on real-shaped sample payloads (button reply, text, status-only). Run → FAIL. Implement. Run → PASS. Commit `feat: WhatsApp gateway and webhook parsing`.

---

### Task 4: Approval state and webhook endpoint

**Files:** Create `src/keira/approval.py`, `src/keira/app.py` (webhook + health only in this task); Test: `tests/test_approval.py`, `tests/test_app_webhook.py`

**Interfaces — Produces:**
- In `status.json` each item may gain `decision: "approved" | "rejected" | "regenerate"`, `decision_note: str`, `media_token: str`, `published_id: str`, `publish_error: str`.
- `approval.apply_decision(data_dir, d, item_id | None, decision, note="") -> None` (`item_id=None` = all ready items); `regenerate` moves the item's raw/final files to `items/old/`, removes its status entry, and — when a note is given — appends `"; creator note: {note}"` to that item's `scene.setting` in `plan.json`, so the next `run_day` re-produces it under the normal budget guard.
- `approval.pending_note(data_dir, d) -> str | None` — when the user sends free text right after pressing regenerate, that text becomes the note (state kept in `data_dir/pending_regen.json`, expires after 30 min).
- `app.create_app(settings, *, wa, run_regen) -> FastAPI` with `GET /health`, `GET /webhook` (verify with `hub.mode=subscribe`, `hub.verify_token == WA_VERIFY_TOKEN` → echo `hub.challenge`), `POST /webhook` (signature check → parse → only `WA_TO` → `apply_decision` → reply with a short Turkish confirmation via `wa.send_text`; regenerate triggers `run_regen(date)` in a background task).
- `review:{date}` sends each ready item as `send_image_with_buttons` with buttons `✅ Onayla` / `❌ Reddet` / `🔄 Yeniden`.

- [ ] Tests (FastAPI TestClient, FakeWhatsApp): verify handshake; `test_webhook_rejects_bad_signature` → 403, nothing changed; `test_webhook_ignores_other_numbers`; approve_all marks every ready item approved; regen + follow-up text sets the note and calls `run_regen`; review sends one message per ready item. Run → FAIL. Implement. Run → PASS. Commit `feat: approval state and WhatsApp webhook`.

---

### Task 5: Publisher and media serving

**Files:** Create `src/keira/publisher.py`; Modify `src/keira/app.py` (`/media/{token}`); Test: `tests/test_publisher.py`, `tests/test_app_media.py`

**Interfaces — Produces:**
- `publisher.ensure_media_tokens(data_dir, d) -> None` — assigns a token to every ready item lacking one.
- `publisher.media_path(data_dir, token) -> Path | None` — resolves a token by scanning `days/*/status.json` (cache in memory).
- `publisher.publish_due(now_utc: datetime, *, data_dir, ig, wa, base_url) -> list[str]`:
  - Considers the LA dates of `now` and the day before.
  - A story is due when `now_la >= item la_time` on its date, it is ready, not published, and either `decision == "approved"` or (no decision and `now_la >=` the day's first story time — the deadline rule); `rejected` never publishes.
  - The post (all `post_*` items) is due at `FEED_TIME` only if `post_1` is approved (all ready post items go into one carousel in id order, caption from `post_1`); unapproved posts are dropped at the end of the LA day and reported.
  - Before publishing, `ig.publishing_usage() >= 45` → stop and alert once.
  - Each publish: create container(s) → `wait_finished` → `publish`; up to 3 tries per item with 10 s gaps; on final failure record `publish_error` and `wa.send_text` an alert; continue with other items.
  - Writes `published_id` immediately after success (atomic), so a second tick in the same minute does nothing.
- `GET /media/{token}` → `FileResponse` (image/png) or 404.

- [ ] Tests (FakeInstagram, FakeWhatsApp, tmp data dir with a fake day): approved story due → one STORIES container + publish; `test_publish_tick_is_idempotent`; rejected never publishes; `test_unapproved_day_publishes_stories_only`; carousel built from 3 post items with caption from post_1; `test_publish_failure_alerts_and_continues`; quota ≥ 45 stops with one alert; media route 200/404 and no path traversal (`../`). Run → FAIL. Implement. Run → PASS. Commit `feat: publisher and media serving`.

---

### Task 6: Morning message, reminder and jobs

**Files:** Create `src/keira/jobs.py`; Modify `src/keira/daily.py` (summary gets a short headline for the template), `src/keira/app.py` (start scheduler in lifespan; `POST /admin/run/{job}` with `Authorization: Bearer ADMIN_TOKEN`); Test: `tests/test_jobs.py`

**Interfaces — Produces:**
- `jobs.produce(settings, now_utc)` — target = LA date of `now` + 1 day (at TR 07:00 that is the coming LA day); runs `run_day` (Phase 2) then `ensure_media_tokens`.
- `jobs.morning(settings, wa, now_utc)` — `send_template("keira_morning", "tr", [headline])`, then `send_text(summary_tr)` and `send_buttons(...)` with `approve_all:{d}` / `review:{d}`; skipped if the day has no ready items (sends the failure summary instead).
- `jobs.reminder(...)` — only if no decision exists yet for that day.
- `jobs.publish_tick(...)` — every minute → `publish_due`.
- `jobs.refresh_ig_token(...)` — weekly; writes the new token to `data_dir/secrets/ig_token.json` (0600) which `InstagramGateway` prefers over the env value; alerts 7 days before expiry if refresh fails.
- `jobs.schedule_all(scheduler, settings, deps)` — cron triggers with `timezone=Europe/Istanbul` for produce/morning/reminder, interval 60 s for publish, weekly for refresh; `coalesce=True`, `max_instances=1`.

- [ ] Tests: produce picks the right target date across the 2026-11-01 DST change; morning sends template → summary → buttons in that order; reminder skipped when a decision exists; schedule_all registers 5 jobs with the right triggers; admin route rejects a wrong token. Run → FAIL. Implement. Run → PASS. Commit `feat: scheduled jobs and morning message`.

---

### Task 7: Deploy config

**Files:** Create `Dockerfile`, `railway.json`, `docs/deploy.md`; Test: `tests/test_app_boot.py`

- Dockerfile: `python:3.11-slim`, install `uv`, `uv sync --frozen --no-dev`, copy `src`, `character`, `references`, `models`, `assets`; `CMD uvicorn keira.app:app --host 0.0.0.0 --port $PORT`.
- `keira.app:app` is built from env settings with real gateways; `DATA_DIR=/data` (Railway volume).
- `railway.json`: Dockerfile builder, healthcheck `/health`, restart on failure.
- `docs/deploy.md`: the exact Railway steps (new project from GitHub repo or `railway up`, add volume at `/data`, set env vars, copy the current `data/` once through `POST /admin/import` — a token-protected route that accepts a `.tar.gz` of `arcs/ days/ ledger.jsonl life_log.jsonl` and extracts it into `DATA_DIR`, rejecting absolute paths and `..`), and the Meta webhook URL `{PUBLIC_BASE_URL}/webhook`.
- [ ] Test: `create_app` boots with fakes and `/health` returns 200 with `{"ok": true}`; `/admin/import` rejects a wrong token and a tar member named `../x`. Run → FAIL. Implement. Run → PASS. Commit `feat: Railway deploy config`.

---

### Task 8: Live setup with the user (controller + user, not a subagent)

- [ ] Verify `IG_API_VERSION`/`WA_API_VERSION`, the Instagram Login content-publishing params (`STORIES` on this login path, `is_ai_generated`), and the WhatsApp interactive message shape against current Meta docs; fix config/tests if needed.
- [ ] User completes the account checklist (Business account, AI-generated profile label, Meta app with Instagram + WhatsApp, test number, `keira_morning` template approved, tokens) — see the setup guide given in chat.
- [ ] Deploy to Railway; set env vars; copy data; set the WhatsApp webhook; send a test morning message to the user's WhatsApp.
- [ ] One manual test publish of an already-approved story from the accepted test week (with the user's go-ahead), check the AI label on the phone, then delete or keep as the user decides.
- [ ] First live day: produce → morning message → user approves → stories publish at LA times. Phase 3 is done when one full day publishes correctly and the user confirms.
