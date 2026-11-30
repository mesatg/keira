from datetime import datetime, timedelta, timezone

from fakes import FakeInstagram, FakeWhatsApp

from keira import jobs, notify
from keira.config import Settings
from keira.whatsapp import WhatsAppError

NOW = datetime(2026, 12, 7, 7, 0, tzinfo=timezone.utc)  # Monday 10:00 TR


def settings_for(tmp_path):
    return Settings(data_dir=tmp_path, public_base_url="https://k.example", _env_file=None)


def media(i, kind="REELS", days_ago=1):
    return {"id": f"m{i}", "media_type": "VIDEO" if kind == "REELS" else "CAROUSEL_ALBUM",
            "media_product_type": kind, "timestamp": NOW - timedelta(days=days_ago),
            "permalink": f"https://instagram.com/p/m{i}", "like_count": 10 * i, "comments_count": i}


class Insights(FakeInstagram):
    def media_insights(self, media_id, metrics):
        self._record("media_insights", media_id, metrics)
        views = {"m1": 9100, "m2": 1200}.get(media_id, 50)
        return {"views": views, "reach": views // 2, "likes": 100, "comments": 5, "saved": 20, "shares": 7}


def test_weekly_report_sums_posts_and_reels_through_the_template(tmp_path):
    ig = Insights()
    ig.media = [media(1, "REELS"), media(2, "FEED"), media(3, "FEED", days_ago=9)]
    wa = FakeWhatsApp()
    jobs.weekly_report(settings_for(tmp_path), ig, wa, NOW)
    [(method, (name, lang, params))] = wa.sent
    assert method == "send_template" and name == notify.WEEKLY_TEMPLATE and lang == "tr"
    period, summary = params
    assert "30 Kas" in period and "6 Ara" in period
    assert "1 post, 1 reels" in summary and "10,3B görüntülenme" in summary
    assert "200 beğeni" in summary and "40 kaydetme" in summary and "14 paylaşım" in summary
    assert "en iyisi: reels" in summary and "instagram.com/p/m1" in summary


def test_weekly_report_with_nothing_posted_says_so(tmp_path):
    wa = FakeWhatsApp()
    jobs.weekly_report(settings_for(tmp_path), Insights(), wa, NOW)
    assert "paylaşım yok" in wa.sent[0][1][2][1]


def test_weekly_report_falls_back_to_counts_and_text(tmp_path):
    ig = FakeInstagram(fail_on={"media_insights": RuntimeError("no insights")})
    ig.media = [media(4, "FEED")]
    wa = FakeWhatsApp(fail_on={"send_template": WhatsAppError("not approved")})
    jobs.weekly_report(settings_for(tmp_path), ig, wa, NOW)
    assert [m for m, _ in wa.sent] == ["send_template", "send_text"]
    assert "40 beğeni" in wa.sent[1][1][0]


def test_media_watch_tells_about_a_new_reel_once_and_skips_the_first_run(tmp_path):
    s, ig, wa = settings_for(tmp_path), FakeInstagram(), FakeWhatsApp()
    ig.media = [media(1, "REELS")]
    jobs.media_watch(s, ig, wa, NOW)  # the first run only remembers what is already there
    assert wa.sent == []
    ig.media.append(media(2, "REELS", days_ago=0))
    ig.media.append(media(3, "FEED", days_ago=0))  # posts are announced by the publisher, not here
    jobs.media_watch(s, ig, wa, NOW)
    jobs.media_watch(s, ig, wa, NOW)
    [(method, (name, _, params))] = wa.sent
    assert method == "send_template" and name == notify.UPDATE_TEMPLATE
    assert params[0] == "yeni bir video (reels)" and "instagram.com/p/m2" in params[1]


def test_report_jobs_are_scheduled():
    assert "weekly_report" in jobs.SCHEDULED_EXTRA and "media_watch" in jobs.SCHEDULED_EXTRA


def test_weekly_summary_addresses_the_user_as_efendim(tmp_path):
    ig = Insights()
    ig.media = [media(1, "REELS")]
    wa = FakeWhatsApp()
    jobs.weekly_report(settings_for(tmp_path), ig, wa, NOW)
    assert wa.sent[0][1][2][1].endswith("efendim")


def test_scheduled_report_jobs_run_through_run_job(tmp_path):
    """The scheduler calls run_job; every scheduled job needs its lock (a missing one crashed both jobs live)."""
    ig, wa = Insights(), FakeWhatsApp()
    ig.media = [media(1, "REELS")]
    deps = jobs.Deps(wa=wa, ig=ig, run_day=lambda d: None, run_regen=lambda d: None)
    s = settings_for(tmp_path)
    assert jobs.run_job("weekly_report", s, deps, NOW) is True
    assert jobs.run_job("media_watch", s, deps, NOW) is True
    assert wa.sent and wa.sent[0][1][0] == notify.WEEKLY_TEMPLATE
