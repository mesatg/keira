import json
from datetime import date, datetime, time, timezone

import pytest
from fakes import FakeClaude, FakeGateway
from PIL import Image

import keira.daily as daily
from keira.budget import BudgetGuard
from keira.character import Scene, load_character
from keira.claude_gateway import ClaudeError, ClaudeUnavailable
from keira.config import Settings
from keira.fal_gateway import GatewayError
from keira.content import DayPlan, PlannedItem, QAResult, WeeklyArc
from keira.daily import run_day
from keira.lora import LoraInfo
from keira.store import item_status, load_plan, save_arc, save_plan, update_item

MON = date(2026, 10, 26)


def scene():
    return Scene(setting="street", outfit="denim jacket", lighting="soft", framing="selfie", expression="smile")


def make_plan(d=MON, feed=True, stories=5, photos=3):
    times = [time(8), time(11, 30), time(15, 30), time(19), time(20)][:stories]
    items = [
        PlannedItem(id=f"story_{i}", kind="story", la_time=t, scene=scene(), overlay_text=f"hi {i}")
        for i, t in enumerate(times, 1)
    ]
    if len(items) > 1:
        items[1].scene = items[1].scene.model_copy(update={"keira_visible": False})
    if feed:
        for i in range(1, photos + 1):
            items.append(
                PlannedItem(
                    id=f"post_{i}", kind="feed", la_time=time(12), scene=scene(),
                    caption="hello #virtualcreator" if i == 1 else None,
                )
            )
    return DayPlan(
        date=d, arc_beat="thrift day", items=items,
        manual_tasks=["Story 3: add a poll sticker"], life_log_entry="wore denim",
    )


def arc():
    return WeeklyArc(week_start=MON, title="The Thrift Quest", beats=["b"] * 7, post_day=0, reels_days=[2, 4])


def ok():
    return QAResult(passed=True, same_person=True, beauty_mark="left_cheek", issues=[])


def render_result():
    return {"images": [{"url": "u"}], "has_nsfw_concepts": [False]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(daily, "la_forecast", lambda d: "sunny")
    settings = Settings(fal_key="x", anthropic_api_key="x", data_dir=tmp_path)

    def download(self, url, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        size = (576, 1024) if "post_" not in str(dest) else (768, 1024)
        Image.new("RGB", size, "gray").save(dest, format="PNG")
        return dest

    monkeypatch.setattr(FakeGateway, "download", download)
    lora = LoraInfo(url="https://l", trigger_word="k3ira", trained_at=datetime.now(), image_count=20)
    return settings, lora


def seed(tmp_path, plan):
    save_arc(tmp_path, WeeklyArc(week_start=MON, title="t", beats=["b"] * 7, post_day=0, reels_days=[2, 4]))
    save_plan(tmp_path, plan)


def go(env, claude, fal, tmp_path, today=MON):
    settings, lora = env
    return run_day(
        MON, fal=fal, claude=claude, settings=settings, character=load_character(),
        lora=lora, guard=BudgetGuard(tmp_path / "ledger.jsonl"), today=today,
    )


def test_run_day_happy_path(tmp_path, env):
    claude = FakeClaude([arc(), make_plan(feed=False)] + [ok()] * 5)
    fal = FakeGateway([render_result()] * 5)
    report = go(env, claude, fal, tmp_path)
    assert len(report.ready) == 5 and not report.failed
    items = tmp_path / "days" / "2026-10-26" / "items"
    assert Image.open(items / "story_1.png").size == (1080, 1920)
    assert fal.calls[0][1]["image_size"] == "portrait_16_9"
    summary = (tmp_path / "days" / "2026-10-26" / "summary_tr.md").read_text(encoding="utf-8")
    assert "18:00 TR / 08:00 LA" in summary and "26 Ekim" in summary and "The Thrift Quest" in summary
    assert "✋ Bugün elle:" in summary and "poll sticker" in summary
    assert "wore denim" in (tmp_path / "life_log.jsonl").read_text(encoding="utf-8")


def test_run_day_resumes_without_repaying(tmp_path, env):
    claude = FakeClaude([arc(), make_plan(feed=False)] + [ok()] * 5)
    fal = FakeGateway([render_result()] * 5)
    go(env, claude, fal, tmp_path)
    n_fal, n_claude = len(fal.calls), len(claude.calls)
    report = go(env, claude, fal, tmp_path)
    assert (len(fal.calls), len(claude.calls)) == (n_fal, n_claude)
    assert len(report.ready) == 5


def test_qa_mirror_fix_costs_nothing(tmp_path, env):
    flipped = QAResult(
        passed=False, same_person=True, beauty_mark="right_cheek", issues=["beauty mark on wrong cheek"]
    )
    seed(tmp_path, make_plan(feed=False, stories=1))
    claude = FakeClaude([flipped])
    fal = FakeGateway([render_result()])
    report = go(env, claude, fal, tmp_path)
    assert report.ready == ["story_1"]
    assert len(fal.calls) == 1
    assert [c["kind"] for c in claude.calls] == ["qa"]
    assert item_status(tmp_path, MON)["story_1"]["note"] == "mirrored"


def test_item_fails_after_three_attempts(tmp_path, env):
    bad = QAResult(passed=False, same_person=False, beauty_mark="left_cheek", issues=["different face"])
    seed(tmp_path, make_plan(feed=False, stories=2))
    claude = FakeClaude([bad, bad, bad, ok()])
    fal = FakeGateway([render_result()] * 4)
    report = go(env, claude, fal, tmp_path)
    assert report.failed == [("story_1", "different face; different person")]
    assert report.ready == ["story_2"]
    assert len(fal.calls) == 4
    assert item_status(tmp_path, MON)["story_1"]["status"] == "failed"


def test_run_day_stops_at_daily_cap(tmp_path, env):
    ts = datetime(2026, 10, 26, 18, 0, tzinfo=timezone.utc).isoformat()
    (tmp_path / "ledger.jsonl").write_text(json.dumps({"ts": ts, "usd": 4.99}) + "\n", encoding="utf-8")
    plan = make_plan()
    seed(tmp_path, plan)
    claude = FakeClaude()
    fal = FakeGateway()
    report = go(env, claude, fal, tmp_path)
    assert fal.calls == []
    assert len(report.skipped_budget) == len(plan.items)
    summary = (tmp_path / "days" / "2026-10-26" / "summary_tr.md").read_text(encoding="utf-8")
    assert "story_1" in summary and "Bütçe" in summary


def test_run_day_planner_failure_writes_nothing(tmp_path, env):
    claude = FakeClaude([arc(), ClaudeError("refusal")])
    fal = FakeGateway()
    with pytest.raises(ClaudeError):
        go(env, claude, fal, tmp_path)
    assert load_plan(tmp_path, MON) is None
    assert not (tmp_path / "life_log.jsonl").exists()
    assert not list(tmp_path.rglob("*.png"))
    assert fal.calls == []


def _fill_ledger(tmp_path):
    ts = datetime(2026, 10, 26, 18, 0, tzinfo=timezone.utc).isoformat()
    (tmp_path / "ledger.jsonl").write_text(json.dumps({"ts": ts, "usd": 4.99}) + "\n", encoding="utf-8")


def test_planning_blocked_by_daily_cap(tmp_path, env):
    _fill_ledger(tmp_path)
    claude = FakeClaude([arc(), make_plan()])
    with pytest.raises(ClaudeError, match="budget cap"):
        go(env, claude, FakeGateway(), tmp_path)
    assert claude.calls == []
    assert load_plan(tmp_path, MON) is None


def test_plan_day_blocked_by_cap_after_arc_exists(tmp_path, env):
    save_arc(tmp_path, arc())
    _fill_ledger(tmp_path)
    claude = FakeClaude([make_plan()])
    with pytest.raises(ClaudeError, match="budget cap"):
        go(env, claude, FakeGateway(), tmp_path)
    assert claude.calls == []


def test_existing_raw_is_reused_without_rendering(tmp_path, env):
    from keira.store import item_path

    seed(tmp_path, make_plan(feed=False, stories=1))
    raw = item_path(tmp_path, MON, "story_1", "raw")
    raw.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (576, 1024), "gray").save(raw, format="PNG")
    claude = FakeClaude([ok()])
    fal = FakeGateway()
    report = go(env, claude, fal, tmp_path)
    assert report.ready == ["story_1"]
    assert fal.calls == [] and len(claude.calls) == 1


def test_failed_items_are_not_retried(tmp_path, env):
    bad = QAResult(passed=False, same_person=False, beauty_mark="left_cheek", issues=["different face"])
    seed(tmp_path, make_plan(feed=False, stories=1))
    fal = FakeGateway([render_result()] * 3)
    go(env, FakeClaude([bad, bad, bad]), fal, tmp_path)
    claude2 = FakeClaude()
    report = go(env, claude2, fal, tmp_path)
    assert len(fal.calls) == 3 and claude2.calls == []
    assert report.failed == [("story_1", "different face; different person")]
    summary = (tmp_path / "days" / "2026-10-26" / "summary_tr.md").read_text(encoding="utf-8")
    assert "story_1: different face; different person" in summary


def test_render_error_counts_as_one_attempt(tmp_path, env):
    seed(tmp_path, make_plan(feed=False, stories=1))
    fal = FakeGateway([render_result()] * 2, fail_on_call=0)
    claude = FakeClaude([ok()])
    report = go(env, claude, fal, tmp_path)
    assert report.ready == ["story_1"]
    assert len(fal.calls) == 2 and len(claude.calls) == 1


def test_qa_error_retries_qa_on_same_raw(tmp_path, env):
    seed(tmp_path, make_plan(feed=False, stories=1))
    fal = FakeGateway([render_result()] * 2)
    claude = FakeClaude([ClaudeUnavailable("down"), ClaudeUnavailable("down"), ok()])
    report = go(env, claude, fal, tmp_path)
    assert report.ready == ["story_1"]
    assert len(fal.calls) == 1 and len(claude.calls) == 3


def test_qa_outage_on_all_attempts_is_skipped_and_next_run_reuses_raw(tmp_path, env):
    seed(tmp_path, make_plan(feed=False, stories=1))
    fal = FakeGateway([render_result()] * 3)
    claude = FakeClaude([ClaudeUnavailable("down")] * 3)
    report = go(env, claude, fal, tmp_path)
    assert report.skipped_error == ["story_1"] and not report.failed and not report.ready
    assert "story_1" not in item_status(tmp_path, MON)
    summary = (tmp_path / "days" / "2026-10-26" / "summary_tr.md").read_text(encoding="utf-8")
    assert "Geçici hata" in summary
    claude2 = FakeClaude([ok()])
    report2 = go(env, claude2, fal, tmp_path)
    assert report2.ready == ["story_1"] and len(fal.calls) == 1


def test_fal_outage_on_all_attempts_is_skipped_not_failed(tmp_path, env):
    class Down(FakeGateway):
        def run(self, kind, arguments):
            self.calls.append((kind, arguments))
            raise GatewayError("connection reset")

    seed(tmp_path, make_plan(feed=False, stories=1))
    fal = Down()
    report = go(env, FakeClaude(), fal, tmp_path)
    assert report.skipped_error == ["story_1"] and not report.failed
    assert len(fal.calls) == 3
    assert "story_1" not in item_status(tmp_path, MON)
    fal2 = FakeGateway([render_result()])
    assert go(env, FakeClaude([ok()]), fal2, tmp_path).ready == ["story_1"]


def test_nsfw_render_on_all_attempts_is_failed(tmp_path, env):
    nsfw = {"images": [{"url": "u"}], "has_nsfw_concepts": [True]}
    seed(tmp_path, make_plan(feed=False, stories=1))
    report = go(env, FakeClaude(), FakeGateway([nsfw] * 3), tmp_path)
    assert [i for i, _ in report.failed] == ["story_1"] and not report.skipped_error


def _ledger_at(tmp_path, ts):
    (tmp_path / "ledger.jsonl").write_text(json.dumps({"ts": ts.isoformat(), "usd": 4.99}) + "\n", encoding="utf-8")


def test_cap_keyed_on_spend_day_not_target_date(tmp_path, env):
    # ledger line dated the day before the target (= "today"): blocks a run for tomorrow
    _ledger_at(tmp_path, datetime(2026, 10, 25, 18, 0, tzinfo=timezone.utc))
    seed(tmp_path, make_plan(feed=False, stories=1))
    fal = FakeGateway()
    report = go(env, FakeClaude(), fal, tmp_path, today=date(2026, 10, 25))
    assert fal.calls == [] and report.skipped_budget == ["story_1"]
    # spend dated on the target date does not count against today
    _ledger_at(tmp_path, datetime(2026, 10, 26, 18, 0, tzinfo=timezone.utc))
    fal2 = FakeGateway([render_result()])
    report2 = go(env, FakeClaude([ok()]), fal2, tmp_path, today=date(2026, 10, 25))
    assert report2.ready == ["story_1"]


def test_summary_bugun_shows_todays_spend(tmp_path, env):
    _ledger_at(tmp_path, datetime(2026, 10, 25, 18, 0, tzinfo=timezone.utc))
    (tmp_path / "ledger.jsonl").write_text(
        json.dumps({"ts": datetime(2026, 10, 25, 18, 0, tzinfo=timezone.utc).isoformat(), "usd": 1.25}) + "\n",
        encoding="utf-8",
    )
    seed(tmp_path, make_plan(feed=False, stories=1))
    go(env, FakeClaude([ok()]), FakeGateway([render_result()]), tmp_path, today=date(2026, 10, 25))
    summary = (tmp_path / "days" / "2026-10-26" / "summary_tr.md").read_text(encoding="utf-8")
    assert "Bugün: $1.25" in summary


def test_photo_dump_renders_all_posts_at_feed_size(tmp_path, env):
    seed(tmp_path, make_plan(stories=3, photos=3))
    claude = FakeClaude([ok()] * 6)
    fal = FakeGateway([render_result()] * 6)
    report = go(env, claude, fal, tmp_path)
    assert report.ready == ["story_1", "story_2", "story_3", "post_1", "post_2", "post_3"]
    items = tmp_path / "days" / "2026-10-26" / "items"
    for i in (1, 2, 3):
        assert Image.open(items / f"post_{i}.png").size == (1080, 1350)
    assert [c[1]["image_size"] for c in fal.calls[3:]] == ["portrait_4_3"] * 3
    summary = (tmp_path / "days" / "2026-10-26" / "summary_tr.md").read_text(encoding="utf-8")
    assert summary.splitlines()[0].endswith("— 3 story")
    assert "post" not in summary.lower()  # posts are handled in chat


def test_summary_shows_stories_only():
    from keira.daily import DayReport, summary_tr

    plan = make_plan(feed=False, stories=2)
    text = summary_tr(plan, DayReport(date=MON))
    assert text.splitlines()[0].endswith("— 2 story") and "post" not in text.lower()
    with_post = summary_tr(make_plan(stories=2, photos=1), DayReport(date=MON))
    assert with_post == text  # a post never shows in the WhatsApp summary


def test_overlay_position_reaches_compose(tmp_path, env, monkeypatch):
    seen = []
    real = daily.to_story
    monkeypatch.setattr(
        daily, "to_story",
        lambda raw, out, text, pos="bottom", capture="clean": (seen.append((pos, capture)), real(raw, out, text, pos, capture))[1],
    )
    plan = make_plan(feed=False, stories=1)
    plan.items[0].overlay_position = "top"
    plan.items[0].scene.capture = "shaky"
    seed(tmp_path, plan)
    go(env, FakeClaude([ok()]), FakeGateway([render_result()]), tmp_path)
    assert seen == [("top", "shaky")]


def _pin(tmp_path, d=MON):
    pin = tmp_path / "pinned" / d.isoformat()
    pin.mkdir(parents=True)
    posts = [
        PlannedItem(id="post_1", kind="feed", la_time=time(10), scene=scene(), caption="dump 🎃 #virtualcreator"),
        PlannedItem(id="post_2", kind="feed", la_time=time(10),
                    scene=scene().model_copy(update={"keira_visible": False})),
    ]
    (pin / "post.json").write_text(json.dumps([p.model_dump(mode="json") for p in posts]), encoding="utf-8")
    for p, color in zip(posts, ("red", "blue")):
        Image.new("RGB", (1080, 1350), color).save(pin / f"{p.id}.png", format="PNG")
    return posts


def test_pinned_post_joins_the_day_without_rendering(tmp_path, env):
    _pin(tmp_path)
    claude = FakeClaude([arc(), make_plan(feed=False)] + [ok()] * 5)
    fal = FakeGateway([render_result()] * 5)
    report = go(env, claude, fal, tmp_path)
    assert "post day" not in claude.calls[1]["content"]
    assert len(fal.calls) == 5  # stories only
    plan = load_plan(tmp_path, MON)
    feeds = [i for i in plan.items if i.kind == "feed"]
    assert [f.id for f in feeds] == ["post_1", "post_2"] and feeds[0].la_time == time(10)
    st = item_status(tmp_path, MON)
    assert st["post_1"]["status"] == "ready" and st["post_1"]["note"] == "pinned"
    assert st["post_1"]["decision"] == "approved" and st["post_2"]["decision"] == "approved"  # approved in chat
    items = tmp_path / "days" / "2026-10-26" / "items"
    assert Image.open(items / "post_2.png").getpixel((0, 0)) == (0, 0, 255)
    assert "post_1" in report.ready and "post_2" in report.ready


def test_pinned_post_replaces_posts_of_an_existing_plan(tmp_path, env):
    seed(tmp_path, make_plan())
    _pin(tmp_path)
    go(env, FakeClaude([ok()] * 5), FakeGateway([render_result()] * 5), tmp_path)
    plan = load_plan(tmp_path, MON)
    assert [i.id for i in plan.items if i.kind == "feed"] == ["post_1", "post_2"]


def test_pinned_post_already_imported_gets_approved_on_the_next_run(tmp_path, env):
    seed(tmp_path, make_plan(feed=False))
    _pin(tmp_path)
    go(env, FakeClaude([ok()] * 5), FakeGateway([render_result()] * 5), tmp_path)
    update_item(tmp_path, MON, "post_2", decision=None)  # imported before pins counted as approved
    go(env, FakeClaude([]), FakeGateway([]), tmp_path)
    assert item_status(tmp_path, MON)["post_2"]["decision"] == "approved"
