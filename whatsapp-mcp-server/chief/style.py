"""The owner's writing style, learned locally from her own recent outgoing messages in private chats she allowed
(no AI, nothing stored): the greeting she opens with, the emoji she ends with, and whether she writes short.
Follow-up drafts use it so they sound like her. A draft is still only a draft until she approves it."""

from __future__ import annotations

import re
from collections import Counter

from .autoreply import says_automatic

GREETINGS = ("בוקר טוב", "ערב טוב", "צהריים טובים", "היי", "הי", "היוש", "שלום", "אהלן", "הלו")
EMOJIS = ("🙏", "😊", "🙂", "❤️", "💕", "✨", "🌸", "😘", "👍", "🤍", "💛", "🌷", "😍")
DEFAULT = {"greeting": "היי", "emoji": "🙏", "short": False, "samples": 0}
MIN_VOTES = 3


def learn(db, perms, exclude: set[str] | tuple = (), limit: int = 300) -> dict:
    """From the owner's own messages only (is_from_me), in readable private chats, never the assistant chat."""
    rows = db.query(
        f"SELECT m.chat_jid, m.content FROM messages m WHERE m.is_from_me = 1 AND m.content != '' "
        f"AND m.chat_jid NOT LIKE '%@g.us' AND {perms.vis('m.chat_jid')} ORDER BY m.ts DESC LIMIT ?", (limit,))
    # each text once (a saved reply sent to many people is one vote), never an automatic reply
    texts = list(dict.fromkeys(r["content"].strip() for r in rows
                               if r["chat_jid"].split("@")[0] not in exclude and 0 < len(r["content"].strip()) <= 300
                               and not says_automatic(r["content"])))
    if not texts:
        return dict(DEFAULT)
    greet, emoji = Counter(), Counter()
    for t in texts:
        for g in GREETINGS:
            if re.match(rf"{g}(?![א-ת])", t):
                greet[g] += 1
                break
        tail = t[-6:]
        for e in EMOJIS:
            if e in tail:
                emoji[e] += 1
                break
    lengths = sorted(len(t) for t in texts)
    out = dict(DEFAULT, samples=len(texts))
    if greet and greet.most_common(1)[0][1] >= MIN_VOTES:
        out["greeting"] = greet.most_common(1)[0][0]
    if emoji and emoji.most_common(1)[0][1] >= MIN_VOTES:
        out["emoji"] = emoji.most_common(1)[0][0]
    elif len(texts) >= 10 and not emoji:
        out["emoji"] = ""  # she does not use emoji - neither does the draft
    out["short"] = len(texts) >= 10 and lengths[len(lengths) // 2] < 35
    return out
