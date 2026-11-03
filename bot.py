"""Telegram quiz bot for the Databricks Certified Data Engineer Professional exam.

Runs inside GitHub Actions and stores NOTHING about users:

  python bot.py run 340 - long-lived worker for N minutes (replies within seconds)
  python bot.py poll    - answer everything people sent since the last run, then exit
  python bot.py daily   - send today's question to every chat id listed in TG_CHAT_ID
  python bot.py check   - validate the question files

Behaviour
  /start              -> greeting + question 1
  /question           -> today's question
  /en                 -> today's question in English
  /help               -> what the commands and buttons do
  "answer" button     -> correct option + explanation, then a "next question" button
  "next" button       -> the question after the one it was pressed under (the id travels
                         inside the button, so no per-user progress is needed)
  language button     -> rewrites the same message in English / Russian. The language
                         travels inside the button data too ("ans_en:<id>"), so the bot
                         still stores nothing about anyone.

Telegram itself remembers which updates the bot has already fetched (getUpdates with
offset confirms them), so there is no local state at all.

Environment
  TG_BOT_SECRET  bot token from @BotFather (required)
  TG_CHAT_ID     comma-separated chat ids that get the daily question (daily mode)
  SCHEDULE       the cron string that started the run (daily mode, set by the workflow)
"""

import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).parent
QUESTIONS_DIR = ROOT / "questions"
TZ = ZoneInfo("Europe/Belgrade")
DAILY_HOUR = 10
FIRST_DAY = dt.date(2026, 11, 1)  # the day question 1 is the daily question
TG_LIMIT = 4096

TOKEN = os.environ.get("TG_BOT_SECRET", "").strip()
API = f"https://api.telegram.org/bot{TOKEN}"

UI = {
    "ru": {
        "question": "Вопрос",
        "correct": "Правильный ответ",
        "sources": "Источники",
        "btn_answer": "✅ Правильный ответ и почему",
        "btn_next": "➡️ Ещё вопрос",
        "btn_lang": "🇬🇧 English",
        "empty": "Вопросов пока нет — загляни позже.",
        "not_found": "Этот вопрос больше не найден.",
        "hint": "Нажми /question, чтобы получить вопрос дня, или /help — что умеет бот.",
        "help": "<b>Как пользоваться ботом</b>\n\n"
                "<b>Команды</b> (они же в меню слева от поля ввода):\n"
                "/question — вопрос дня\n"
                "/en — вопрос дня на английском\n"
                "/start — начать с первого вопроса\n"
                "/help — эта справка\n\n"
                "<b>Кнопки под сообщениями</b>:\n"
                "✅ <b>Правильный ответ и почему</b> — ответ, объяснение со ссылками на "
                "docs.databricks.com и цель из экзаменационного гайда\n"
                "➡️ <b>Ещё вопрос</b> — следующий вопрос по порядку\n"
                "🇬🇧 <b>English</b> / 🇷🇺 <b>Русский</b> — переписать это же сообщение на "
                "другом языке; следующие вопросы придут на выбранном языке\n\n"
                "Каждый день в 10:00 по Белграду приходит вопрос дня. "
                "Бот не хранит никаких данных о пользователях.",
        "commands": [("question", "Вопрос дня"), ("en", "Вопрос дня на английском"),
                     ("start", "Начать с первого вопроса"), ("help", "Команды и кнопки")],
        "greeting": "Привет! Я задаю вопросы для подготовки к экзамену "
                    "<b>Databricks Certified Data Engineer Professional</b>.\n\n"
                    "Под каждым вопросом — кнопка с правильным ответом и объяснением, "
                    "а после неё — «Ещё вопрос». Кнопка «🇬🇧 English» переводит сообщение "
                    "на английский. /question — вопрос дня, /en — вопрос дня на английском, "
                    "/help — все команды и кнопки."
                    "\n\nНачнём 👇",
    },
    "en": {
        "question": "Question",
        "correct": "Correct answer",
        "sources": "Sources",
        "btn_answer": "✅ Correct answer and why",
        "btn_next": "➡️ Next question",
        "btn_lang": "🇷🇺 Русский",
        "empty": "No questions yet — check back later.",
        "not_found": "This question no longer exists.",
        "hint": "Send /en to get today's question, or /help to see what the bot can do.",
        "help": "<b>How to use the bot</b>\n\n"
                "<b>Commands</b> (also in the menu next to the input field):\n"
                "/en — today's question in English\n"
                "/question — today's question in Russian\n"
                "/start — start from the first question\n"
                "/help — this help\n\n"
                "<b>Buttons under messages</b>:\n"
                "✅ <b>Correct answer and why</b> — the answer, an explanation with links to "
                "docs.databricks.com and the exam guide objective\n"
                "➡️ <b>Next question</b> — the next question in order\n"
                "🇷🇺 <b>Русский</b> / 🇬🇧 <b>English</b> — rewrite this message in the other "
                "language; next questions come in the chosen language\n\n"
                "A question of the day arrives daily at 10:00 Belgrade time. "
                "The bot stores no data about users.",
        "commands": [("en", "Today's question in English"), ("question", "Today's question in Russian"),
                     ("start", "Start from the first question"), ("help", "Commands and buttons")],
        "greeting": "Hi! I ask practice questions for the "
                    "<b>Databricks Certified Data Engineer Professional</b> exam.\n\n"
                    "Under each question there is a button with the correct answer and an "
                    "explanation, then «Next question». The «🇷🇺 Русский» button switches the "
                    "message to Russian. /en — today's question, /question — in Russian, "
                    "/help — all commands and buttons."
                    "\n\nLet's go 👇",
    },
}
LANGS = tuple(UI)


def other(lang):
    return "ru" if lang == "en" else "en"


def cb_data(kind, lang, qid):
    """Callback data carries everything the bot needs: action, language, question id."""
    return f"{kind}{'_en' if lang == 'en' else ''}:{qid}"


# ---------------------------------------------------------------- Telegram API
class TelegramError(Exception):
    pass


def tg(method, http_timeout=30, **params):
    data = urllib.parse.urlencode(
        {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in params.items()}
    ).encode()
    try:
        with urllib.request.urlopen(f"{API}/{method}", data=data, timeout=http_timeout) as resp:
            body = json.load(resp)
    except urllib.error.HTTPError as exc:
        body = json.load(exc)
    if not body.get("ok"):
        raise TelegramError(f"{method}: {body.get('error_code')} {body.get('description')}")
    return body["result"]


def keyboard(*buttons):
    return {"inline_keyboard": [[{"text": text, "callback_data": data}] for text, data in buttons]}


def question_keyboard(qid, lang):
    return keyboard((UI[lang]["btn_answer"], cb_data("ans", lang, qid)),
                    (UI[lang]["btn_lang"], cb_data("q", other(lang), qid)))


def answer_keyboard(qid, lang):
    return keyboard((UI[lang]["btn_next"], cb_data("next", lang, qid)),
                    (UI[lang]["btn_lang"], cb_data("a", other(lang), qid)))


def send(chat_id, text, **params):
    try:
        tg("sendMessage", chat_id=chat_id, text=text, parse_mode="HTML",
           disable_web_page_preview=True, **params)
    except TelegramError as exc:
        print(f"a send failed: {exc}")


def edit(chat_id, message_id, text, reply_markup):
    """Rewrite a message in place (used by the language button); send anew if that fails."""
    try:
        tg("editMessageText", chat_id=chat_id, message_id=message_id, text=text,
           parse_mode="HTML", disable_web_page_preview=True, reply_markup=reply_markup)
    except TelegramError as exc:
        if "not modified" not in str(exc):
            print(f"an edit failed: {exc}")
            send(chat_id, text, reply_markup=reply_markup)


def help_keyboard(lang):
    return keyboard((UI[lang]["btn_lang"], cb_data("h", other(lang), "")))


def register_commands():
    """Show the commands in Telegram's menu: Russian by default, English for English clients."""
    try:
        for lang, language_code in (("ru", None), ("en", "en")):
            commands = [{"command": c, "description": d} for c, d in UI[lang]["commands"]]
            extra = {"language_code": language_code} if language_code else {}
            tg("setMyCommands", commands=commands, **extra)
        tg("setChatMenuButton", menu_button={"type": "commands"})
    except TelegramError as exc:
        print(f"registering commands failed: {exc}")


def drop_buttons(chat_id, message_id):
    try:
        tg("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
           reply_markup={"inline_keyboard": []})
    except TelegramError:
        pass


# ---------------------------------------------------------------- questions
def load_questions():
    questions = []
    for path in sorted(QUESTIONS_DIR.glob("*.json")):
        q = json.loads(path.read_text(encoding="utf-8"))
        q.setdefault("id", path.stem)
        questions.append(q)
    return questions


def esc(text):
    return html.escape(text, quote=False)


def field(q, name, lang):
    """The English version of a field if asked for and present, else the Russian one."""
    if lang == "en" and q.get(f"{name}_en"):
        return q[f"{name}_en"]
    return q.get(name, "")


def render_question(q, number, total, lang="ru"):
    lines = [f"<b>{UI[lang]['question']} {number}/{total}</b> · {esc(field(q, 'topic', lang))}",
             "", esc(field(q, "question", lang)), ""]
    for letter, option in zip("ABCDEFG", field(q, "options", lang)):
        lines.append(f"<b>{letter})</b> {esc(option)}")
    return "\n".join(lines)[:TG_LIMIT]


def render_answer(q, lang="ru"):
    letter = q["correct"]
    option = field(q, "options", lang)["ABCDEFG".index(letter)]
    lines = [f"<b>{UI[lang]['correct']}: {letter})</b> {esc(option)}", "",
             esc(field(q, "explanation", lang))]
    if q.get("sources"):
        lines += ["", f"<b>{UI[lang]['sources']}:</b>", *map(esc, q["sources"])]
    return "\n".join(lines)[:TG_LIMIT]


def send_question(chat_id, index, lang="ru"):
    questions = load_questions()
    if not questions:
        send(chat_id, UI[lang]["empty"])
        return
    index %= len(questions)
    q = questions[index]
    send(chat_id, render_question(q, index + 1, len(questions), lang),
         reply_markup=question_keyboard(q["id"], lang))


def index_of(qid):
    ids = [q["id"] for q in load_questions()]
    return ids.index(qid) if qid in ids else None


def todays_index():
    return (dt.datetime.now(TZ).date() - FIRST_DAY).days


# ---------------------------------------------------------------- modes
def handle_message(msg):
    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or "").strip().lower()
    if text.startswith("/start"):
        send(chat_id, UI["ru"]["greeting"])
        send_question(chat_id, 0)
    elif text.startswith("/question"):
        send_question(chat_id, todays_index())
    elif text.startswith("/en"):
        send_question(chat_id, todays_index(), "en")
    elif text.startswith("/help"):
        lang = "en" if (msg.get("from") or {}).get("language_code", "").startswith("en") else "ru"
        send(chat_id, UI[lang]["help"], reply_markup=help_keyboard(lang))
    else:
        send(chat_id, UI["ru"]["hint"])


def handle_callback(cb):
    try:
        tg("answerCallbackQuery", callback_query_id=cb["id"])
    except TelegramError as exc:
        print(f"answerCallbackQuery failed: {exc}")
    msg = cb.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    if chat_id is None:
        return
    kind, _, qid = (cb.get("data") or "").partition(":")
    lang = "en" if kind.endswith("_en") else "ru"  # old buttons without a suffix are Russian
    kind = kind.removesuffix("_en")
    if kind == "h":  # language button under /help
        edit(chat_id, msg["message_id"], UI[lang]["help"], help_keyboard(lang))
        return
    i = index_of(qid)
    if i is None:
        drop_buttons(chat_id, msg["message_id"])
        send(chat_id, UI[lang]["not_found"])
        send_question(chat_id, todays_index(), lang)
        return
    questions = load_questions()
    q = questions[i]
    if kind == "q":  # language button under a question: rewrite it in place
        edit(chat_id, msg["message_id"], render_question(q, i + 1, len(questions), lang),
             question_keyboard(qid, lang))
    elif kind == "a":  # language button under an answer: rewrite it in place
        edit(chat_id, msg["message_id"], render_answer(q, lang), answer_keyboard(qid, lang))
    elif kind == "ans":
        drop_buttons(chat_id, msg["message_id"])
        send(chat_id, render_answer(q, lang), reply_markup=answer_keyboard(qid, lang))
    elif kind == "next":
        drop_buttons(chat_id, msg["message_id"])
        send_question(chat_id, i + 1, lang)


def process(updates):
    for upd in updates:
        try:
            if "callback_query" in upd:
                handle_callback(upd["callback_query"])
            elif "chat" in (upd.get("message") or {}):
                handle_message(upd["message"])
        except Exception as exc:  # one bad update must not block the rest
            print(f"update {upd['update_id']} failed: {exc!r}")


def poll():
    """One-shot: handle everything queued since the last run, then exit."""
    tg("deleteWebhook")  # getUpdates does not work while a webhook is set
    while True:
        updates = tg("getUpdates", timeout=0, allowed_updates=["message", "callback_query"])
        if not updates:
            break
        process(updates)
        # confirming with offset = last + 1 makes Telegram forget these updates
        tg("getUpdates", offset=updates[-1]["update_id"] + 1, timeout=0)
    print("poll done")


def run(minutes):
    """Long-lived worker: long-poll Telegram so replies arrive within seconds.

    Used in the public repo (free, unlimited Actions minutes). After a normal finish the
    workflow starts the next worker itself; the hourly cron is a fallback.
    """
    tg("deleteWebhook")
    register_commands()
    deadline = time.monotonic() + minutes * 60
    offset = None
    while time.monotonic() < deadline:
        wait = int(max(1, min(50, deadline - time.monotonic())))
        params = {"timeout": wait, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            params["offset"] = offset
        try:
            updates = tg("getUpdates", http_timeout=wait + 15, **params)
        except Exception as exc:
            print(f"getUpdates failed: {exc!r}; retrying in 10s")
            time.sleep(10)
            continue
        if updates:
            process(updates)
            offset = updates[-1]["update_id"] + 1
    if offset is not None:  # confirm the last batch so the next worker doesn't repeat it
        tg("getUpdates", offset=offset, timeout=0)
    print("worker finished")


def is_daily_slot(schedule):
    """True if the cron that started this run is the one matching 10:00 in Belgrade today.

    GitHub cron is UTC-only, so the workflow has two daily crons (08:00 and 09:00 UTC);
    exactly one of them is 10:00 Belgrade depending on summer/winter time. Checking the
    cron string rather than the clock means a delayed run still sends exactly once.
    """
    m = re.match(r"^\s*(\d+)\s+(\d+)\s", schedule or "")
    if not m:
        return True  # manual run: send
    today = dt.datetime.now(TZ).date()
    target_utc = dt.datetime.combine(today, dt.time(DAILY_HOUR), TZ).astimezone(dt.timezone.utc)
    return int(m.group(2)) == target_utc.hour


def daily():
    if not is_daily_slot(os.environ.get("SCHEDULE")):
        print("not the 10:00 Belgrade slot today; skipping")
        return
    chat_ids = [c for c in re.split(r"[\s,;]+", os.environ.get("TG_CHAT_ID", "")) if c]
    if not chat_ids:
        print("TG_CHAT_ID is empty; nobody to send to")
        return
    for chat_id in chat_ids:
        send_question(chat_id, todays_index())
    print(f"daily question sent to {len(chat_ids)} chat(s)")


def check():
    ok, ids = True, set()
    for q in load_questions():
        problems = [f"missing {f}" for f in ("question", "options", "correct", "explanation") if not q.get(f)]
        if not problems and q["correct"] not in "ABCDEFG"[: len(q["options"])]:
            problems.append("correct letter out of range")
        problems += [f"missing {f}_en" for f in ("topic", "question", "options", "explanation")
                     if not q.get(f"{f}_en")]
        if not problems and len(q["options_en"]) != len(q["options"]):
            problems.append("options_en and options differ in length")
        if q["id"] in ids:
            problems.append("duplicate id")
        if len(cb_data("next", "en", q["id"]).encode()) > 64:
            problems.append("id too long for a Telegram button (max ~56 chars)")
        ids.add(q["id"])
        if not problems and any(len(render_question(q, 1, 1, lang)) >= TG_LIMIT
                                or len(render_answer(q, lang)) >= TG_LIMIT for lang in LANGS):
            problems.append("too long for Telegram")
        if problems:
            ok = False
            print(f"{q['id']}: {', '.join(problems)}")
    print(f"{len(ids)} questions checked")
    return ok


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "poll"
    minutes = float(sys.argv[2]) if len(sys.argv) > 2 else 340
    if mode == "check":
        sys.exit(0 if check() else 1)
    if not TOKEN:
        sys.exit("TG_BOT_SECRET is not set")
    if mode == "run":
        run(minutes)
    else:
        {"poll": poll, "daily": daily}[mode]()
