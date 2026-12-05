"""Deterministic command parsing (Hebrew + English) and date parsing."""

from datetime import datetime

import pytest

from chief.dates import parse_deadline, parse_when
from chief.nlu import parse
from chief.timeutil import tz_of

TZ = tz_of("Asia/Jerusalem")

CASES = [
    ("דשבורד", "menu"), ("תפריט", "menu"), ("/ai", "menu"), ("עזרה", "help"), ("עצור הכל", "kill"),
    ("בטל", "cancel"), ("עוד", "more"), ("חזור", "back"), ("תפרט", "details"), ("תמשיך", "continue"),
    ("כן", "yes"), ("1", "select"), ("אשר שליחה 123456", "approve"), ("אשר 123456", "approve"),
    ("סטטוס", "status"), ("הרשאות", "permissions"), ("הגדרות", "settings"), ("מה קראת?", "what_read"),
    ("סיכום יומי ב-7:30", "digest_time"), ("שעת סיכום 07:30", "digest_time"),
    ("שעות שקט מ-22 עד 7", "quiet_hours"), ("מצב קצר", "short_mode"), ("שמור הודעות 90 יום", "retention"),
    ("הפעל AI", "ai_consent"), ("אפשר שליחה לנועה", "perm_read_send"), ("הסתר את דניאל", "perm_hide"),
    ("משימה חדשה: לשלוח חשבונית", "new_task"), ("תזכיר לי מחר ב-10 להתקשר לדניאל", "remind"),
    ("סמן כבוצע", "task_done"), ("טופל", "task_done"), ("אל תזכיר שוב", "task_dismiss"),
    ("שלח לנועה: היי", "send_to"), ("נסח תשובה", "draft_reply"), ("נסח תשובה לנועה", "draft_reply"),
    ("שלח לי את הבריף של נועה", "send_file"), ("הצג שיחה", "show_chat"), ("סיכום שבועי", "weekly"),
    ("סיכום", "digest_today"), ("מה פספסתי", "digest_today"), ("מי מחכה לי", "waiting"),
    ("למי לא עניתי", "waiting"), ("הצעות מחיר", "quotes"), ("מה הבטחתי", "commitments"),
    ("דדליינים", "deadlines"), ("דדליין", "deadlines"), ("משימות", "tasks"), ("משימות דחופות", "tasks"),
    ("קבוצות", "groups"), ("מסמכים", "documents"), ("סכם את השיחה עם דניאל", "summarize_chat"),
    ("חפש לוגו", "search"), ("מה נועה אמרה על הלוגו?", "ask"), ("השני", "select"), ("בעוד שעה", "snooze"),
]


@pytest.mark.parametrize("text,intent", CASES)
def test_intents(text, intent):
    assert parse(text, "🤖").name == intent


def test_agent_prefix_is_stripped():
    assert parse("🤖 דשבורד", "🤖").name == "menu"


def test_send_to_extracts_name_and_text():
    it = parse("שלח לנועה: הקבצים יגיעו היום: 16:00")
    assert it.args == {"name": "נועה", "text": "הקבצים יגיעו היום: 16:00"}


def test_approve_requires_digits_only():
    assert parse("אשר שליחה").name != "approve"
    assert parse("אשר שליחה 12ab56").name != "approve"


def _now(y=2026, m=12, d=5, hh=12, mm=0):  # Saturday
    return datetime(y, m, d, hh, mm, tzinfo=TZ)


@pytest.mark.parametrize("text,expect", [
    ("מחר ב-10", (2026, 12, 6, 10, 0)),
    ("מחרתיים בבוקר", (2026, 12, 7, 9, 0)),
    ("בעוד שעתיים", (2026, 12, 5, 14, 0)),
    ("בעוד 3 ימים", (2026, 12, 8, 12, 0)),
    ("יום שני ב-14:30", (2026, 12, 7, 14, 30)),
    ("ביום חמישי בערב", (2026, 12, 10, 19, 0)),
    ("15/12", (2026, 12, 15, 9, 0)),
    ("tomorrow at 5pm", (2026, 12, 6, 17, 0)),
    ("in 2 hours", (2026, 12, 5, 14, 0)),
])
def test_parse_when(text, expect):
    w = parse_when(text, _now())
    assert w is not None, text
    assert (w.dt.year, w.dt.month, w.dt.day, w.dt.hour, w.dt.minute) == expect


def test_parse_when_none_without_time_expression():
    assert parse_when("תודה רבה!", _now()) is None


def test_deadline_needs_explicit_keyword():
    # never invent due dates: a weekday mentioned in passing is not a deadline
    assert parse_deadline("נפגשים ביום ראשון ב-10 במשרד?", _now()) is None
    d = parse_deadline("צריך את החשבוניות עד ה-15/12 בבקשה", _now())
    assert d and (d.dt.month, d.dt.day) == (12, 15)


def test_dst_spring_forward_keeps_wall_clock():
    # Israel DST 2027 starts Friday 26/03 at 02:00 -> 03:00
    before = datetime(2027, 3, 25, 12, 0, tzinfo=TZ)
    w = parse_when("מחר ב-8", before)
    assert (w.dt.day, w.dt.hour) == (26, 8)
    assert w.dt.utcoffset().total_seconds() == 3 * 3600
    assert before.utcoffset().total_seconds() == 2 * 3600
