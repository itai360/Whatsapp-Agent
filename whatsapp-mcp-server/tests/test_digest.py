"""Morning digest layout: counts, to handle today, waiting for others, meetings."""

from chief import digest
from chief.timeutil import now_ts, start_of_local_day


def test_morning_snapshot_layout(h):
    svc = h.svc
    t_today, _ = svc.tasks.create("שליחת תוכנית חשמל סופית לקבלן", "commitment", priority="high", merge=False,
                                  origin="manual")
    t_wait, _ = svc.tasks.create("הצעת מחיר מהנגר", "client_wait", merge=False, origin="manual",
                                 waiting_since=now_ts() - 4 * 86400)
    day0 = start_of_local_day(svc.tz)
    svc.calendar.suggest("פגישה עם ספק תאורה", day0 + 86400 - 3600, origin="manual")
    text, items = digest.daily(svc)
    assert text.startswith("🌅 *") and "סיכום יומי" in text
    # one plain sentence with the same numbers as the sections below it (no separate counters that disagree)
    gist = text.split("\n")[2]
    assert "לטיפול היום" in gist and "את מחכה" in gist and gist.index("לטיפול היום") < gist.index("את מחכה")
    order = [text.index(s) for s in ("❗ לטיפול היום", "את מחכה לאחרים", "פגישות היום")]
    assert order == sorted(order)
    assert "שליחת תוכנית חשמל" in text and "הצעת מחיר מהנגר" in text and "4 ימים" in text
    assert "פגישה עם ספק תאורה" in text
    ids = [i.args.get("task_id") for i in items]
    assert t_today in ids and t_wait in ids  # every listed item is answerable by number
    assert "כתוב " not in text  # feminine address
