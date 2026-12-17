"""WhatsApp screens and commands for personal life and the shopping list (phase 6). Personal items never
show in business screens; the router hands over the intents, actions and views listed below."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .conversation import MenuItem
from .extraction import short
from .personal import KIND_HE, KIND_ICON
from .timeutil import fmt_when, now_ts

if TYPE_CHECKING:  # pragma: no cover
    from .router import Router
    from .service import AgentService

INTENTS = ("shop_add", "shop_list", "shop_done", "shop_clear", "life", "evening_time")
ACTIONS = ("shop_toggle", "shop_clear_done", "pitem", "pitem_done")
VIEWS = ("shopping", "life", "pitem")
LIFE_KINDS = {"חבילות": ("package",), "תורים": ("appointment",), "ימי הולדת": ("birthday",), "ימי הולדות": ("birthday",),
              "מה להביא לגן": ("bring",), "מה צריך להביא לגן": ("bring",), "מה להביא מחר": ("bring",),
              "גן": ("bring", "pickup_change", "payment", "errand", "event"),
              "הגן": ("bring", "pickup_change", "payment", "errand", "event")}


def _numbered(lines: list[str], items: list[MenuItem]) -> list[str]:
    return lines + [f"{i}. {it.label}" for i, it in enumerate(items, 1)]


def shopping_view(svc: AgentService) -> tuple[str, list[MenuItem]]:
    rows = svc.personal.shop_list(include_done=True)
    if not rows:
        return "🛒 רשימת הקניות ריקה.\nלהוספה: *תוסיפי לקניות* חלב, ביצים ולחם", []
    todo = [r for r in rows if not r["done"]]
    done = [r for r in rows if r["done"]]
    lines, items = [f"🛒 *רשימת קניות* ({len(todo)})"], []
    for r in todo + done:
        items.append(MenuItem(short(r["item"], 24), "shop_toggle", {"shop_id": r["id"]}))
        lines.append(f"{len(items)}. " + (f"~{r['item']}~ ✔️" if r["done"] else r["item"]))
    if done:
        items.append(MenuItem("🧹 נקי את מה שנקנה", "shop_clear_done", {}))
        lines.append(f"{len(items)}. 🧹 נקי את מה שנקנה")
    lines.append("השיבי מספר כדי לסמן · *קניתי* חלב")
    return "\n".join(lines), items


def life_view(svc: AgentService, kinds: list | None = None) -> tuple[str, list[MenuItem]]:
    rows = svc.personal.items(tuple(kinds) if kinds else None)
    title = "🏠 *אישי" + (f" · {KIND_HE[kinds[0]]}" if kinds and len(kinds) == 1 else "") + "*"
    if not rows:
        return title + "\nאין כרגע משהו פתוח. 🌿", []
    lines, items = [title], []
    for r in rows[:15]:
        items.append(MenuItem(short(r["text"], 24), "pitem", {"item_id": r["id"]}))
        when = f" · {fmt_when(r['due_at'], svc.tz)}" if r["due_at"] else ""
        lines.append(f"{len(items)}. {KIND_ICON[r['kind']]} {short(r['text'], 60)}{when}")
    shop = svc.personal.shop_list()
    if shop and not kinds:
        lines.append(f"\n🛒 ברשימת הקניות: {len(shop)} פריטים - *רשימת קניות*")
    lines.append("השיבי מספר לפרטים")
    return "\n".join(lines), items


def pitem_view(svc: AgentService, iid: int) -> tuple[str, list[MenuItem]]:
    p = svc.personal.get(iid)
    if not p:
        return "הפריט לא נמצא.", []
    lines = [f"{KIND_ICON[p['kind']]} *{KIND_HE[p['kind']]}* · {svc.store.chat_name(p['chat_jid'])}",
             *([f"📅 {fmt_when(p['due_at'], svc.tz)}"] if p["due_at"] else []), f"\"{short(p['quote'], 300)}\"", ""]
    items = [MenuItem("✅ סגור / בוצע", "pitem_done", {"item_id": iid}),
             MenuItem("💬 הצג את השיחה", "show_chat", {"chat_jid": p["chat_jid"]})]
    return "\n".join(_numbered(lines, items)), items


def render_view(svc: AgentService, spec: dict) -> tuple[str, list[MenuItem]]:
    v = spec["view"]
    if v == "shopping":
        return shopping_view(svc)
    if v == "pitem":
        return pitem_view(svc, int(spec["item_id"]))
    return life_view(svc, spec.get("kinds"))


def _shop_text(arg: str, raw: str) -> str:
    """A list typed on several lines ("רשימת קניות:\nחלב\nביצים") keeps one item per line; the parser joins them."""
    lines = [ln.strip() for ln in raw.strip().splitlines() if ln.strip()]
    if len(lines) < 2:
        return arg
    from .nlu import parse

    head = parse(lines[0])
    first = head.args.get("arg", "") if head.name == "shop_add" else ""
    return "\n".join([first, *lines[1:]])


def intent(r: Router, n: str, a: dict, st, res, inb) -> None:
    from .router import Reply

    svc = r.svc
    p = svc.personal
    if n == "evening_time":
        try:
            svc.settings.set("personal_evening_time", a["time"])
        except ValueError:
            return res.replies.append(Reply("השעה לא תקינה. למשל: *תזכורות ערב ב-20:30*"))
        return res.replies.append(Reply(f"🌙 תזכורות הערב (גן, ימי הולדת, תורים) יגיעו מעכשיו ב-{a['time']}."))
    if n == "shop_add":
        added = p.shop_add(_shop_text(a.get("arg", ""), getattr(inb, "text", "") or ""))
        if not added:
            return res.replies.append(Reply("🛒 זה כבר ברשימה."))
        total = len(p.shop_list())
        return res.replies.append(Reply(f"🛒 הוספתי: {', '.join(added)} · ברשימה {total} פריטים · *רשימת קניות*"))
    if n == "shop_done":
        done = p.shop_done(a.get("arg", ""))
        left = len(p.shop_list())
        if not done:
            return res.replies.append(Reply("לא מצאתי את זה ברשימה. *רשימת קניות* לרשימה."))
        return res.replies.append(Reply(f"✔️ סימנתי: {', '.join(done)} · נשארו {left}"))
    if n == "shop_clear":
        cnt = p.shop_clear(all_items=True)
        return res.replies.append(Reply(f"🧹 הרשימה נוקתה ({cnt} פריטים)."))
    if n == "shop_list":
        return r.show(st, {"view": "shopping"}, res)
    if n == "life":
        kinds = LIFE_KINDS.get(a.get("word") or "")
        return r.show(st, {"view": "life", "kinds": list(kinds) if kinds else None}, res)
    return None


def action(r: Router, act: str, a: dict, st, res) -> None:
    from .router import Reply

    svc = r.svc
    if act == "shop_toggle":
        svc.personal.shop_toggle(a["shop_id"])
        return r.show(st, {"view": "shopping"}, res)
    if act == "shop_clear_done":
        svc.personal.shop_clear()
        return r.show(st, {"view": "shopping"}, res)
    if act == "pitem":
        return r.show(st, {"view": "pitem", "item_id": a["item_id"]}, res)
    if act == "pitem_done":
        svc.personal.set_status(a["item_id"], "done")
        return res.replies.append(Reply("✅ סגור."))
    return None


def digest_lines(svc: AgentService) -> list[str]:
    """For the morning digest: personal things for today and tomorrow, in their own section."""
    rows = svc.personal.items(until=now_ts() + 36 * 3600, include_past_days=0)
    return [f"{KIND_ICON[r['kind']]} {short(r['text'], 60)} · {fmt_when(r['due_at'], svc.tz)}" for r in rows[:5]]
