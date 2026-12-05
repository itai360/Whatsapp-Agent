"""Digest scheduling: exactly once per day across ticks and restarts, missed
vs. late catch-up, retries, DST, quiet hours and reminders."""

import time
from datetime import datetime

from chief import timeutil
from chief.channels.base import SendResult
from chief.channels.memory import MemoryChannel
from chief.config import load_config
from chief.llm import FakeProvider
from chief.service import AgentService
from chief.timeutil import tz_of

TZ = tz_of("Asia/Jerusalem")


def at(y, m, d, hh, mm=0):
    timeutil.set_clock_offset(int(datetime(y, m, d, hh, mm, tzinfo=TZ).timestamp()) - int(time.time()))


def digests(h, word="סיכום יומי"):
    return [o.text for _, o in h.channel.sent if word in o.text]


def test_daily_digest_exactly_once_across_ticks_and_restart(make_svc):
    at(2026, 12, 7, 7, 59)  # Monday
    h = make_svc()
    h.svc.tick()
    assert digests(h) == []
    at(2026, 12, 7, 8, 1)
    h.svc.tick()
    h.svc.tick()
    assert len(digests(h)) == 1
    # a restarted service (new process, same database) does not send again
    ch2 = MemoryChannel()
    svc2 = AgentService(load_config(), channel=ch2, llm_provider=FakeProvider())
    svc2.tick()
    assert not [o for _, o in ch2.sent if "סיכום יומי" in o.text]
    row = h.svc.db.one("SELECT status FROM digest_runs WHERE kind='daily' AND local_date='2026-12-07'")
    assert row["status"] == "sent"


def test_late_start_within_catchup_window_sends_with_note(make_svc):
    at(2026, 12, 7, 10, 30)
    h = make_svc()
    h.svc.tick()
    d = digests(h)
    assert len(d) == 1 and "באיחור" in d[0]


def test_too_late_is_recorded_as_missed(make_svc):
    at(2026, 12, 7, 11, 30)
    h = make_svc()
    h.svc.tick()
    assert digests(h) == []
    row = h.svc.db.one("SELECT status FROM digest_runs WHERE kind='daily' AND local_date='2026-12-07'")
    assert row["status"] == "missed"


class FlakyChannel(MemoryChannel):
    fail = True

    def send(self, out):
        if self.fail and out.is_notification:
            return SendResult(False, "", "failed", "offline")
        return super().send(out)


def test_failed_digest_is_retried_then_gives_up(make_svc):
    at(2026, 12, 7, 8, 1)
    cfg = load_config()
    ch = FlakyChannel()
    svc = AgentService(cfg, channel=ch, llm_provider=FakeProvider())
    svc.tick()
    assert svc.db.one("SELECT status, error FROM digest_runs WHERE kind='daily'")["status"] == "failed"
    svc.tick()
    svc.tick()
    svc.tick()  # attempts are capped
    err = svc.db.scalar("SELECT error FROM digest_runs WHERE kind='daily'")
    assert err.startswith("3|")
    ch.fail = False
    svc.tick()
    assert not [o for _, o in ch.sent if "סיכום יומי" in o.text]  # gave up after 3 attempts


def test_retry_succeeds_on_next_tick(make_svc):
    at(2026, 12, 7, 8, 1)
    ch = FlakyChannel()
    svc = AgentService(load_config(), channel=ch, llm_provider=FakeProvider())
    svc.tick()
    ch.fail = False
    svc.tick()
    svc.tick()
    assert len([o for _, o in ch.sent if "סיכום יומי" in o.text]) == 1


def test_digest_time_change_from_chat(make_svc):
    at(2026, 12, 7, 6, 50)
    h = make_svc()
    h.say("סיכום יומי ב-6:45")
    h.svc.tick()
    assert len(digests(h)) == 1


def test_digest_on_dst_switch_day(make_svc):
    at(2027, 3, 26, 7, 59)  # Friday, clocks jumped 02:00 -> 03:00 this morning
    h = make_svc()
    h.svc.tick()
    assert digests(h) == []
    at(2027, 3, 26, 8, 0)
    h.svc.tick()
    assert len(digests(h)) == 1


def test_weekly_digest_on_sunday_only(make_svc):
    at(2026, 12, 6, 8, 5)  # Sunday
    h = make_svc()
    h.svc.tick()
    assert len(digests(h, "סיכום שבועי")) == 1
    at(2026, 12, 7, 8, 5)
    h.svc.tick()
    assert len(digests(h, "סיכום שבועי")) == 1


def test_weekdays_only_setting(make_svc):
    at(2026, 12, 5, 8, 5)  # Saturday
    h = make_svc()
    h.say("סיכום רק בימי חול")
    h.svc.tick()
    assert digests(h) == []


def test_quiet_hours_defer_non_urgent_notifications(make_svc):
    at(2026, 12, 7, 23, 0)
    h = make_svc()
    h.svc.notifier.add("waiting", "⏳ test", "t:1")
    h.svc.tick()
    assert not [o for _, o in h.channel.sent if "⏳ test" in o.text]
    at(2026, 12, 8, 7, 31)
    h.svc.tick()
    assert len([o for _, o in h.channel.sent if "⏳ test" in o.text]) == 1


def test_reminder_fires_once(make_svc):
    at(2026, 12, 7, 9, 0)
    h = make_svc()
    h.say("תזכיר לי בעוד שעה להתקשר לדניאל")
    h.svc.tick()
    assert not [o for _, o in h.channel.sent if o.text.startswith("⏰ *תזכורת:*")]
    at(2026, 12, 7, 10, 1)
    h.svc.tick()
    h.svc.tick()
    assert len([o for _, o in h.channel.sent if o.text.startswith("⏰ *תזכורת:*")]) == 1


def test_kill_switch_stops_scheduled_sends(make_svc):
    at(2026, 12, 7, 7, 0)
    h = make_svc()
    h.say("עצור הכל")
    at(2026, 12, 7, 8, 5)
    before = len(h.channel.sent)
    h.svc.tick()
    assert len(h.channel.sent) == before
