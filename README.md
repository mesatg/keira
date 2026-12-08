# Keira: an AI-influencer pipeline

Keira is a **transparently labeled virtual creator**: a Korean woman in her 20s living in Los Angeles, posting in English. Her bio says "virtual creator · AI-generated", and every story and photo post is published with Instagram's `is_ai_generated` flag.

This repository is the system behind her. It plans her week and day, renders her face consistently with a custom-trained LoRA, quality-checks every image with a vision model, sends the day's content to the owner on WhatsApp for approval, publishes approved content through the official Instagram Graph API, and reports on how it performed. A separate reels line researches weekly trends and produces vertical videos.

It is a single-owner production system rather than a framework, but the pieces (a consistent-character pipeline, a budget guard, an approval loop, resumable video production) are written to be read and reused.

- Language: Python 3.11+, packaged with `uv`
- Runs as one Docker service (FastAPI + APScheduler) plus a local CLI
- Test suite: about 1,200 tests, all offline (fakes only, no paid API is ever called)
- License: no license yet (all rights reserved)

## Contents

1. [Status and roadmap](#status-and-roadmap)
2. [Architecture](#architecture)
3. [How the consistent face works](#how-the-consistent-face-works)
4. [Repository map](#repository-map)
5. [Tech stack and external services](#tech-stack-and-external-services)
6. [Setup](#setup)
7. [Configuration](#configuration)
8. [Usage](#usage)
9. [HTTP service and admin routes](#http-service-and-admin-routes)
10. [Data layout](#data-layout)
11. [Tests](#tests)
12. [Deployment](#deployment)
13. [Costs and safety](#costs-and-safety)
14. [Documentation](#documentation)
15. [License](#license)

## Status and roadmap

The specs and plans in `docs/superpowers/` define the phases. Status below is taken from the code and git history; the plan files themselves keep their checkboxes unticked, so they are not a progress record.

| Phase | Scope | State |
|---|---|---|
| 1. Face | Character bible, candidate dataset, LoRA training | Done. LoRA v3 (47 images) is the current model |
| 2. Production pipeline | Weekly arc, daily plan, render, QA, compose, memory, budget guard (`keira day run`) | Done; accepted after a 7-day test week (2026-10-26 to 2026-11-01) |
| 3. Approval and publishing | WhatsApp approval bot, Instagram publisher, Railway deployment | Implemented. Stories and photo posts publish automatically; feed posts are gated by `PUBLISH_POSTS` |
| 4. Analytics | Story insights capture, weekly WhatsApp report, new-media watch | Implemented in basic form (see below). Learning loop back into the planner is not built |
| Reels A: trend research | Weekly Apify scan, deterministic scoring, Claude deep analysis, HTML report | Implemented |
| Reels B: reels production | Claude writes a free-form plan, tool catalog on fal.ai, ElevenLabs voice, ffmpeg montage, per-reel budget cap | Implemented. Reels are produced on request and shared by hand |
| Later | Automatic reels publishing (Instagram, TikTok), comment-reply drafts | Not started |

Analytics today means: story insights collected hourly before stories expire, a Monday report of the last 7 days of posts and reels (views, likes, comments, saves, shares, best item), and a half-hourly watch for new media. The spec also describes follower tracking, 1/3/7-day post measurements and a learning loop; those are not implemented.

## Architecture

```
                 ┌─────────────────────────── weekly ───────────────────────────┐
                 │ trend_scan (Apify) -> score -> Claude analysis -> /trends HTML│
                 └───────────────────────────────┬───────────────────────────────┘
                                                 │ ideas picked by the owner
                                                 v
 07:00 TR   PLAN            GENERATE             CHECK            COMPOSE
 produce -> planner.py  ->  render.py        ->  qa.py        ->  compose.py
            (Claude:        (fal.ai Flux LoRA    (Claude vision:   (1080x1920 story
             week arc +      + reference image)   face, text,       with overlay /
             day plan)       up to 3 attempts)    hands, jewelry)   feed JPEG)
                                                                       │
                                                                       v
 10:00 TR   QUEUE + APPROVAL                                     data/days/<date>/
 morning -> approval.py -> WhatsApp (Cloud API)  <-- buttons: approve all / review / reject / regenerate + note
 16:00 TR   reminder if still undecided
                                   │ approved (a ready story also goes out unless it was rejected)
                                   v
 every min  PUBLISH
 publish -> publisher.py -> instagram.py (Graph API) <- Instagram fetches media from /media/<token>
                                   │
                                   v
 hourly / Mon / 30 min   ANALYTICS
 story_insights, weekly_report, media_watch -> WhatsApp report
                                                                                  
 Throughout: budget.py (BudgetGuard) records every paid call in data/ledger.jsonl and refuses calls over the limits.
```

### Pipeline end to end

1. **Plan** (`planner.py`, Claude). A weekly arc (a title plus one beat per weekday) is planned once per week from the character bible and a rolling life log. A day plan then turns that day's beat into items: 3 standalone stories, optional feed photos, captions, overlay text, per-scene prompt fields (setting, outfit, lighting, framing, expression) and manual tasks. The Los Angeles weather forecast (Open-Meteo) is fed in so outfits match the weather. Plans are validated (`content.py`) and saved as JSON.
2. **Generate** (`render.py`, `fal_gateway.py`). Each scene becomes a prompt built from the character file plus the scene fields, rendered on fal.ai with the trained LoRA (and the reference image where the scene needs it).
3. **Check** (`qa.py`, Claude vision). Every image is compared against the reference photo for face, hands and fingers, jewelry mismatches and garbled text. A failing image is re-rendered, up to 3 attempts; an item that never passes is dropped and mentioned in the morning message.
4. **Compose** (`compose.py`, Pillow). Stories get a short overlay (at most 32 characters, Poppins font) and an optional deliberately rough "phone capture" look; feed images are saved as JPEG.
5. **Queue and approval** (`approval.py`, `whatsapp.py`, `notify.py`). At 10:00 Istanbul time the owner receives a WhatsApp summary with buttons. They can approve everything, review items one by one, reject, or request a regeneration with a free-text note (which is appended to the plan item and re-run). A 16:00 reminder goes out if nothing was decided. Incoming webhooks are verified with the Meta app secret's HMAC signature. User-facing WhatsApp text is in Turkish, because the operator is Turkish; content for the audience is English.
6. **Publish** (`publisher.py`, `instagram.py`). A job runs every minute and publishes due items by Los Angeles time: stories when they are due (a QA-passed story goes out unless the owner rejected it, so a missing answer does not stop the day), photo posts as carousels only when approved and `PUBLISH_POSTS=true`. Container creation and status polling are retried, publishing itself never is; failures alert on WhatsApp, and the job stops at 90% of the account's publishing quota. Instagram downloads media from the service's own public `/media/<token>` URLs, each guarded by a random per-item token.
7. **Analytics** (`jobs.py`). Story insights are pulled before the 24-hour expiry; a Monday report summarizes the previous 7 days; the Instagram long-lived token is refreshed weekly.

Scheduled jobs (APScheduler, Europe/Istanbul wall-clock):

| Job | When | What |
|---|---|---|
| `produce` | daily 07:00 | plan, render, QA and compose the next Los Angeles day |
| `morning` | daily 10:00 | WhatsApp summary and approval buttons |
| `reminder` | daily 16:00 | nudge if still undecided |
| `publish` | every minute | publish due items |
| `refresh_ig_token` | Monday 03:00 | refresh the Instagram long-lived token |
| `story_insights` | hourly at :30 | capture story metrics |
| `trend_scan` | Sunday 04:00 (retry 07:00) | weekly trend scan (only when `APIFY_TOKEN` is set) |
| `weekly_report` | Monday 10:00 | last-7-days report |
| `media_watch` | every 30 minutes | notice new media |

Times are held as Los Angeles time inside the system and converted, so daylight-saving changes are handled by the timezone database (`tzdata`).

### Reels line

Reels are separate from the daily pipeline and are started on request (`POST /admin/reels/produce`), one at a time:

- **Trend research** (`trends/`): collects TikTok and Instagram signals through Apify actors for a fixed set of countries and hashtags, merges them into ideas, scores them deterministically (0-100, free), then runs a Claude analysis (with Whisper transcription via fal.ai) on the top ideas. The result is an HTML report at `/trends`. Nothing is filtered out automatically; the owner picks ideas. A weekly budget limit applies.
- **Production** (`reels/`): Claude writes a free-form plan made of steps that call tools from a catalog (`reels/catalog.py`): Flux LoRA keyframes, Kling image-to-video, Kling motion transfer, fal lip-sync, ElevenLabs voice. `produce.py` runs the steps, persists each one in `state.json` (so a restart never pays twice for a finished step, and unfinished reels resume on boot), runs a vision quality check per scene (`quality.py`), and assembles the final 1080x1920 MP4 with ffmpeg (`montage.py`). A per-reel spend cap applies. Reels are not published automatically; they are downloaded and shared by hand.

## How the consistent face works

Face consistency is a one-time dataset and training step, then a strict rendering recipe.

1. **Reference.** `references/keira-reference.webp` is the canonical face. `character/keira.yaml` is the character bible: fixed traits (face, skin, hair), a LoRA trigger word, a style suffix and a safety suffix appended to every prompt, plus persona, content pillars, friends and boundaries. The code loads it through `keira/character.py`.
2. **Candidates.** `keira dataset generate` produces numbered candidate images from the reference with a reference-preserving edit model (`fal-ai/flux-pro/kontext`) across many angles, lights, outfits, expressions and poses (`keira/dataset/*scenes.py`). `--v3` generates the v3 set (expressions, poses, bolder outfits). `keira dataset check` runs the same Claude QA over the v3 candidates, and a contact sheet makes manual picking easy.
3. **Selection.** `keira dataset select "1,4,7-9"` copies the chosen candidates to `data/training/` with generated captions that contain the trigger word.
4. **Training.** `keira lora train` trains a Flux LoRA on fal.ai (`fal-ai/flux-lora-fast-training`). Metadata (trigger word, image count, weights URL) is stored in `models/keira_lora.json`; earlier versions are kept as `models/keira_lora_v1.json` to `v3.json`.
5. **Rendering.** Every later image is rendered with `fal-ai/flux-lora` using that LoRA and the trigger word. Prompts are assembled from the fixed traits plus the scene's variable fields (setting, outfit, lighting, framing, expression, earrings), so the face and build never drift while clothes and places change.
6. **Verification.** `qa.py` asks Claude to compare each render against the reference. Failures are re-rendered (3 attempts), and a failing item is dropped rather than published.

## Repository map

| Path | Job |
|---|---|
| `src/keira/` | The application package (see below) |
| `tests/` | Offline pytest suite: fakes, fixtures, one file per module or behavior |
| `character/` | `keira.yaml`, the character bible |
| `references/` | Canonical reference photo and a friends reference image |
| `models/` | LoRA metadata JSON per version (`keira_lora.json` is the active one) |
| `assets/fonts/` | Poppins SemiBold (OFL) for overlays |
| `content/launch/` | The launch photos used for the first posts |
| `docs/` | Specs, plans, `deploy.md` (see [Documentation](#documentation)) |
| `data/` | Runtime state and generated media (git-ignored) |
| `output/` | Ad-hoc outputs (git-ignored) |
| `Dockerfile`, `railway.json` | Container image and Railway deploy settings |
| `pyproject.toml`, `uv.lock` | Dependencies and the `keira` console script |

Modules in `src/keira/`:

| Module | Job |
|---|---|
| `cli.py` | `keira` command: dataset, LoRA, render, week, day, budget |
| `config.py` | `Settings` (env-driven), model endpoints, price estimates, limits, timezone job times |
| `character.py` | Loads the character bible; `Scene` model and prompt assembly |
| `planner.py` | Claude prompts for the weekly arc and the daily plan |
| `content.py` | Pydantic models for arcs, plans, items, QA results, and plan validation |
| `daily.py` | `run_day`: the orchestration of plan, render, QA, compose and the Turkish day summary |
| `render.py` | Builds the prompt and renders an image through the LoRA |
| `qa.py` | Claude vision QA of a render against the reference |
| `compose.py` | Story and feed composition, overlay text, capture-style roughening, JPEG conversion |
| `store.py` | File-backed memory: arcs, plans, item status, life log, pinned posts (atomic writes) |
| `budget.py` | `BudgetGuard`: JSONL spend ledger, daily cap, monthly limit, warnings |
| `approval.py` | Approval state machine, summaries, pending regeneration notes |
| `whatsapp.py` | WhatsApp Cloud API gateway, webhook parsing, signature verification |
| `notify.py` | Messages that must reach the owner outside the 24-hour window (template first, text fallback) |
| `publisher.py` | Due-item publishing, retries, quota guard, media tokens |
| `instagram.py` | Instagram Graph API gateway (stories, carousels, insights, token refresh) |
| `jobs.py` | Job implementations, locks, APScheduler wiring, weekly report, media watch |
| `app.py` | FastAPI app: webhook, media, trend pages, admin routes, startup checks |
| `schedule.py` | Los Angeles and Istanbul time helpers, story slots, week start |
| `weather.py` | Open-Meteo forecast for Los Angeles |
| `fal_gateway.py` | The only place that calls fal.ai (uploads, subscriptions, spend logging) |
| `claude_gateway.py` | The only place that calls Anthropic (structured output, images, spend logging) |
| `lora.py` | LoRA training call and metadata file |
| `dataset/` | Candidate scenes, generation, QA check, contact sheet, selection |
| `trends/` | Weekly trend research: Apify client, models, scoring, analysis, media, HTML report |
| `reels/` | Reel production: models, tool catalog, planner, runner, voice, quality, montage, montage check |

## Tech stack and external services

Runtime requirement: Python `>=3.11` (the Docker image uses 3.11; the lockfile resolves for the same range). Locked versions from `uv.lock`:

| Library | Locked version | Used for |
|---|---|---|
| `fal-client` | 1.0.3 | fal.ai calls |
| `anthropic` | 2.1.0 | Claude calls |
| `httpx` | 0.28.1 | Instagram, WhatsApp, Apify, ElevenLabs, Open-Meteo |
| `pydantic` / `pydantic-settings` | 2.14.1 / 2.16.1 | Models and env-based settings |
| `PyYAML` | 6.0.3 | Character bible |
| `pillow` | 13.0.0 | Image composition |
| `fastapi` / `uvicorn[standard]` | 0.162.0 / 0.54.0 | HTTP service |
| `apscheduler` | 3.11.3 | In-process job scheduling |
| `tzdata` | 2026.5 | Timezone data (needed on slim images and Windows) |
| `pytest` (dev) | 9.1.1 | Tests |

System dependency: `ffmpeg` and `ffprobe` for reel montage (installed in the Docker image).

External services, exactly as the code uses them:

| Service | Used for | Credentials |
|---|---|---|
| fal.ai | Flux Kontext (dataset), Flux LoRA training and rendering, Whisper transcription, Kling video, motion transfer, lip-sync | `FAL_KEY` |
| Anthropic | Planning, image QA, trend analysis, reel planning and QA. Model id is `claude-opus-5-5` (`config.CLAUDE_MODEL`) | `ANTHROPIC_API_KEY` |
| ElevenLabs | Reel voice lines (`eleven_multilingual_v2`) | `ELEVENLABS_API_KEY`, `KEI_VOICE_ID` |
| Instagram Graph API (v24.0) | Publishing, insights, token refresh | `IG_ACCESS_TOKEN`, `IG_USER_ID` |
| WhatsApp Cloud API (v24.0) | Approval and alerts | `WA_TOKEN`, `WA_PHONE_NUMBER_ID`, `WA_TO`, `WA_VERIFY_TOKEN`, `META_APP_SECRET` |
| Apify | Weekly trend scraping (TikTok trends and videos, Instagram hashtags) | `APIFY_TOKEN` |
| Open-Meteo | Free LA weather forecast, no key | none |

## Setup

Prerequisites:

- [`uv`](https://docs.astral.sh/uv/) (it will provision a suitable Python)
- `ffmpeg` on `PATH` if you want to run the reel montage locally
- Accounts and keys for the services you intend to use (none are needed to run the tests)

```bash
git clone https://github.com/mesatg/keira.git
cd keira
uv sync                  # installs runtime + dev dependencies into .venv
cp .env.example .env     # then fill in the values you need
uv run keira --help
```

## Configuration

Settings are loaded by `keira.config.Settings` (pydantic-settings). Real environment variables take precedence over the `.env` file at the repository root. `.env` is git-ignored; only `.env.example` is committed. Names and purposes:

| Variable | Purpose |
|---|---|
| `FAL_KEY` | fal.ai API key (image, video, transcription) |
| `ANTHROPIC_API_KEY` | Anthropic API key |
| `ELEVENLABS_API_KEY` | ElevenLabs key for reel voice |
| `KEI_VOICE_ID` | ElevenLabs voice id used for the character |
| `IG_ACCESS_TOKEN` | Instagram long-lived token (a refreshed copy stored under `DATA_DIR/secrets/` takes over once refreshed) |
| `IG_USER_ID` | Instagram professional account id |
| `WA_TOKEN` | WhatsApp Cloud API token |
| `WA_PHONE_NUMBER_ID` | WhatsApp sender phone-number id |
| `WA_TO` | Recipient number for approval messages and alerts |
| `WA_VERIFY_TOKEN` | Shared string for Meta's webhook verification handshake |
| `META_APP_SECRET` | Meta app secret, used to verify webhook signatures |
| `PUBLIC_BASE_URL` | Public URL of the service (no trailing slash); Instagram pulls media from it |
| `ADMIN_TOKEN` | Bearer token for `/admin/*`; if empty, all admin routes answer 403 |
| `PUBLISH_POSTS` | `true` to publish feed posts; `false` (default) keeps posts unpublished |
| `DATA_DIR` | Where runtime data lives (default: `data/` in the repo; `/data` in Docker) |
| `APIFY_TOKEN` | Enables the weekly trend scan and analysis (read by the settings loader; not in `.env.example`) |
| `STORIES_PAUSED_UNTIL` | `YYYY-MM-DD`; no story planning, messages or insights before this date, pinned posts still publish (settings loader only) |

Two process-level switches are read straight from the environment: `KEIRA_DISABLE_SCHEDULER=1` starts the server without the scheduler, and `KEIRA_DISABLE_REEL_RESUME=1` stops unfinished reels from resuming on boot. Limits that are code constants rather than settings (reel cap, trend weekly limit, price estimates, Apify actors and limits) live in `src/keira/config.py`.

Never commit a filled `.env`.

## Usage

Everything runs through `uv run keira ...`. Commands marked **paid** call external APIs and cost real money; the CLI prints `spent so far: $X.XX` for the fal.ai calls of that run. Errors from gateways, validation or the filesystem print `error: ...` and exit with code 2.

### Dataset and LoRA

| Command | Options | What it does |
|---|---|---|
| `keira dataset generate` (paid) | `--count N` (1-36 for the first batch, up to 48 adds the text-free extra batch; default 36), `--v3` (v3 set into `data/candidates_v3`) | Generates candidate images from the reference, writes `manifest.json` and a contact sheet |
| `keira dataset check` (paid, Claude) | none | QA of the v3 candidates; marks failures on the contact sheet |
| `keira dataset select SELECTION` | `--v3` | Copies chosen candidates (e.g. `"1,4,7-9"`) to `data/training/` with captions |
| `keira lora train` (paid) | `--force` | Trains the LoRA and writes `models/keira_lora.json` |

### Rendering

```bash
uv run keira render \
  --setting "a vintage shop in Silver Lake" \
  --outfit "oversized denim jacket and white tee" \
  --lighting "golden hour" --framing "waist-up" --expression "soft smile"
```

Required: `--setting`, `--outfit`. Optional: `--lighting` (default `golden hour`), `--framing` (default `waist-up`), `--expression` (default `soft smile`), `--earrings`. The image lands in `data/renders/<timestamp>.png`. Paid.

### Weekly and daily production

| Command | Options | What it does |
|---|---|---|
| `keira week plan` (paid, Claude) | `--date YYYY-MM-DD` (any day in the week; default tomorrow in LA), `--note TEXT` | Plans and stores the weekly arc, prints it; reuses an existing arc |
| `keira day run` (paid) | `--date YYYY-MM-DD` (default tomorrow in LA), `--note TEXT` | Plans the day if needed, renders, QA-checks and composes every item, then prints a Turkish summary |
| `keira budget` | none | Shows today's and this month's spend and any warning |

```bash
uv run keira week plan --note "lean into a cozy week, lots of coffee shops"
uv run keira day run --date 2026-12-10
uv run keira budget
```

`keira day run` is resumable: items already marked `ready` or `failed` are not redone, and finished work is not paid for twice. Outputs go to `data/days/<date>/` (see below); the summary is `summary_tr.md` there.

In production none of these are run by hand: the scheduler runs the same code (`produce`, `morning`, ...). The CLI is for the one-time face setup, dry runs and debugging.

## HTTP service and admin routes

Start locally (this builds the production app, so it needs the required environment variables and will start the scheduler unless you disable it):

```bash
KEIRA_DISABLE_SCHEDULER=1 uv run uvicorn keira.app:app --port 8000
```

Public routes: `GET /health`, `GET /privacy`, `GET|POST /webhook` (Meta verification and incoming WhatsApp messages, signature-checked), `GET /media/{token}` (JPEG for Instagram), `GET /trends` and `GET /trends/{week}` (HTML trend report, token-protected).

Admin routes need `Authorization: Bearer $ADMIN_TOKEN`:

| Route | Purpose |
|---|---|
| `POST /admin/run/{job}` | Trigger a scheduled job now: `produce`, `morning`, `reminder`, `publish`, `refresh_ig_token`, `story_insights`, `trend_scan`, `weekly_report`, `media_watch` (409 if already running) |
| `GET /admin/status/{day}` | Read-only view of one day's plan, item statuses and scheduler next runs |
| `GET /admin/spend/{month}` | Spend of a month (`YYYY-MM`) grouped by kind |
| `POST /admin/import` | One-time import of `arcs/`, `days/`, `ledger.jsonl`, `life_log.jsonl` from a tar.gz body |
| `GET /admin/trends`, `POST /admin/trends/scan`, `POST /admin/trends/{week}/analyze/{idea_id}` | List, scan, re-analyze trends |
| `POST /admin/reels/produce`, `GET /admin/reels/{id}`, `GET /admin/reels/{id}/video`, `POST /admin/reels/{id}/resume`, `POST /admin/reels/{id}/redo`, `POST /admin/reels/montage-check` | Reel lifecycle |

`/docs`, `/redoc` and the OpenAPI schema are disabled.

## Data layout

Everything mutable lives under `DATA_DIR` (git-ignored; a volume in production). Main pieces:

- `arcs/`: weekly arcs
- `days/<date>/`: day plan, per-item status, raw/final/JPEG images, `summary_tr.md`
- `ledger.jsonl`: one line per paid call, the budget guard's source of truth
- `life_log.jsonl`: the rolling life log fed back to the planner
- `candidates/`, `candidates_v3/`, `training/`: dataset work
- `renders/`: ad-hoc renders from `keira render`
- `secrets/`: refreshed Instagram token (production)
- `trends/<week>/`, `reels/<id>/`: trend reports and reel state, plans and outputs

Writes to plan and status files are atomic (temp file then rename).

## Tests

```bash
uv run python -m pytest
```

The suite currently runs about 1,200 tests (1,206 passed, 2 skipped) in around two minutes. They cover time-zone and daylight-saving math, the budget guard and its limits, plan parsing and validation, approval states and the "no answer" rules, publisher retry and quota logic, WhatsApp parsing and signature checks, Instagram and fal gateways, composition, the CLI, the FastAPI routes (including admin auth and archive import hardening), trend scan/score/report, and reel planning, catalog validation, resume, spend and montage.

**Rule: tests never call paid or external APIs.** They use fakes (`tests/fakes.py`, `tests/daydata.py`), injected HTTP clients and fixtures. Keep it that way: a new feature's tests must pass with no keys and no network.

Note: use `uv run python -m pytest` rather than bare `uv run pytest`. One test module imports `tests.fakes`, which needs the repository root on `sys.path`, and bare `pytest` collection currently fails on it.

## Deployment

The service ships as one container:

- **`Dockerfile`**: `python:3.11-slim`, installs `uv` and `ffmpeg`, syncs locked dependencies with `uv sync --frozen --no-dev`, copies `character/`, `references/`, `models/` and `assets/`, sets `DATA_DIR=/data`, and starts `uvicorn keira.app:app` on `$PORT` (default 8000). Secrets, `data/`, `output/`, `docs/` and `tests/` are excluded through `.dockerignore`.
- **`railway.json`**: builds with the Dockerfile, healthcheck on `/health` (60 s timeout), restart on failure up to 10 times.

On Railway, mount a volume at `/data` (otherwise data is lost on every deploy), set the environment variables above, point Meta's webhook at `{PUBLIC_BASE_URL}/webhook`, and optionally import existing plans with `POST /admin/import`. The step-by-step guide is `docs/deploy.md` (in Turkish). Startup logs an error naming any missing required variable (`WA_TOKEN`, `WA_PHONE_NUMBER_ID`, `WA_TO`, `IG_USER_ID`, and `IG_ACCESS_TOKEN` unless a refreshed token file exists).

Reels start only when both `FAL_KEY` and `ANTHROPIC_API_KEY` are set; the trend scan only when `APIFY_TOKEN` is set.

## Costs and safety

- **Everything generative is paid.** fal.ai, Anthropic, ElevenLabs and Apify are metered. Estimated per-call prices are constants in `config.py`; the spec's target is roughly 100 USD per month all-in.
- **Budget guard.** Every paid call is logged to `ledger.jsonl`. By default there is a 5 USD daily cap on production spend, a warning at 80 USD per month and a hard stop at 100 USD per month for video, voice, trend and reel spend (story images continue). Trend scans have their own weekly limit (20 USD) and each reel has a per-video cap (5 USD, 3.5 USD for planning). Calls are refused before they are made.
- **AI labeling.** Stories and carousels are created with `is_ai_generated`, and the profile states the creator is virtual. The character file forbids product-result claims, politics and sensitive topics, imitating real people, and tagging a real business as visited without a collaboration. Image prompts always include a "tasteful, non-explicit, no brand names, no logos" suffix.
- **Human in the loop.** Feed posts stay unpublished until `PUBLISH_POSTS=true` and approval. Reels are never auto-published.
- **Platform limits.** The publisher stops at 90% of Instagram's publishing quota and alerts the owner. Meta access tokens expire, so the weekly refresh job and its alerts matter.
- **Secrets.** Keys live only in `.env` or the host's environment. Admin routes are closed unless `ADMIN_TOKEN` is set; the webhook verifies Meta's signature; media URLs are unguessable tokens.
- **Scraped data.** Trend research collects public social-media data through Apify; check each platform's terms before relying on it.

## Documentation

All in `docs/` (the design documents are written in Turkish):

- Specs, in `docs/superpowers/specs/`:
  - [`2026-10-22-keira-ai-influencer-design.md`](docs/superpowers/specs/2026-10-22-keira-ai-influencer-design.md): overall design, persona, content flow, architecture, face consistency, costs, phases
  - [`2026-11-06-reels-trend-research-design.md`](docs/superpowers/specs/2026-11-06-reels-trend-research-design.md): weekly trend research
  - [`2026-11-08-reels-production-design.md`](docs/superpowers/specs/2026-11-08-reels-production-design.md): reels production
- Plans, in `docs/superpowers/plans/`:
  - [`2026-10-22-phase1-foundation-and-face.md`](docs/superpowers/plans/2026-10-22-phase1-foundation-and-face.md)
  - [`2026-10-22-phase2-production-pipeline.md`](docs/superpowers/plans/2026-10-22-phase2-production-pipeline.md)
  - [`2026-10-25-phase3-approval-and-publishing.md`](docs/superpowers/plans/2026-10-25-phase3-approval-and-publishing.md)
  - [`2026-11-06-reels-trend-research.md`](docs/superpowers/plans/2026-11-06-reels-trend-research.md)
  - [`2026-11-08-reels-production.md`](docs/superpowers/plans/2026-11-08-reels-production.md)
- Deployment: [`docs/deploy.md`](docs/deploy.md)

## License

No license yet (all rights reserved).
