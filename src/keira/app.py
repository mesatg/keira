import io
import json
import logging
import os
import secrets
import shutil
import tarfile
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Callable
from urllib.parse import urlsplit

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from keira import approval, jobs, store
from keira.budget import BudgetGuard, spent_for
from keira.config import REEL_CAP_USD, Settings
from keira.publisher import media_path
from keira.reels.models import ReelRequest
from keira.reels.montage_check import montage_check
from keira.reels.produce import ReelRunner, RefusedByBudget, load_state
from keira.trends.models import TrendIdea, TrendReport
from keira.trends.report import frame_path, list_weeks, load_report, render_html, render_index, save_report
from keira.whatsapp import parse_webhook, verify_signature

log = logging.getLogger(__name__)

IMPORT_DIRS = {"arcs", "days", "pinned"}
IMPORT_FILES = {"ledger.jsonl", "life_log.jsonl"}
MAX_BODY = 300 * 1024 * 1024
MAX_MEMBER = 50 * 1024 * 1024
MAX_TOTAL = 500 * 1024 * 1024
CHUNK = 1024 * 1024

# Meta requires a privacy policy URL before the app can be published (Live mode).
PRIVACY_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Keira - Privacy Policy</title></head>
<body style="font-family: sans-serif; max-width: 680px; margin: 40px auto; padding: 0 16px; line-height: 1.5">
<h1>Privacy Policy</h1>
<p>Keira (@kei.inla) is an AI-generated virtual creator. This service publishes her content to Instagram and
sends approval messages to a single operator over WhatsApp.</p>
<p>We do not collect, sell or share personal data of the public. The only messages processed are those sent by
the operator to approve or reject content; they are used solely for that purpose and are not shared with third
parties.</p>
<p>To request deletion of any data, email kei.inla.official@gmail.com.</p>
</body></html>
"""


class _ProduceBody(ReelRequest):
    cap_usd: float = Field(default=REEL_CAP_USD, gt=0, allow_inf_nan=False)


class _ResumeBody(BaseModel):
    cap_usd: float


class _RedoBody(BaseModel):
    scenes: list[str]
    note: str | None = None
    rekey: bool = False


def _source_allowed(data_dir: Path, value: str) -> bool:
    """A reference or sound guide is an https URL or the plain name of a file in reels/references."""
    try:
        if value.startswith("https://"):
            return bool(urlsplit(value).hostname)
        if not value or ".." in value or any(c in value for c in "/\\:\0"):
            return False
        return (Path(data_dir) / "reels" / "references" / value).is_file()
    except (ValueError, OSError):  # a malformed URL, or a name too long for the file system
        return False


def _without_query(source: str | None) -> str | None:
    """A signed URL's query is a credential, so it does not leave through a status response."""
    return source.split("?", 1)[0] if source and source.startswith("https://") else source


def _checked(action: Callable[[], object]) -> None:
    """Runs a check of the reel runner and turns its refusals into HTTP errors."""
    try:
        action()
    except KeyError:
        raise HTTPException(status_code=404) from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


def _import_name(member: tarfile.TarInfo) -> PurePosixPath:
    """Safe relative path of a tar member, or ValueError. Only arcs/, days/, pinned/ and two ledgers pass."""
    raw = member.name
    if not (member.isfile() or member.isdir()):
        raise ValueError(f"unsupported member type: {raw}")
    if raw.startswith(("/", "\\")) or "\\" in raw or ":" in raw:
        raise ValueError(f"unsafe path: {raw}")
    parts = [p for p in PurePosixPath(raw).parts if p != "."]
    if not parts or ".." in parts:
        raise ValueError(f"unsafe path: {raw}")
    top = parts[0]
    if top in IMPORT_FILES and len(parts) == 1 and member.isfile():
        return PurePosixPath(*parts)
    if top in IMPORT_DIRS and (len(parts) > 1 or member.isdir()):
        return PurePosixPath(*parts)
    raise ValueError(f"path not allowed: {raw}")


def import_archive(data_dir, payload: bytes) -> int:
    """Validate every member first, then extract; nothing is written if any member is rejected."""
    try:
        tar = tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError) as e:
        raise ValueError("not a .tar.gz archive") from e
    with tar:
        members = [(_import_name(m), m) for m in tar.getmembers()]
        total = 0
        for rel, member in members:
            if member.isfile():
                if member.size > MAX_MEMBER:
                    raise ValueError(f"member too large: {member.name}")
                total += member.size
        if total > MAX_TOTAL:
            raise ValueError("archive too large when extracted")
        root = os.path.realpath(data_dir)
        count = 0
        for rel, member in members:
            dest = os.path.realpath(os.path.join(root, *rel.parts))
            if os.path.commonpath([root, dest]) != root:
                raise ValueError(f"unsafe path: {member.name}")
            if member.isdir():
                os.makedirs(dest, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            src = tar.extractfile(member)
            tmp = dest + ".tmp"
            try:
                with open(tmp, "wb") as out:
                    if src:
                        shutil.copyfileobj(src, out, CHUNK)
                os.replace(tmp, dest)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
            count += 1
    return count


def create_app(
    settings: Settings,
    *,
    wa,
    run_regen: Callable[[date], None],
    ig=None,
    run_day: Callable[[date], object] | None = None,
    scheduler=None,
    scan: Callable[[str, datetime, bool], TrendReport] | None = None,
    analyze: Callable[[TrendReport, TrendIdea], bool] | None = None,
    reels: ReelRunner | None = None,
) -> FastAPI:
    """scheduler (a started-in-lifespan APScheduler) is optional; tests leave it out.

    scan and analyze are the weekly trend scan and the one-idea re-analysis (False: refused by the budget,
    nothing to save); None when Apify is not set up. reels is the reel runner; None when fal or Anthropic is not set up.
    """

    def resume_reels() -> None:
        try:
            jobs.with_lock("reels", reels.resume_unfinished)
        except Exception:  # noqa: BLE001 - a reel that cannot resume must never take the app down
            log.exception("resume of unfinished reels failed")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if scheduler is not None:
            scheduler.start()
        if reels is not None:
            threading.Thread(target=resume_reels, name="reels-resume", daemon=True).start()
        try:
            yield
        finally:
            if scheduler is not None:
                scheduler.shutdown(wait=False)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.scheduler = scheduler
    deps = jobs.Deps(wa=wa, ig=ig, run_day=run_day, run_regen=run_regen, scan=scan)

    def require_admin(authorization: str | None = Header(None)) -> None:
        expected = settings.admin_token
        scheme, _, given = (authorization or "").partition(" ")
        if (
            not expected
            or scheme.lower() != "bearer"
            or not secrets.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))
        ):
            raise HTTPException(status_code=403)

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/privacy", response_class=HTMLResponse)
    def privacy() -> str:
        return PRIVACY_HTML

    @app.get("/webhook")
    def verify(
        mode: str = Query("", alias="hub.mode"),
        token: str = Query("", alias="hub.verify_token"),
        challenge: str = Query("", alias="hub.challenge"),
    ) -> Response:
        if mode == "subscribe" and settings.wa_verify_token and secrets.compare_digest(token.encode("utf-8"), settings.wa_verify_token.encode("utf-8")):
            return PlainTextResponse(challenge)
        raise HTTPException(status_code=403)

    async def raw_body(request: Request) -> bytes:
        return await request.body()

    @app.post("/webhook")
    def webhook(
        background: BackgroundTasks,
        raw: bytes = Depends(raw_body),
        signature: str | None = Header(None, alias="X-Hub-Signature-256"),
    ) -> dict:
        if not verify_signature(settings.meta_app_secret, raw, signature):
            raise HTTPException(status_code=403)
        try:
            for regen_day in approval.flush_expired(settings.data_dir):
                background.add_task(run_regen, regen_day)
        except Exception:
            log.exception("expired regeneration flush failed")
        try:
            messages = parse_webhook(json.loads(raw))
        except Exception:
            log.exception("webhook parsing failed")
            return {"ok": True}
        for msg in messages:
            if not settings.wa_to or msg.from_number != settings.wa_to:
                continue
            try:
                regen_day = approval.handle_incoming(
                    settings.data_dir, wa, msg.kind, msg.value, base_url=settings.public_base_url
                )
            except Exception:
                log.exception("webhook message handling failed")
                continue
            if regen_day is not None:
                background.add_task(run_regen, regen_day)
        return {"ok": True}

    @app.get("/media/{token}")
    def media(token: str) -> FileResponse:
        path = media_path(settings.data_dir, token)
        if path is None:
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type="image/jpeg")

    def _token_ok(report: TrendReport | None, t: str) -> bool:
        return report is not None and secrets.compare_digest(t.encode("utf-8"), report.token.encode("utf-8"))

    def _report_for(week: str, t: str) -> TrendReport:
        report = load_report(settings.data_dir, week)
        if not _token_ok(report, t):
            raise HTTPException(status_code=404)
        return report

    @app.get("/trends", response_class=HTMLResponse)
    def trends_index(t: str = "") -> str:
        loaded = [load_report(settings.data_dir, w) for w in list_weeks(settings.data_dir)]
        reports = [r for r in loaded if r is not None]
        # Any valid week token opens the archive of every week, each with its own link (R23).
        if not any(_token_ok(r, t) for r in reports):
            raise HTTPException(status_code=404)
        return render_index(reports)

    @app.get("/trends/{week}", response_class=HTMLResponse)
    def trends_report(week: str, t: str = "") -> str:
        return render_html(_report_for(week, t))

    @app.get("/trends/{week}/frames/{idea_id}/{name}")
    def trends_frame(week: str, idea_id: str, name: str, t: str = "") -> FileResponse:
        _report_for(week, t)
        path = frame_path(settings.data_dir, week, idea_id, name)
        if path is None:
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/admin/trends", dependencies=[Depends(require_admin)])
    def admin_trends() -> dict:
        """Every saved week with its state and private report link, so Claude can read it in chat."""
        weeks = []
        for w in list_weeks(settings.data_dir):
            r = load_report(settings.data_dir, w)
            if r is None:
                continue
            weeks.append({
                "week": r.week,
                "status": r.status,
                "attempts": r.attempts,
                "started_at": r.started_at.isoformat(),
                "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                "ideas": len(r.ideas),
                "analysed": sum(1 for i in r.ideas if i.analysis is not None),
                "spent_usd": round(r.spent_usd, 2),
                "notes": r.notes,
                "failure": r.failure,
                "url": f"{settings.public_base_url.rstrip('/')}/trends/{r.week}?t={r.token}",
            })
        return {"weeks": weeks}

    @app.post("/admin/trends/scan", dependencies=[Depends(require_admin)])
    def admin_trends_scan(background: BackgroundTasks, force: bool = False) -> dict:
        if scan is None:
            raise HTTPException(status_code=503, detail="trend scan not configured")
        if jobs.is_running("trend_scan"):
            raise HTTPException(status_code=409, detail="job already running")
        now = datetime.now(timezone.utc)
        background.add_task(
            jobs.with_lock, "trend_scan", lambda: jobs.trend_scan(scan, now, force=force)
        )
        return {"ok": True, "job": "trend_scan", "force": force}

    @app.post("/admin/trends/{week}/analyze/{idea_id}", dependencies=[Depends(require_admin)])
    def admin_trends_analyze(week: str, idea_id: str, background: BackgroundTasks) -> dict:
        report = load_report(settings.data_dir, week)
        idea = next((i for i in report.ideas if i.id == idea_id), None) if report is not None else None
        if idea is None:
            raise HTTPException(status_code=404)
        if analyze is None:
            raise HTTPException(status_code=503, detail="trend analysis not configured")
        if jobs.is_running("trend_scan"):
            raise HTTPException(status_code=409, detail="job already running")
        guard = BudgetGuard(Path(settings.data_dir) / "ledger.jsonl")
        if not jobs.trend_analysis_allowed(settings, report, idea, datetime.now(timezone.utc), guard):
            return {"ok": False, "reason": "budget"}  # told here, never on WhatsApp

        def work() -> None:
            fresh = load_report(settings.data_dir, week)  # reread under the lock: a scan may have saved since
            idea = next((i for i in fresh.ideas if i.id == idea_id), None) if fresh is not None else None
            if idea is None:
                log.warning("trend idea %s/%s gone before analysis", week, idea_id)
                return
            if analyze(fresh, idea):
                save_report(settings.data_dir, fresh)

        background.add_task(jobs.with_lock, "trend_scan", work)
        return {"ok": True, "week": week, "idea": idea_id}

    # Taken before a reel is touched and held until its job ends, so a second request in the gap before the
    # background job starts cannot leave a queued reel behind that a later restart would pay for.
    reel_slot = threading.Lock()

    def runner() -> ReelRunner:
        if reels is None:
            raise HTTPException(status_code=503, detail="reels not configured")
        return reels

    def launch_reel(background: BackgroundTasks, prepare: Callable[[], tuple[dict, Callable[[], object] | None]]) -> dict:
        """Runs prepare while holding the slot, then its work in the background; no work means nothing to run."""
        if jobs.is_running("reels") or not reel_slot.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="a reel is already running")
        try:
            body, work = prepare()
        except Exception:
            reel_slot.release()
            raise
        if work is None:
            reel_slot.release()
            return body

        def job() -> None:
            try:
                jobs.with_lock("reels", work)
            except Exception:  # noqa: BLE001 - run() saves its own failures, this is whatever escapes it
                log.exception("reel job failed")
            finally:
                reel_slot.release()

        background.add_task(job)
        return body

    @app.post("/admin/reels/montage-check", dependencies=[Depends(require_admin)])
    def admin_reels_montage_check() -> dict:
        return montage_check()

    @app.post("/admin/reels/produce", dependencies=[Depends(require_admin)])
    def admin_reels_produce(payload: _ProduceBody, background: BackgroundTasks) -> dict:
        reel_runner = runner()
        if payload.cap_usd > REEL_CAP_USD:  # only a resume after a stop may raise a reel's cap
            raise HTTPException(status_code=400, detail=f"cap_usd cannot be above {REEL_CAP_USD:g}")
        if (payload.idea_id and not payload.week) or not (payload.idea_id or (payload.brief or "").strip()):
            raise HTTPException(status_code=400, detail="a reel needs idea_id with week, or a brief")
        for source in (payload.reference_video, payload.sound_guide):
            if source is not None and not _source_allowed(settings.data_dir, source):
                raise HTTPException(status_code=400, detail="must be an https URL or a file in reels/references")
        if payload.idea_id and reel_runner.load_idea(payload.week, payload.idea_id)[0] is None:
            raise HTTPException(status_code=404)
        request = ReelRequest(**payload.model_dump(exclude={"cap_usd"}))

        def prepare() -> tuple[dict, Callable[[], object] | None]:
            try:
                state = reel_runner.start(request, cap_usd=payload.cap_usd)
            except RefusedByBudget:
                return {"ok": False, "reason": "budget"}, None
            return {"ok": True, "reel_id": state.id}, partial(reel_runner.run, state.id)

        return launch_reel(background, prepare)

    def stored_reel(reel_id: str):
        state = load_state(settings.data_dir, reel_id)  # checks the id's format before it builds any path
        if state is None:
            raise HTTPException(status_code=404)
        return state

    @app.get("/admin/reels/{reel_id}", dependencies=[Depends(require_admin)])
    def admin_reels_status(reel_id: str) -> dict:
        state = stored_reel(reel_id)
        ledger = Path(settings.data_dir) / "ledger.jsonl"
        view = state.model_dump(exclude={"steps": {"__all__": {"request_id"}}})
        for field in ("reference_video", "sound_guide"):
            view["request"][field] = _without_query(view["request"][field])
        plan_file = Path(settings.data_dir) / "reels" / state.id / "plan.json"
        plan = json.loads(plan_file.read_text(encoding="utf-8")) if plan_file.is_file() else None
        return {**view, "plan": plan, "spent_usd": round(spent_for(ledger, state.id), 4)}

    @app.get("/admin/reels/{reel_id}/video", dependencies=[Depends(require_admin)])
    def admin_reels_video(reel_id: str) -> FileResponse:
        state = stored_reel(reel_id)
        final_check = state.steps.get("final_qa")
        failed_final_check = state.status == "failed" and final_check is not None and final_check.status == "failed"
        path = Path(settings.data_dir) / "reels" / state.id / "final.mp4"
        if not (state.status == "done" or failed_final_check) or not path.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type="video/mp4")

    @app.post("/admin/reels/{reel_id}/resume", dependencies=[Depends(require_admin)])
    def admin_reels_resume(reel_id: str, payload: _ResumeBody, background: BackgroundTasks) -> dict:
        reel_runner = runner()

        def prepare() -> tuple[dict, Callable[[], object]]:
            _checked(lambda: reel_runner.check_resume(reel_id, cap_usd=payload.cap_usd))
            return {"ok": True, "reel_id": reel_id}, partial(reel_runner.resume, reel_id, cap_usd=payload.cap_usd)

        return launch_reel(background, prepare)

    @app.post("/admin/reels/{reel_id}/redo", dependencies=[Depends(require_admin)])
    def admin_reels_redo(reel_id: str, payload: _RedoBody, background: BackgroundTasks) -> dict:
        reel_runner = runner()

        def prepare() -> tuple[dict, Callable[[], object]]:
            _checked(lambda: reel_runner.redo(reel_id, payload.scenes, payload.note, rekey=payload.rekey))
            return {"ok": True, "reel_id": reel_id}, partial(reel_runner.run, reel_id)

        return launch_reel(background, prepare)

    @app.post("/admin/run/{job}", dependencies=[Depends(require_admin)])
    def admin_run(job: str, background: BackgroundTasks) -> dict:
        if job not in (*jobs.JOB_NAMES, *jobs.SCHEDULED_EXTRA):
            raise HTTPException(status_code=404)
        needs = {"produce": deps.run_day, "publish": deps.ig, "refresh_ig_token": deps.ig, "story_insights": deps.ig,
                 "trend_scan": deps.scan, "weekly_report": deps.ig, "media_watch": deps.ig}
        if job in needs and needs[job] is None:
            raise HTTPException(status_code=503, detail="job not configured")
        if jobs.is_running(job):
            raise HTTPException(status_code=409, detail="job already running")
        background.add_task(jobs.run_job, job, settings, deps, datetime.now(timezone.utc))
        return {"ok": True, "job": job}

    @app.get("/admin/status/{day}", dependencies=[Depends(require_admin)])
    def admin_status(day: str) -> dict:
        """Read-only view of one LA day: item times, statuses (media tokens left out) and scheduler state."""
        try:
            d = date.fromisoformat(day)
        except ValueError:
            raise HTTPException(status_code=400, detail="day must be YYYY-MM-DD") from None
        plan = store.load_plan(settings.data_dir, d)
        items = {
            i.id: {"kind": i.kind, "la_time": i.la_time.strftime("%H:%M"), "visible": i.scene.keira_visible,
                   "framing": i.scene.framing, "setting": i.scene.setting, "overlay": i.overlay_text}
            for i in plan.items
        } if plan else {}
        status = {
            k: {f: v for f, v in e.items() if f != "media_token"}
            for k, e in store.item_status(settings.data_dir, d).items()
        }
        sched = app.state.scheduler
        next_runs = (
            {j.id: str(j.next_run_time) for j in sched.get_jobs()} if sched is not None and sched.running else None
        )
        return {"server_utc": datetime.now(timezone.utc).isoformat(), "plan": items, "status": status, "scheduler": next_runs}

    @app.get("/admin/spend/{month}", dependencies=[Depends(require_admin)])
    def admin_spend(month: str) -> dict:
        """Read-only live spend of one LA month (YYYY-MM) from the ledger."""
        try:
            if len(month) != 7:
                raise ValueError
            datetime.strptime(month, "%Y-%m")
        except ValueError:
            raise HTTPException(status_code=400, detail="month must be YYYY-MM") from None
        return BudgetGuard(Path(settings.data_dir) / "ledger.jsonl").month_summary(month)

    @app.post("/admin/import", dependencies=[Depends(require_admin)])
    async def admin_import(request: Request) -> dict:
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > MAX_BODY:
            raise HTTPException(status_code=413)
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_BODY:
                raise HTTPException(status_code=413)
            chunks.append(chunk)
        try:
            files = import_archive(settings.data_dir, b"".join(chunks))
        except (ValueError, OSError) as e:
            raise HTTPException(status_code=400, detail=str(e)) from None
        return {"ok": True, "files": files}

    return app


def build_default_app() -> FastAPI:
    """The production app: env settings, real gateways, scheduler unless KEIRA_DISABLE_SCHEDULER=1."""
    from apscheduler.schedulers.background import BackgroundScheduler

    from keira.instagram import InstagramGateway
    from keira.whatsapp import WhatsAppGateway

    settings = Settings()
    required = {
        "WA_TOKEN": settings.wa_token,
        "WA_PHONE_NUMBER_ID": settings.wa_phone_number_id,
        "WA_TO": settings.wa_to,
        "IG_USER_ID": settings.ig_user_id,
    }
    missing = [name for name, value in required.items() if not value]
    if not settings.ig_access_token and not (Path(settings.data_dir) / "secrets" / "ig_token.json").exists():
        missing.append("IG_ACCESS_TOKEN")
    if missing:
        log.error("missing required environment variables: %s", ", ".join(missing))
    wa = WhatsAppGateway(settings)
    ig = InstagramGateway(settings)
    run_day = jobs.serialize_days(jobs.make_run_day(settings))
    run_regen = jobs.regen_in_thread(settings, run_day, wa)
    scan = jobs.make_scan(settings) if settings.apify_token else None
    analyze = jobs.make_analyze(settings) if settings.apify_token else None
    reels = None
    if settings.fal_key and settings.anthropic_api_key:
        try:
            reels = jobs.make_reel_runner(settings)
        except Exception:  # noqa: BLE001 - stories keep running even if the reel side cannot start
            log.exception("reel runner could not be built, reels stay off")
    scheduler = None
    if os.environ.get("KEIRA_DISABLE_SCHEDULER") != "1":
        scheduler = BackgroundScheduler(timezone="UTC")
        jobs.schedule_all(
            scheduler, settings, jobs.Deps(wa=wa, ig=ig, run_day=run_day, run_regen=run_regen, scan=scan)
        )
    return create_app(
        settings, wa=wa, run_regen=run_regen, ig=ig, run_day=run_day, scheduler=scheduler, scan=scan, analyze=analyze,
        reels=reels,
    )


_default_app: FastAPI | None = None


def __getattr__(name: str) -> FastAPI:
    """Lazy `keira.app:app` so importing the module (tests) never needs production secrets."""
    global _default_app
    if name == "app":
        if _default_app is None:
            _default_app = build_default_app()
        return _default_app
    raise AttributeError(name)
