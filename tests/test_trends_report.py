import json
from datetime import datetime, timezone

from keira.trends.models import (
    AudioNote,
    ProductionNote,
    SampleVideo,
    TrendAnalysis,
    TrendIdea,
    TrendReport,
    TrendSignal,
)
from keira.trends.report import (
    frame_path,
    list_weeks,
    load_report,
    new_token,
    render_html,
    render_index,
    save_report,
    trends_dir,
)

NOW = datetime(2026, 11, 8, 4, 0, tzinfo=timezone.utc)


def _analysis() -> TrendAnalysis:
    return TrendAnalysis(
        summary="SUMMARY-TXT", hook="HOOK-TXT", structure="STRUCT-TXT", why_it_works="WHY-TXT",
        kei_version="KEI-TXT",
        audio=AudioNote(name="Sound A", kind="music", language_bound=False),
        production=ProductionNote(difficulty="easy", technique="i2v", est_trial_usd=1.5),
        kei_fit="high",
    )


def _idea(i: int, *, analysed: bool = False, title: str | None = None, parts=None, lifecycle="rising") -> TrendIdea:
    sig = TrendSignal(
        platform="tiktok", country="US", kind="hashtag", key=f"k{i}", title=f"t{i}",
        views=1, likes=1, comments=1, shares=1, posts_7d=1, growth_7d=0.1,
        sample_videos=[SampleVideo(url=f"https://example.com/v{i}", download_url=None,
                                   views=1, likes=1, comments=1, shares=1)],
        seen_at=NOW,
    )
    return TrendIdea(
        id=f"idea-{i}", title=title or f"Idea {i}", kind="hashtag", signals=[sig],
        countries=["US", "TR"], regions=["us", "europe"], platforms=["tiktok", "instagram"],
        score=90 - i, score_parts=parts or {"spread": 20.0, "platform": 10.0, "growth": 15.0, "engagement": 12.0},
        lifecycle=lifecycle, analysis=_analysis() if analysed else None,
    )


def _report(ideas=None, notes=None) -> TrendReport:
    return TrendReport(
        week="2026-11-08", token="tok", status="done", started_at=NOW, finished_at=NOW,
        attempts=1, notes=notes or [], ideas=ideas if ideas is not None else [], spent_usd=1.25,
    )


def test_save_and_load_roundtrip(tmp_path):
    rep = _report([_idea(1, analysed=True)])
    save_report(tmp_path, rep)
    assert (trends_dir(tmp_path, "2026-11-08") / "report.json").exists()
    assert load_report(tmp_path, "2026-11-08") == rep
    assert load_report(tmp_path, "2026-01-01") is None
    assert len(new_token()) >= 32


def test_html_lists_every_idea():
    ideas = [_idea(i, analysed=i < 18) for i in range(40)]
    ideas[0].frame_names = ["frame_0.jpg", "frame_7.jpg"]
    html = render_html(_report(ideas))
    assert html.count('class="card"') == 18
    assert html.count('<tr class="row"') == 40
    assert "SUMMARY-TXT" in html and "KEI-TXT" in html and "🇺🇸" in html
    assert "/trends/2026-11-08/frames/idea-0/frame_0.jpg?t=tok" in html
    assert "/trends/2026-11-08/frames/idea-0/frame_7.jpg?t=tok" in html
    assert html.count("<img") == 2  # ideas with frame_names=[] render no img


def test_html_no_frames_no_img():
    html = render_html(_report([_idea(1, analysed=True)]))
    assert "<img" not in html


def test_html_non_http_links_not_clickable():
    idea = _idea(1, analysed=True)
    idea.signals[0].sample_videos[0].url = "javascript:alert(1)"
    html = render_html(_report([idea]))
    assert 'href="javascript' not in html
    assert "javascript:alert(1)" in html


def test_malformed_url_does_not_crash():
    idea = _idea(1, analysed=True)
    idea.signals[0].sample_videos[0].url = "http://[bad"
    html = render_html(_report([idea]))
    assert 'href="http://[bad' not in html
    assert "http://[bad" in html


def test_token_and_week_are_url_encoded():
    rep = _report([_idea(1, analysed=True)]).model_copy(update={"token": "a&b c"})
    idea = rep.ideas[0]
    idea.frame_names = ["frame_0.jpg"]
    assert "?t=a%26b%20c" in render_html(rep)
    assert "?t=a%26b%20c" in render_index([rep])


def test_load_report_corrupt_returns_none(tmp_path):
    d = trends_dir(tmp_path, "2026-11-08")
    d.mkdir(parents=True)
    (d / "report.json").write_text("{not json", encoding="utf-8")
    assert load_report(tmp_path, "2026-11-08") is None


def test_html_escapes_text():
    idea = _idea(1, analysed=True, title="<script>x</script>")
    idea.analysis_note = "<b>note</b>"
    html = render_html(_report([idea], notes=["<i>n</i>"]))
    assert "<script>x</script>" not in html
    assert "&lt;script&gt;x&lt;/script&gt;" in html
    assert "<b>note</b>" not in html and "<i>n</i>" not in html


def test_html_marks_missing_parts_and_declining():
    idea = _idea(1, analysed=True, parts={"spread": None, "platform": 10.0, "growth": 5.0, "engagement": None},
                 lifecycle="declining")
    html = render_html(_report([idea]))
    assert "veri yok" in html
    assert "geç kalındı" in html


def test_old_report_with_announcement_fields_still_loads(tmp_path):
    rep = _report([_idea(0)])
    body = rep.model_dump(mode="json") | {"announced_at": "2026-11-08T07:00:00+00:00", "announce_pending": True}
    d = trends_dir(tmp_path, rep.week)
    d.mkdir(parents=True)
    (d / "report.json").write_text(json.dumps(body), encoding="utf-8")
    loaded = load_report(tmp_path, rep.week)
    assert loaded is not None and loaded.ideas == rep.ideas
    assert not hasattr(loaded, "announce_pending")


def test_frame_path_rejects_traversal(tmp_path):
    frames = trends_dir(tmp_path, "2026-11-08") / "frames" / "idea-1"
    frames.mkdir(parents=True)
    (frames / "frame_1.jpg").write_bytes(b"x")
    (tmp_path / "trends" / "2026-11-08" / "report.json").write_text("{}", encoding="utf-8")
    assert frame_path(tmp_path, "2026-11-08", "idea-1", "frame_1.jpg") == frames / "frame_1.jpg"
    assert frame_path(tmp_path, "2026-11-08", "idea-1", "../report.json") is None
    assert frame_path(tmp_path, "2026-11-08", "idea-1", "frame_1.png") is None
    assert frame_path(tmp_path, "2026-11-08", "../x", "frame_1.jpg") is None
    assert frame_path(tmp_path, "2026-11-08", "idea-1", "frame_2.jpg") is None


def test_list_weeks_newest_first(tmp_path):
    assert list_weeks(tmp_path) == []
    for w in ("2026-10-25", "2026-11-08", "2026-11-01"):
        save_report(tmp_path, _report().model_copy(update={"week": w}))
    assert list_weeks(tmp_path) == ["2026-11-08", "2026-11-01", "2026-10-25"]


def test_render_index_links_weeks():
    html = render_index([_report([_idea(0)]), _report().model_copy(update={"week": "2026-11-01"})])
    assert "/trends/2026-11-08?t=tok" in html and "/trends/2026-11-01?t=tok" in html


def test_peak_trends_come_first_then_rising_unknown_declining_by_score():
    ideas = [
        _idea(1, title="Rising high", lifecycle="rising"),
        _idea(2, title="Declining", lifecycle="declining"),
        _idea(3, title="Unknown", lifecycle="unknown"),
        _idea(4, title="Peak low", lifecycle="peak"),
        _idea(5, title="Peak lower", lifecycle="peak", analysed=True),
        _idea(6, title="Rising low", lifecycle="rising", analysed=True),
    ]
    page = render_html(_report(ideas))
    table = page[page.index("Tüm trendler"):]
    order = [t for t in ["Peak low", "Peak lower", "Rising high", "Rising low", "Unknown", "Declining"]]
    assert sorted(order, key=table.index) == order
    cards = page[: page.index("Tüm trendler")]
    assert cards.index("Peak lower") < cards.index("Rising low")


def test_table_rows_carry_the_idea_id():
    page = render_html(_report([_idea(1)]))
    assert 'data-id="idea-1"' in page
