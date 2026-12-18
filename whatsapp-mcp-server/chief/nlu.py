"""Rule-based intent parsing for Hebrew / English owner commands.

Deterministic on purpose: everything that changes state (approvals, sends,
permissions, kill switch, task status) is recognised here, never by the AI
model. Free text that matches nothing goes to the "ask" intent, which the
agent answers (with the model if the owner enabled it, otherwise offline
search).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

ORDINALS = {
    "הראשון": 1, "הראשונה": 1, "ראשון": 1, "ראשונה": 1, "first": 1,
    "השני": 2, "השנייה": 2, "השניה": 2, "second": 2,
    "השלישי": 3, "השלישית": 3, "third": 3,
    "הרביעי": 4, "הרביעית": 4, "fourth": 4,
    "החמישי": 5, "החמישית": 5, "fifth": 5,
    "האחרון": -1, "האחרונה": -1, "last": -1,
}


@dataclass
class Intent:
    name: str
    args: dict = field(default_factory=dict)
    text: str = ""


def normalize(text: str, agent_prefix: str = "") -> str:
    t = (text or "").strip()
    if agent_prefix and t.startswith(agent_prefix):
        t = t[len(agent_prefix):].strip()
    t = t.replace("\u200f", "").replace("\u200e", "")
    t = re.sub(r"\s+", " ", t)
    return t


def _strip_punct(t: str) -> str:
    return t.strip().rstrip("?!.,׃:").strip()


def _ordinal(t: str) -> int | None:
    m = re.search(r"(?:#|מספר\s*|number\s*)(\d{1,2})\b", t)
    if m:
        return int(m.group(1))
    for w, n in ORDINALS.items():
        if re.search(rf"(?<![\u0590-\u05FF\w]){w}(?![\u0590-\u05FF\w])", t):
            return n
    m = re.search(r"(?<![\d:/.])(\d{1,2})(?![\d:/.])\s*$", t)
    if m:
        return int(m.group(1))
    return None


def _days_arg(t: str) -> int | None:
    if re.search(r"יומיים", t):
        return 2
    if re.search(r"שבועיים", t):
        return 14
    if re.search(r"שבוע|week", t):
        return 7
    m = re.search(r"(\d+)\s*(?:ימים|יום|days?)", t)
    if m:
        return int(m.group(1))
    if re.search(r"(?:מ|than\s)יום|day", t):
        return 1
    return None


RULES: list[tuple[str, re.Pattern]] = []


def rule(name: str, pattern: str):
    RULES.append((name, re.compile(pattern, re.I)))


# --- exact control words first ----------------------------------------------------
# a greeting gets a greeting and the few things that matter now - not the whole control center
rule("greet", r"^(?:היי+|הי|שלום|hi|hello|hey|אהלן|הלו|בוקר טוב|בוקר אור|צהריים טובים|ערב טוב|לילה טוב|מה קורה|מה נשמע|"
     r"מה העניינים|מה איתך|מה שלומך)(?:\s+(?:לך|סוכן|סוכנת|עוזר|עוזרת))?(?:\s*[^\w\s\u0590-\u05FF]+)?$")
rule("menu", r"^(?:דשבורד|דאשבורד|תפריט|תפריט ראשי|מה המצב|מה המצב שלי|תמונת מצב|/ai|ai|מרכז שליטה|בית|home|menu|dashboard|/start|start)$")
rule("help", r"^(?:עזרה|help|/help|\?|מה אתה יודע לעשות|מה את יודעת לעשות|איך משתמשים|איך זה עובד)$")
rule("help_full", r"^(?:כל הפקודות|עזרה מלאה|רשימת (?:ה)?פקודות|פקודות|commands)$")
# "מה יש לי היום?" / "מה הלו"ז מחר" / "מה צריך לעשות היום" - one day, not a search for the word "יום"
rule("today", r"^(?:מה\s+)?(?:יש\s+(?:לי\s+)?(?:לעשות\s+)?|עומד\s+(?:לי\s+)?|מחכה\s+לי\s+|צריך\s+(?:לעשות\s+)?|"
     r"אני\s+צריכה\s+(?:לעשות\s+)?|(?:על\s+|ב)?ה?לו[\"״']?ז\s+(?:שלי\s+)?(?:של\s+)?|ה?תוכנית\s+(?:שלי\s+)?(?:של\s+)?|"
     r"בתוכנית\s+)(?:ל|ב)?(היום|מחר|מחרתיים)$")
# "מה עם דניאל?" / "מה חדש אצל נועה" - that person (or project), not a word search
rule("about", r"^מה\s+(?:חדש\s+|קורה\s+|המצב\s+|נשמע\s+|הסטטוס\s+|העניינים\s+)?(?:עם|אצל|מול)\s+(.+)$")
rule("kill", r"^(?:עצור הכל|עצור הכול|מצב חירום|חירום|stop all|kill|panic|/panic)$")
rule("cancel", r"^(?:בטל|ביטול|cancel|לא לשלוח|אל תשלח|תבטל)$")
rule("more", r"^(?:עוד|הצג עוד|תראה עוד|more|next|הבא|הבאים)$")
rule("back", r"^(?:חזור|חזרה|back|0)$")
rule("details", r"^(?:תפרט|פרט|פרטים|details|הרחב|תרחיב|למה)$")
rule("continue", r"^(?:תמשיך|המשך|continue|go on)$")
rule("yes", r"^(?:כן|yes|y|אוקי|אוקיי|בטח|נכון|יאללה|סבבה|כן בבקשה)$")
rule("no", r"^(?:לא|no|n|לא תודה)$")
rule("multi_select", r"^(\d{1,2}(?:\s*[,،\s]\s*\d{1,2})+|\d{1,2}(?=\s+(?:קריאה|ושליחה|שליחה)))\s*(קריאה ושליחה|ושליחה|שליחה|קריאה בלבד|קריאה)?$")
rule("select", r"^(\d{1,2})$")
rule("approve", r"^(?:אשר|אישור|מאשר|מאשרת|approve|ok)(?:\s+(?:שליחה|send))?\s*[:\-]?\s*(\d{4,8})$")
rule("status", r"^(?:סטטוס|מצב|status|חיבור|מצב חיבור|בדיקה)$")
rule("catchup", r"^(?:יישור קו|ישור קו|יישור|ייבוא צ'?אטים|ייבא צ'?אטים|טען (?:את )?כל הצ'?אטים|כל הצ'?אטים|catch ?up setup|import chats)$")
rule("permissions", r"^(?:הרשאות|permissions|ניהול הרשאות|צ'?אטים חדשים|ממתינים להרשאה|chats)$")
rule("settings", r"^(?:הגדרות|settings|העדפות)$")
rule("elevate", r"^(?:התחבר|אימות|הזדהות|login|unlock|pin)$")
rule("pin", r"^(?:קוד|pin|סיסמה)\s*[:\-]?\s*(\d{4,12})$")
rule("usage", r"^(?:עלויות|עלות|שימוש|usage|cost|costs)$")
rule("what_read", r"(?:מה (?:ה)?סוכן קרא|מה קראת|what did you read)")
rule("audit", r"^(?:יומן|לוג|audit|יומן ביקורת)$")

# --- settings ------------------------------------------------------------------------
rule("digest_time", r"^(?:שעת|זמן)\s+(?:ה)?סיכום(?:\s+(?:ה)?יומי)?\s*(?:ל|ב|:)?\s*-?\s*(\d{1,2}(?::\d{2})?)$|(?:סיכום|דוח|דו\"ח)\s*(?:ה)?(?:יומי|בוקר)?\s*(?:ב|ל|בשעה)\s*-?\s*(\d{1,2}(?::\d{2})?)|(?:שנה|קבע|תזיז|העבר)\s+(?:את\s+)?(?:שעת\s+)?(?:ה)?סיכום\s+(?:ה)?(?:יומי\s+)?(?:ל|ב)\s*-?\s*(?:שעה\s+)?(\d{1,2}(?::\d{2})?)")
rule("weekly_toggle", r"^(?:בטל|כבה|הפסק|הפעל|הדלק)\s+(?:את\s+)?(?:ה)?סיכום\s+(?:ה)?שבועי$")
rule("digest_toggle", r"^(?:בטל|כבה|הפסק|הפעל|הדלק)\s+(?:את\s+)?(?:ה)?סיכום(?:\s+(?:ה)?(?:יומי|בוקר))?$")
rule("digest_days", r"סיכום\s+(?:רק\s+)?(?:ב)?(?:ימי חול|ימי עבודה|כל יום|כל השבוע|בלי שישי(?: ו?שבת)?)")
rule("quiet_hours", r"(?:שעות שקט|אל תפריע|quiet hours)\s*(?:מ|בין|from)?\s*-?\s*(\d{1,2}(?::\d{2})?)\s*(?:עד|-|ל|and|to)\s*-?\s*(\d{1,2}(?::\d{2})?)")
rule("short_mode", r"^(?:(כבה|בטל|הפסק)\s+)?(?:מצב קצר|תשובות קצרות|short mode|קצר יותר)(?:\s+(on|off|פעיל|כבוי))?$")
rule("notifications_toggle", r"^(?:(כבה|בטל|השתק|הפעל|הדלק)\s+(?:את\s+)?(?:ה)?התראות|notifications\s+(on|off))$")
rule("retention", r"(?:שמור|שמירת)\s+(?:הודעות\s+)?(?:ל|למשך\s+)?(30|60|90|הכל|הכול|all)\s*(?:יום|ימים|days)?|מחק\s+הודעות\s+(?:ישנות\s+)?מ(?:עבר\s+ל)?-?\s*(30|60|90)\s*(?:יום|ימים)")
rule("ai_consent", r"^(?:(הפעל|אשר|אפשר|כבה|בטל|השבת)\s+(?:את\s+)?(?:ה)?(?:ai|AI|בינה מלאכותית|claude|קלוד|ספק (?:ה)?ai|מודל))$")
# SND (the owner's studio app, chief/snd.py)
SND = r"(?:snd|אס אן די|אס.אנ.די)"
rule("snd_connect", r"^(?:חבר|חברי|הפעל|הפעילי|התחבר ל|תחבר)\s*(?:את\s+)?(?:ה)?-?" + SND + r"(?:\s+(\S+@\S+))?$")
rule("snd_disconnect", r"^(?:נתק|נתקי|כבה|כבי|הפסק)\s+(?:את\s+)?(?:ה)?(?:חיבור\s+(?:ל|ה)?-?)?" + SND + r"$")
rule("snd_status", r"^(?:בדוק|בדקי|סטטוס|מצב)\s+(?:ה)?(?:חיבור\s+(?:ל|ה)?-?)?" + SND + r"$")
rule("snd_view", r"^(?:" + SND + r"(?:\s+היום)?|מה\s+(?:יש|מחכה)\s+(?:לי\s+)?ב-?" + SND + r"(?:\s+היום)?|משימות\s+(?:ב|מ)-?" + SND + r")$")
# projects and design work (chief/projects.py, chief/design.py)
PRJ = r"(?:ה)?(?:פרויקט|פרוייקט)"
rule("project_new", r"^(?:פרויקט חדש|פתחי פרויקט|פתח פרויקט|צרי פרויקט|צור פרויקט|הוסיפי פרויקט|הוסף פרויקט)\s*[:\-]?\s*(.+)$")
rule("project_link", r"^(?:שייכי|שייך|קשרי|קשר|צרפי|צרף)\s+(?:את\s+)?(?:ה(?:צ'?אט|קבוצה)\s+(?:של\s+|עם\s+)?)?(.+?)\s+(?:ל|אל\s+)" + PRJ + r"\s+(.+)$")
rule("project_rounds", r"^(?:סבבים|סבבי תיקונים|מספר סבבים)\s+(?:ב|ל)?(?:" + PRJ + r"\s+)?(.+?)\s*[:=\-]?\s*(\d{1,2})$|^בחוזה\s+(?:של|עם)\s+(.+?)\s+(?:סוכמו|יש|נקבעו)\s+(\d{1,2})\s+סבבים$")
rule("projects", r"^(?:פרויקטים|פרוייקטים|הפרויקטים|הפרויקטים שלי|רשימת (?:ה)?פרויקטים|projects)$")
rule("autocad", r"^(?:רשימה ל|רשימת |רשימה ל-)?(?:אוטוקאד|אוטו קאד|autocad|קאד)(?:\s+(?:של\s+|ל|ב|לפרויקט\s+|בפרויקט\s+)?(.*))?$|^מה (?:לתקן|לשנות|לעדכן) ב(?:אוטוקאד|תוכניות)(?:\s+(?:של\s+|ב|בפרויקט\s+)(.+))?$")
rule("changes", r"^(?:שינויים|בקשות שינוי|שינויים בתכנון|שינויים פתוחים)(?:\s+(?:של\s+|ב|בפרויקט\s+|לפרויקט\s+)?(.*))?$")
rule("decisions", r"^(?:החלטות|בחירות|החלטות ובחירות)(?:\s+(?:של\s+|ב|בפרויקט\s+)?(.*))?$|^מה (?:הוחלט|החלטנו|בחרנו|סוכם|סיכמנו)\s+(?:על|לגבי|ל|ב)\s*(.+)$")
rule("project_card", r"^(?:פרויקט|פרוייקט|תיק פרויקט|תיק|כרטיס פרויקט)\s+(.+)$|^מה (?:נשאר|עוד נשאר|פתוח)\s+(?:לי\s+)?(?:לסגור\s+)?(?:ב|ל)(?:" + PRJ + r"\s+)?(.+)$|^מה (?:המצב|הסטטוס)\s+(?:ב|של|עם)\s*(?:" + PRJ + r"\s+)?(.+)$")
rule("meeting_summary", r"^(?:סיכום\s+(?:ה)?פגישה|סיכום\s+מהפגישה|סיכמנו\s+בפגישה|מה\s+סגרנו\s+בפגישה)(?:[\s:,\-]+(.*))?$")
rule("meeting_prep", r"^(?:הכנה\s+לפגישה|הכיני\s+אותי\s+לפגישה|תכיני\s+אותי\s+לפגישה|תכין\s+אותי\s+לפגישה|"
                     r"מה\s+(?:צריך|חשוב)\s+לפגישה)(?:\s+(?:עם\s+|של\s+|בפרויקט\s+|לפרויקט\s+|ב|ל)?(.+))?$")
rule("meetings_upcoming", r"^(?:פגישות קרובות|הפגישות הקרובות|הפגישות שלי|פגישות השבוע|פגישות מחר)$")
rule("project_docs", r"^(מסמכים|קבצים|תוכניות|תכניות|הדמיות|חוזים|מפרטים|חשבוניות)\s+(?:של|בפרויקט|לפרויקט|ב|מ)\s*-?\s*(.+)$"
                     r"|^(?:הגרסה האחרונה של|גרסה אחרונה של|הגרסה העדכנית של|הגרסה האחרונה ל)\s+(?:ה)?"
                     r"(תוכנית|תכנית|תוכניות|תכניות|הדמיה|הדמיות|חוזה|מפרט)?\s*(.+)$")
rule("knowledge", r"^(?:מה\s+(?:ידוע|יש)\s+(?:לי\s+|לנו\s+)?(?:על|לגבי)|חפשי?\s+בידע|ידע\s+על|"
                  r"כל\s+מה\s+שיש\s+(?:לי\s+)?על)\s+(.+)$")
rule("finance_quotes", r"^(?:הצעות מחיר|הצעות)\s+(?:של|בפרויקט|לפרויקט|עבור|ב|ל)\s*-?\s*(.+)$")
rule("compare_quotes", r"^(?:השווי|תשווי|השווה|תשווה|השוואת|השוואה בין|השוואה של)\s+(?:בין\s+)?(?:את\s+)?(?:ה)?הצעות"
                       r"(?:\s+(?:ה)?מחיר)?(?:\s+(?:של|על|עבור|ל|ב|מ)?\s*-?\s*(.+))?$")
rule("finance", r"^(?:כספים|כסף|תשלומים|מה צריך לשלם|מה לשלם|מי חייב לי|מה חייבים לי|לגבות|הזמנות|אספקות|"
                r"הצעות שהתקבלו)(?:\s+(?:של|בפרויקט|לפרויקט|ב|ל)\s*-?\s*(.+))?$")
rule("leads", r"^(?:לידים|פניות|פניות חדשות|לקוחות חדשים|לקוחות פוטנציאליים|leads)$")
rule("review", r"^(?:סקירה שבועית|סקירה עסקית|סיכום עסקי|סיכום שבוע עסקי|סקירת שבוע|סיכום חמישי)$")
rule("week_plan", r"^(?:תכנון שבוע|תכנון השבוע|תכנון לשבוע|תכנון שבועי|מה יש לי השבוע|מה יש השבוע|השבוע שלי)$")
rule("review_toggle", r"^(הפעל|הפעילי|הדלק|בטל|בטלי|כבה|כבי)\s+(?:את\s+)?(?:ה)?סקירה(?:\s+(?:ה)?(?:שבועית|עסקית))?$")

# --- personal life: the shopping list, kindergarten, packages, appointments ------------------
SHOP = r"(?:רשימת (?:ה)?קניות|(?:ה)?קניות|(?:ה)?רשימה)"
rule("shop_list", r"^(?:רשימת (?:ה)?קניות|מה צריך לקנות|מה לקנות|מה חסר בבית|קניות|shopping list)$")
rule("shop_clear", r"^(?:נקי|נקה|תנקי|תנקה|מחקי|מחק|תמחקי|אפסי|אפס)\s+(?:את\s+)?(?:רשימת (?:ה)?קניות|הקניות)$")
rule("shop_add", r"^(?:(?:תוסיפי|תוסיף|הוסיפי|הוסף|תכניסי|תכניס|רשמי|תרשמי|תרשום)\s+(?:ל|את\s+)?" + SHOP + r"\s*:?\s*(.+)"
                 r"|(?:רשימת (?:ה)?קניות|לרשימת (?:ה)?קניות|לקניות|לקנות|קניות)\s*:\s*(.+)"
                 r"|(?:צריך לקנות|צריכה לקנות|צריכים לקנות|חסר לנו|חסר בבית|נגמר לנו|נגמרו לנו|נגמרה לנו)\s+(.+))$")
rule("evening_time", r"^(?:תזכורות|תזכורת) (?:ה)?ערב(?: האישיות| האישית)?\s+(?:ב-?|בשעה\s+)?(\d{1,2}(?::\d{2})?)$")
rule("shop_done", r"^(?:קניתי|קנינו|כבר קניתי|קנוי)\s*:?\s+(.+)$")
rule("life", r"^(חבילות|תורים|ימי הולדת|ימי הולדות|מה להביא לגן|מה צריך להביא לגן|מה להביא מחר|הגן|גן|בית ומשפחה|"
             r"תזכורות אישיות|לוח אישי)$")

# --- permissions ---------------------------------------------------------------------
rule("perm_read_send", r"^(?:אפשר|תן|הפעל)\s+(?:גם\s+)?(?:שליחה|לשלוח)\s+(?:ל|אל|בקבוצה|בצ'?אט)\s*-?\s*(.+)$")
rule("perm_read", r"^(?:אפשר|תן|הוסף|פתח)\s+(?:גישה|קריאה|הרשאה|הרשאת קריאה)\s+(?:ל|אל|לצ'?אט|לקבוצה|לקבוצת)\s*-?\s*(.+)$")
rule("perm_hide", r"^(?:הסתר|תסתיר|הסתירי|חסום|תחסום|hide)\s+(?:את\s+)?(?:הצ'?אט\s+|הקבוצה\s+|קבוצת\s+)?(?:עם\s+|של\s+)?(.+)$")
rule("perm_never", r"^(?:אל תשמור|לא לשמור|מחק הכל של|מחק את כל המידע של|מחק את|never store)\s+(?:את\s+)?(?:הצ'?אט\s+|הקבוצה\s+)?(?:עם\s+|של\s+)?(.+)$")

# --- memory ------------------------------------------------------------------------------
rule("memory_show", r"^(?:מה אתה זוכר|מה אתה יודע עליי|זיכרון|memory|מה זכרת)")
rule("memory_forget", r"^(?:שכח|תשכח|מחק זיכרון|forget)\s*(.*)$")
rule("memory_remember", r"^(?:תזכור|זכור|תרשום לך|remember)\s+(?:ש|that\s+)?(.+)$")

# --- tasks ----------------------------------------------------------------------------------
rule("events", r"""^(?:אירועים|אירועים ללו["״']?ז|לו["״']?ז|יומן|פגישות|events|calendar|(?:תכניס|תכניסי|הכנס|להכניס)\s+(?:ל)?(?:לו["״']?ז|יומן|ליומן|לוח שנה|calendar)\s+אירועים)$""")
rule("new_event", r"""^(?:תכניס|תכניסי|תוסיף|תוסיפי|הוסף|הכנס|תקבע|תקבעי|קבע)\s+(?:ל|ב)?(?:לו["״']?ז|יומן|ליומן|לוח שנה|calendar)\s*[:\-]?\s*(.+)$""")
rule("new_invoice", r"^(?:(?:תזכיר לי\s+)?(?:להוציא|להפיק|תוציא|הוסף)\s+)?(?:חשבונית|קבלה)\s+(?:ל|עבור|אל)\s*-?\s*(.+)$")
rule("invoices", r"^(?:חשבוניות|חשבוניות להוצאה|הוצאת חשבוניות|להוציא חשבוניות|חשבוניות פתוחות|invoices)$")
rule("new_task", r"^(?:משימה חדשה|הוסף משימה|תוסיף משימה|צור משימה|new task|add task|todo)\s*[:\-]?\s*(.+)$")
rule("remind", r"^(?:תזכיר לי|תזכירי לי|תזכיר|הזכר לי|remind me)(?:\s+(.*))?$")
rule("snooze", r"^(?:דחה|תדחה|דחי|snooze|postpone)\s*(.*)$")
rule("task_done_ord", r"^(?:סמן|תסמן)\s+(?:את\s+)?(.{1,25}?)\s+(?:כבוצע|כבוצעה|כטופל|כטופלה|כגמור)$")
rule("task_done", r"^(?:סמן כבוצע|סמן כבוצעה|סמני כבוצע|בוצע|בוצעה|טופל|טיפלתי|סיימתי|done|✅|סגור|סגרתי|הושלם|הושלמה)(?:\s+(.*))?$")
rule("task_dismiss", r"^(?:לא רלוונטי|התעלם|dismiss|תתעלם|מחק משימה|אל תזכיר שוב|לא להזכיר)(?:\s+(.*))?$")
rule("chat_domain", r"^(?:סמן|סמני|הגדר|הגדירי|שייך|שייכי)\s+(?:את\s+)?(?:ה(?:צ'?אט|קבוצה)\s+(?:של\s+)?)?(.+?)\s+(?:כ-?|ל-?)\s*"
                   r"(אישי|אישית|עסקי|עסקית|ספק|ספקית|קבלן|נגר|חשמלאי|בעל מקצוע|לקוח|לקוחה|לקוחות|משפחה|גן)$")
rule("task_status", r"^(?:סמן|העבר|שנה)\s+(?:את\s+)?(.*?)\s*(?:כ|ל|ל-)\s*(בטיפול|מחכה ללקוח|מחכה לי|דורשת בירור|נדחתה|פתוחה)$")

# --- drafting / sending -----------------------------------------------------------------------
rule("edit", r"^(?:ערוך|עריכה|תערוך|edit|שנה ל|תקן ל)\s*[:\-]?\s*(.*)$")
rule("send_to", r"^(?:שלח|תשלח|תשלחי|send)\s+(?:הודעה\s+)?(?:ל|אל|to\s+)(?!י\b|י\s)([^:]+?)\s*:\s*(.+)$")
rule("draft_reply", r"^(?:נסח|תנסח|נסחי|תנסחי|כתוב|draft|reply)(?:\s+(?:תשובה|הודעה|reply))?(?:\s+(?:ל|אל|to\s+)\s*-?\s*(.+))?$")
rule("send_file", r"^(?:שלח|תשלח|תשלחי|תעביר|העבר|send)\s+(?:לי\s+)(?:את\s+)?(.+)$")
rule("show_chat", r"^(?:הצג|תראה|תראי|פתח|show)\s+(?:לי\s+)?(?:את\s+)?(?:ה)?(?:שיחה|צ'?אט|chat)(?:\s+(?:עם|של|with)\s+(.+))?$")

# --- views ---------------------------------------------------------------------------------------
rule("weekly", r"(?:סיכום שבועי|weekly|מה היה השבוע|סכם (?:לי )?את השבוע)")
rule("digest_today", r"^(?:סיכום|סיכום יומי|סיכום היום|סיכום בוקר|דוח|תקציר|catch ?up|daily|מה פספסתי|מה חדש|מה חדש היום|מה קרה היום|תעדכן אותי|עדכון)$")
rule("waiting", r"(?:מי מחכה|מחכים לי|מחכה לי|ממתינים לי|למי לא עניתי|לא עניתי|who'?s waiting|unanswered)")
rule("quotes", r"(?:הצעות מחיר|הצעת מחיר פתוחות|quotes)")
rule("commitments", r"(?:מה הבטחתי|הבטחות|התחייבויות|commitments|promised)")
rule("client_wait", r"(?:מחכה ל(?:ה)?לקוח|מחכים ללקוחות|ממתין ללקוח|ממתינה ללקוח|למי אני מחכה|למי אני ממתינה|"
                   r"ממתינה לאחרים|ממתינים לאחרים|מחכה לאחרים|מחכה לספקים|מחכה לקבלנים|waiting on client|waiting for others)")
rule("personal", r"^(?:אישי|אישיות|משימות אישיות|המשימות האישיות|רשימה אישית|החיים האישיים|personal)$")
rule("business", r"^(?:עסקי|משימות עסקיות|המשימות העסקיות|העסק|business)$")
rule("deadlines", r"(?:דדליי[ןנ]|דד ליי[ןנ]|deadlines?|תאריכי יעד|מועדים|מה צריך להגיש)")
rule("tasks", r"^(?:משימות|המשימות|המשימות שלי|tasks|todo|מה יש לי לעשות|מה פתוח|רשימת משימות)(.*)$")
rule("groups", r"(?:קבוצות|סיכום קבוצות|מה קורה בקבוצות|groups)$")
rule("documents", r"^(?:מסמכים|קבצים|documents|files|מסמכים חדשים|קבצים חדשים)(?:\s+(?:מ|של|from)\s*-?\s*(.+))?$")
rule("summarize_chat", r"^(?:סכם|תסכם|תסכמי|סיכום|summarize)\s+(?:לי\s+)?(?:את\s+)?(?:ה)?(?:שיחה|צ'?אט|קבוצה|קבוצת)?\s*(?:עם|של|ב|with)?\s*-?\s*(.+)$")
rule("search", r"^(?:חפש|חיפוש|תחפש|תחפשי|search|find|תמצא)\s*[:\-]?\s*(.+)$")
rule("activity", r"^(?:פעילות|activity|מי כתב לי|מי כתב היום)$")


# The owner writes in the feminine: the command word (only the first word, or the one after "אל" / "בבקשה" -
# never inside a message she dictates) is mapped to the form the rules know.
FEMININE = {
    "סמני": "סמן", "תסמני": "תסמן", "הציגי": "הצג", "תציגי": "תציג", "הראי": "הראה", "תראי": "תראה",
    "שלחי": "שלח", "תשלחי": "תשלח", "אשרי": "אשר", "תאשרי": "אשר", "הפעילי": "הפעל", "תפעילי": "הפעל",
    "כבי": "כבה", "תכבי": "כבה", "בטלי": "בטל", "תבטלי": "תבטל", "סכמי": "סכם", "תסכמי": "תסכם",
    "אפשרי": "אפשר", "תאפשרי": "אפשר", "שמרי": "שמור", "תשמרי": "שמור", "ערכי": "ערוך", "תערכי": "ערוך",
    "פרטי": "פרט", "תפרטי": "תפרט", "הרחיבי": "הרחב", "תרחיבי": "תרחיב", "עצרי": "עצור", "תעצרי": "עצור",
    "זכרי": "זכור", "תזכרי": "תזכור", "הסתירי": "הסתר", "תסתירי": "הסתר", "חפשי": "חפש", "תחפשי": "תחפש",
    "מצאי": "תמצא", "תמצאי": "תמצא", "חזרי": "חזור", "תחזרי": "חזור", "תמשיכי": "תמשיך", "המשיכי": "המשך",
    "נסחי": "נסח", "תנסחי": "תנסח", "דחי": "דחה", "תדחי": "דחה", "תזכירי": "תזכיר", "הזכירי": "תזכיר",
    "קבעי": "קבע", "תקבעי": "קבע", "הכניסי": "תכניס", "תכניסי": "תכניס", "פתחי": "פתח", "תפתחי": "פתח",
    "תני": "תן", "שייכי": "שייך", "תשייכי": "שייך", "בדקי": "בדוק", "תבדקי": "בדוק", "נתקי": "נתק",
    "תנתקי": "נתק", "חברי": "חבר", "תחברי": "חבר", "הוסיפי": "הוסף", "תוסיפי": "תוסיף", "מחקי": "מחק",
    "תמחקי": "מחק", "כתבי": "כתוב", "תכתבי": "תכתוב", "צרי": "צור", "תיצרי": "צור", "השווי": "השווה",
    "תשווי": "תשווה", "רשמי": "רשום", "תרשמי": "רשום", "סגרי": "סגור", "תסגרי": "סגור",
}


def masculine_command(t: str) -> str:
    words = t.split(" ")
    i = 1 if len(words) > 1 and words[0] in ("אל", "בבקשה", "רק") else 0
    if i < len(words):
        w = words[i].rstrip(":")
        if w in FEMININE:
            words[i] = FEMININE[w] + words[i][len(w):]
    return " ".join(words)


def parse(text: str, agent_prefix: str = "") -> Intent:
    raw = masculine_command(normalize(text, agent_prefix))
    t = _strip_punct(raw) if not raw.endswith("?") or len(raw) <= 2 else raw.rstrip("?").strip()
    if raw == "?":
        t = "?"
    for name, rx in RULES:
        m = rx.search(t)
        if not m:
            continue
        groups = [g for g in m.groups()] if m.groups() else []
        args: dict = {}
        if name == "select":
            args["n"] = int(groups[0])
        elif name == "multi_select":
            args["ns"] = list(dict.fromkeys(int(x) for x in re.findall(r"\d{1,2}", groups[0])))
            if len(groups) > 1 and groups[1]:
                args["policy"] = "read_send" if "שליחה" in groups[1] else "read_only"
        elif name == "approve":
            args["code"] = groups[0]
        elif name == "pin":
            args["pin"] = groups[0]
        elif name == "digest_time":
            args["time"] = next(g for g in groups if g)
        elif name in ("digest_toggle", "weekly_toggle"):
            args["on"] = bool(re.match(r"^(?:הפעל|הדלק)", t))
        elif name == "digest_days":
            if re.search(r"חול|עבודה|בלי שישי", t):
                args["days"] = [0, 1, 2, 3, 4]
            else:
                args["days"] = [0, 1, 2, 3, 4, 5, 6]
        elif name == "quiet_hours":
            args["start"], args["end"] = groups[0], groups[1]
        elif name == "short_mode":
            args["on"] = not (groups[0] or (groups[1] or "").lower() in ("off", "כבוי"))
        elif name == "notifications_toggle":
            word = (groups[0] or groups[1] or "").lower()
            args["on"] = word in ("הפעל", "הדלק", "on")
        elif name == "retention":
            v = groups[0] or groups[1]
            args["days"] = 0 if v in ("הכל", "הכול", "all") else int(v)
        elif name == "ai_consent":
            args["on"] = groups[0] in ("הפעל", "אשר", "אפשר")
        elif name in ("project_new", "project_card", "autocad", "changes"):
            args["arg"] = _strip_punct(next((g for g in groups if g), "") or "")
        elif name == "project_link":
            args["arg"], args["arg2"] = groups[0].strip(), _strip_punct(groups[1])
        elif name == "project_rounds":
            args["arg"] = _strip_punct(groups[0] or groups[2] or "")
            args["n"] = int(groups[1] or groups[3])
        elif name == "evening_time":
            args["time"] = groups[0] if ":" in groups[0] else f"{groups[0]}:00"
        elif name == "life":
            args["word"] = groups[0]
        elif name == "review_toggle":
            args["on"] = groups[0] in ("הפעל", "הפעילי", "הדלק")
        elif name in ("meeting_summary", "meeting_prep", "knowledge", "finance", "finance_quotes", "compare_quotes",
                      "shop_add", "shop_done"):
            args["arg"] = _strip_punct(next((g for g in groups if g), "") or "")
        elif name == "project_docs":
            if groups[1]:
                args["kind"], args["arg"], args["latest"] = groups[0], _strip_punct(groups[1]), False
            else:
                args["kind"] = {"תוכנית": "תוכניות", "תכנית": "תוכניות", "תכניות": "תוכניות", "הדמיה": "הדמיות",
                                "חוזה": "חוזים", "מפרט": "מפרטים"}.get(groups[2] or "", groups[2] or "")
                args["arg"], args["latest"] = _strip_punct(groups[3] or ""), True
        elif name == "decisions":
            args["arg"] = _strip_punct(groups[0] or "")
            args["q"] = _strip_punct(groups[1] or "")
        elif name == "today":
            args["day"] = groups[0]
        elif name == "about":
            args["arg"] = _strip_punct(groups[0])
        elif name == "snd_connect":
            args["email"] = (groups[0] or "").strip().lower() if groups else ""
        elif name in ("perm_read_send", "perm_read", "perm_hide", "perm_never"):
            args["name"] = _strip_punct(groups[0])
        elif name in ("memory_forget", "memory_remember", "new_task", "new_invoice", "new_event", "remind", "snooze", "edit", "documents",
                      "summarize_chat", "search", "show_chat", "draft_reply", "send_file"):
            args["arg"] = (groups[0] or "").strip() if groups else ""
        elif name == "task_done_ord":  # "סמני את השני כבוצע" / "סמן את 3 כבוצע"
            name = "task_done"
            args["arg"] = groups[0].strip()
            args["n"] = _ordinal(groups[0]) or _ordinal("#" + groups[0].strip())
        elif name in ("task_done", "task_dismiss"):
            arg = (groups[0] or "").strip() if groups else ""
            args["arg"] = arg
            args["n"] = _ordinal(arg) if arg else None
        elif name == "task_status":
            args["arg"] = groups[0].strip()
            args["n"] = _ordinal(groups[0]) if groups[0] else None
            args["status_he"] = groups[1]
        elif name == "send_to":
            args["name"], args["text"] = groups[0].strip(), groups[1].strip()
        elif name == "chat_domain":
            args["arg"], args["arg2"] = groups[0].strip(), groups[1]
        elif name == "waiting":
            args["days"] = _days_arg(t) if re.search(r"יותר|מעל|more than|longer", t) else None
        elif name == "tasks":
            rest = (groups[0] or "").strip()
            args["urgent"] = bool(re.search(r"דחו|urgent", rest))
            args["week"] = bool(re.search(r"שבוע|week", rest))
            args["today"] = bool(re.search(r"היום|today", rest))
        return Intent(name, args, raw)
    # bare ordinal reference ("את השני", "השלישי")
    n = _ordinal(t) if len(t) <= 14 else None
    if n is not None and not re.search(r"\d{3,}", t):
        return Intent("select", {"n": n}, raw)
    if re.match(r"^(?:\d+\s*)?(?:שעה|שעתיים|מחר|בעוד|tomorrow|in \d)", t):
        return Intent("snooze", {"arg": t}, raw)
    return Intent("ask", {"q": raw}, raw)
