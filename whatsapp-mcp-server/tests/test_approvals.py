"""Send approval: one-time code bound to recipient + content, expiry, reuse,
wrong codes, supersede, policy re-check, HMAC compatible with the Go bridge."""

import re

from chief import timeutil
from chief.approvals import sign
from chief.synthetic import DANIEL, FAMILY, MEIRAV, NOA
from conftest import KEY


def code_of(text: str) -> str:
    return re.search(r"אשרי? שליחה (\d{6})", text).group(1)


def test_hmac_known_answer_matches_go_bridge():
    # same vector as whatsapp-bridge/approval_test.go
    sig = sign(KEY, "fixed-approval", "972500000002@s.whatsapp.net", "שלום", "c@g.us", "m1", 1900000000)
    assert sig == "2cd6405f48e4a0d6cbdf1525d00ed649e0e0273e53e179b87fe2d3edb228494e"


def test_draft_then_approve_sends_exactly_once(h):
    out = h.say("שלח לנועה: הקבצים יגיעו היום")
    assert "אשרי שליחה" in out and not [r for r in h.outbox() if r["kind"] == "approved"]
    code = code_of(out)
    res = h.say(f"אשר שליחה {code}")
    assert "נשלח" in res
    sent = [r for r in h.outbox() if r["kind"] == "approved"]
    assert len(sent) == 1 and sent[0]["chat_jid"] == NOA and sent[0]["text"] == "הקבצים יגיעו היום"
    # replaying the same code (duplicate delivery or a copy-paste) does nothing
    again = h.say(f"אשר שליחה {code}")
    assert "אין טיוטה" in again
    assert len([r for r in h.outbox() if r["kind"] == "approved"]) == 1


def test_duplicate_inbound_id_is_ignored(h):
    code = code_of(h.say("שלח לנועה: בדיקה"))
    h.say(f"אשר שליחה {code}", msg_id="dup-1")
    h.say(f"אשר שליחה {code}", msg_id="dup-1")
    assert len([r for r in h.outbox() if r["kind"] == "approved"]) == 1


def test_wrong_code_three_times_locks(h):
    code = code_of(h.say("שלח לנועה: בדיקה"))
    wrong = "000000" if code != "000000" else "111111"
    assert "שגוי" in h.say(f"אשר שליחה {wrong}")
    h.say(f"אשר שליחה {wrong}")
    h.say(f"אשר שליחה {wrong}")
    h.say(f"אשר שליחה {code}")  # correct code is useless after the lock
    assert not [r for r in h.outbox() if r["kind"] == "approved"]


def test_code_expires(h):
    code = code_of(h.say("שלח לנועה: בדיקה"))
    timeutil.set_clock_offset(11 * 60)
    out = h.say(f"אשר שליחה {code}")
    assert "פג" in out or "תוקף" in out
    assert not [r for r in h.outbox() if r["kind"] == "approved"]


def test_new_draft_supersedes_old_code(h):
    old = code_of(h.say("שלח לנועה: גרסה ראשונה"))
    new = code_of(h.say("שלח לדניאל: גרסה שנייה"))
    if old != new:
        h.say(f"אשר שליחה {old}")
        assert not [r for r in h.outbox() if r["kind"] == "approved"]
    h.say(f"אשר שליחה {new}")
    sent = [r for r in h.outbox() if r["kind"] == "approved"]
    assert len(sent) == 1 and sent[0]["chat_jid"] == DANIEL and sent[0]["text"] == "גרסה שנייה"


def test_edit_issues_new_code_bound_to_new_text(h):
    old = code_of(h.say("שלח לנועה: טקסט ישן"))
    new = code_of(h.say("ערוך: טקסט חדש"))
    if old != new:
        h.say(f"אשר שליחה {old}")
        assert not [r for r in h.outbox() if r["kind"] == "approved"]
    h.say(f"אשר שליחה {new}")
    assert [r["text"] for r in h.outbox() if r["kind"] == "approved"] == ["טקסט חדש"]


def test_cannot_draft_to_read_only_or_hidden(h):
    out = h.say("שלח למירב: היי")
    assert "אשר שליחה" not in out
    out = h.say("שלח למשפחה: היי")
    assert "אשר שליחה" not in out
    assert not [r for r in h.outbox() if r["kind"] == "approved"]


def test_policy_downgrade_after_draft_blocks_send(h):
    code = code_of(h.say("שלח לנועה: היי"))
    h.svc.perms.set(NOA, "read_only", actor="test")
    out = h.say(f"אשר שליחה {code}")
    assert "נשלח" not in out.split("\n")[0]
    assert not [r for r in h.outbox() if r["kind"] == "approved"]


def test_mock_provider_rejects_forged_or_tampered_approvals(h):
    p = h.svc.provider
    exp = timeutil.now_ts() + 300
    good = sign(KEY, "a1", NOA, "hi", "", "", exp)
    assert p.send_approved(NOA, "hi", approval={"id": "a1", "expires_at": exp, "signature": "00" * 32})["status"] != "sent"
    # signature for other text / other recipient
    assert p.send_approved(NOA, "bye", approval={"id": "a1", "expires_at": exp, "signature": good})["status"] != "sent"
    assert p.send_approved(MEIRAV, "hi", approval={"id": "a1", "expires_at": exp,
                                                   "signature": sign(KEY, "a1", MEIRAV, "hi", "", "", exp)})["status"] != "sent"
    assert p.send_approved(FAMILY, "hi", approval={"id": "a1", "expires_at": exp,
                                                   "signature": sign(KEY, "a1", FAMILY, "hi", "", "", exp)})["status"] != "sent"
    assert p.send_approved(NOA, "hi", approval={"id": "a1", "expires_at": exp, "signature": good})["status"] == "sent"
    # reuse of the same approval id
    assert p.send_approved(NOA, "hi", approval={"id": "a1", "expires_at": exp, "signature": good})["status"] != "sent"


def test_code_never_reaches_audit_log_or_db_in_clear(h):
    code = code_of(h.say("שלחי לנועה: בדיקה"))
    h.say(f"אשרי שליחה {code}")  # the feminine form is an approval too - and is redacted like the other
    dump = "\n".join(str(tuple(r)) for t in ("audit_log", "approvals", "assistant_turns")
                     for r in h.svc.db.query(f"SELECT * FROM {t}"))
    assert code not in dump
