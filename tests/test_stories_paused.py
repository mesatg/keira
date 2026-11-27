"""Stories are paused until a date (2027-01-01 on the server): no story planning or messages, pinned posts still go out."""
from datetime import date, datetime, timezone

from fakes import FakeClaude, FakeGateway, FakeInstagram, FakeWhatsApp
from test_daily import MON, _pin, env  # noqa: F401  (env is a fixture)

from keira import jobs
from keira.budget import BudgetGuard
from keira.character import load_character
from keira.config import Settings
from keira.daily import run_day
from keira.store import item_status, load_plan


def paused(settings: Settings, until=date(2027, 1, 1)) -> Settings:
    return settings.model_copy(update={"stories_paused_until": until})


def run(env, tmp_path, claude, fal):  # noqa: F811
    settings, lora = env
    return run_day(MON, fal=fal, claude=claude, settings=paused(settings), character=load_character(),
                   lora=lora, guard=BudgetGuard(tmp_path / "ledger.jsonl"), today=MON)


def test_paused_day_without_a_post_plans_nothing_and_spends_nothing(tmp_path, env):  # noqa: F811
    claude, fal = FakeClaude([]), FakeGateway([])
    report = run(env, tmp_path, claude, fal)
    assert claude.calls == [] and fal.calls == []
    assert report.ready == [] and load_plan(tmp_path, MON) is None


def test_paused_day_still_publishes_the_pinned_post(tmp_path, env):  # noqa: F811
    _pin(tmp_path)
    claude, fal = FakeClaude([]), FakeGateway([])
    report = run(env, tmp_path, claude, fal)
    assert claude.calls == [] and fal.calls == []
    plan = load_plan(tmp_path, MON)
    assert [i.id for i in plan.items] == ["post_1", "post_2"]
    assert item_status(tmp_path, MON)["post_1"]["status"] == "ready" and "post_1" in report.ready


def test_story_jobs_stay_quiet_while_paused(tmp_path):
    settings = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None,
                        stories_paused_until=date(2027, 1, 1))
    wa, ig = FakeWhatsApp(), FakeInstagram()
    deps = jobs.Deps(run_day=lambda d: (_ for _ in ()).throw(AssertionError("no story run")), wa=wa, ig=ig,
                     run_regen=lambda d: None, scan=None)
    now = datetime(2026, 12, 2, 7, tzinfo=timezone.utc)
    for name in ("morning", "reminder", "story_insights"):
        jobs._run_job(name, settings, deps, now)
    assert wa.sent == []


def test_story_jobs_resume_on_the_pause_date(tmp_path):
    settings = Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None,
                        stories_paused_until=date(2027, 1, 1))
    assert jobs.stories_paused(settings, datetime(2026, 12, 31, 20, tzinfo=timezone.utc)) is True
    assert jobs.stories_paused(settings, datetime(2027, 1, 1, 9, tzinfo=timezone.utc)) is False
    assert jobs.stories_paused(settings.model_copy(update={"stories_paused_until": None}),
                               datetime(2026, 12, 2, tzinfo=timezone.utc)) is False
