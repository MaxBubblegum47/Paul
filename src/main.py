import telebot
from telebot import types
from datetime import datetime, timedelta
import database as db
from config import TOKEN, DB_PATH
from scheduler import make_scheduler

bot = telebot.TeleBot(TOKEN)
scheduler = make_scheduler(DB_PATH)

# In-memory conversation state per user: {user_id: {"state": str, "temp": dict}}
_sessions: dict[int, dict] = {}

STATE_LUNCH_INC  = "lunch_included"
STATE_WORK_HOURS = "work_hours"
STATE_LUNCH_DUR  = "lunch_duration"


def _session(user_id: int) -> dict:
    if user_id not in _sessions:
        _sessions[user_id] = {"state": None, "temp": {}}
    return _sessions[user_id]


def _clear(user_id: int):
    _sessions[user_id] = {"state": None, "temp": {}}


def _in_state(state: str):
    return lambda m: _session(m.from_user.id)["state"] == state


def _fmt(minutes: int) -> str:
    """Convert integer minutes to a readable string, e.g. 495 → '8h 15m'."""
    h, m = divmod(minutes, 60)
    return f"{h}h {m}m" if m else f"{h}h"


# ── Notification callback (must be module-level to be picklable by APScheduler) ──

def _send_clockout_alert(chat_id: int, clock_out_str: str):
    bot.send_message(
        chat_id,
        f"🔔 *Time to clock out!*\n"
        f"It's {clock_out_str} — pack up and have a great rest of your day! 🎉",
        parse_mode="Markdown",
    )


# ── /start ────────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['start'])
def cmd_start(message):
    user_id = message.from_user.id
    _clear(user_id)
    config = db.get_user(user_id)
    if config:
        total = config['work_minutes'] + (0 if config['lunch_included'] else config['lunch_minutes'])
        lunch_line = "included in work hours" if config['lunch_included'] else f"*{_fmt(config['lunch_minutes'])}* on top"
        bot.send_message(
            message.chat.id,
            f"Welcome back! 👋 Your current schedule:\n"
            f"• Work: *{_fmt(config['work_minutes'])}*\n"
            f"• Lunch: {lunch_line}\n"
            f"• Total time at work: *{_fmt(total)}*\n\n"
            f"Use /clockin to get your clock-out time.\n"
            f"Use /config to change your settings.",
            parse_mode="Markdown",
        )
    else:
        _begin_setup(message.chat.id, user_id)


# ── /config ───────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['config'])
def cmd_config(message):
    user_id = message.from_user.id
    _clear(user_id)
    _begin_setup(message.chat.id, user_id)


# ── /reset ────────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['reset'])
def cmd_reset(message):
    user_id = message.from_user.id
    _clear(user_id)
    db.delete_user(user_id)
    _remove_job(user_id)
    bot.send_message(message.chat.id, "Your data has been deleted. Use /start to set up again.")


# ── /clockin ──────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['clockin'])
def cmd_clockin(message):
    user_id = message.from_user.id
    config  = db.get_user(user_id)
    if not config:
        bot.send_message(message.chat.id, "No schedule configured yet. Use /start to set it up.")
        return

    parts = message.text.split()
    if len(parts) > 1:
        try:
            t = datetime.strptime(parts[1], "%H:%M")
            now = datetime.now()
            clock_in = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
        except ValueError:
            bot.send_message(message.chat.id, "Invalid time. Use HH:MM — e.g. `/clockin 09:00`", parse_mode="Markdown")
            return
    else:
        clock_in = datetime.now().replace(second=0, microsecond=0)

    work_min = config['work_minutes']
    lunch    = config['lunch_minutes']
    included = config['lunch_included']
    total_min = work_min + (0 if included else lunch)
    clock_out = clock_in + timedelta(minutes=total_min)

    breakdown = f"{_fmt(work_min)} work" + (f" + {_fmt(lunch)} lunch" if not included else "")
    _schedule_notification(user_id, message.chat.id, clock_out)

    bot.send_message(
        message.chat.id,
        f"⏰ Clock-in:  *{clock_in.strftime('%H:%M')}*\n"
        f"🏁 Clock-out: *{clock_out.strftime('%H:%M')}*\n"
        f"🔔 I'll notify you at *{clock_out.strftime('%H:%M')}*!\n\n"
        f"_({breakdown} = {_fmt(total_min)} total)_\n\n"
        f"Use /cancel to remove the notification.",
        parse_mode="Markdown",
    )


# ── /cancel ───────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['cancel'])
def cmd_cancel(message):
    removed = _remove_job(message.from_user.id)
    if removed:
        bot.send_message(message.chat.id, "🔕 Clock-out notification cancelled.")
    else:
        bot.send_message(message.chat.id, "No pending notification to cancel.")


# ── /status ───────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['status'])
def cmd_status(message):
    config = db.get_user(message.from_user.id)
    if not config:
        bot.send_message(message.chat.id, "No schedule found. Use /start to set up.")
        return

    total = config['work_minutes'] + (0 if config['lunch_included'] else config['lunch_minutes'])
    job   = scheduler.get_job(f"notify_{message.from_user.id}")
    pending = f"\n🔔 Notification set for *{job.next_run_time.strftime('%H:%M')}*" if job else ""
    lunch_line = "included in work hours" if config['lunch_included'] else f"*{_fmt(config['lunch_minutes'])}* (added on top)"

    bot.send_message(
        message.chat.id,
        f"📋 *Your schedule*\n"
        f"• Work hours: *{_fmt(config['work_minutes'])}*\n"
        f"• Lunch: {lunch_line}\n"
        f"• Total time at work: *{_fmt(total)}*"
        f"{pending}\n\n"
        f"Use /config to change settings.",
        parse_mode="Markdown",
    )


# ── /help ─────────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['help'])
def cmd_help(message):
    bot.send_message(
        message.chat.id,
        "*ZoneIn — Work Clock-Out Bot*\n\n"
        "/start — Welcome & show your schedule\n"
        "/clockin — Clock in now, get clock-out time + notification\n"
        "/clockin HH:MM — Clock in at a specific time\n"
        "/cancel — Cancel the pending clock-out notification\n"
        "/status — View your current schedule & pending notification\n"
        "/config — Change your schedule settings\n"
        "/reset — Delete all your data\n"
        "/help — Show this message",
        parse_mode="Markdown",
    )


# ── Setup flow ────────────────────────────────────────────────────────────────

def _begin_setup(chat_id: int, user_id: int):
    _session(user_id)["state"] = STATE_LUNCH_INC
    markup = types.InlineKeyboardMarkup()
    markup.row(
        types.InlineKeyboardButton("✅ Yes, it's included", callback_data="linc_yes"),
        types.InlineKeyboardButton("❌ No, it's separate", callback_data="linc_no"),
    )
    bot.send_message(
        chat_id,
        "Let's set up your work schedule! 🗓\n\n"
        "*Step 1 of 3 — Lunch*\n"
        "Is your lunch break *included* in your working hours?\n\n"
        "_Example: if you're contracted for 8h and lunch counts toward those 8h → Yes_",
        parse_mode="Markdown",
        reply_markup=markup,
    )


@bot.callback_query_handler(func=lambda c: c.data in ("linc_yes", "linc_no"))
def cb_lunch_included(call):
    user_id = call.from_user.id
    session = _session(user_id)
    if session["state"] != STATE_LUNCH_INC:
        bot.answer_callback_query(call.id)
        return

    included = call.data == "linc_yes"
    session["temp"]["lunch_included"] = included
    session["state"] = STATE_WORK_HOURS

    bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
    bot.answer_callback_query(call.id)
    bot.send_message(
        call.message.chat.id,
        f"Got it — lunch is {'✅ included' if included else '❌ not included'} in your hours.\n\n"
        "*Step 2 of 3 — Work hours*\n"
        "How many hours do you work per day?\n"
        "_Enter a number, e.g. `8` or `7.5`_",
        parse_mode="Markdown",
    )


@bot.message_handler(func=_in_state(STATE_WORK_HOURS))
def handle_work_hours(message):
    user_id = message.from_user.id
    session = _session(user_id)
    text = message.text.strip().replace(",", ".")
    try:
        hours = float(text)
        if not (0 < hours <= 24):
            raise ValueError
    except ValueError:
        bot.send_message(message.chat.id, "Please enter a valid number of hours, e.g. `8` or `7.5`", parse_mode="Markdown")
        return

    session["temp"]["work_minutes"] = round(hours * 60)

    if session["temp"]["lunch_included"]:
        _save_and_confirm(message.chat.id, user_id, session["temp"]["work_minutes"], 0, True)
    else:
        session["state"] = STATE_LUNCH_DUR
        bot.send_message(
            message.chat.id,
            f"Work hours: *{_fmt(session['temp']['work_minutes'])}* ✓\n\n"
            "*Step 3 of 3 — Lunch duration*\n"
            "How long is your lunch break?\n"
            "_Enter in minutes, e.g. `60`_",
            parse_mode="Markdown",
        )


@bot.message_handler(func=_in_state(STATE_LUNCH_DUR))
def handle_lunch_duration(message):
    user_id = message.from_user.id
    session = _session(user_id)
    try:
        minutes = int(message.text.strip())
        if not (0 < minutes <= 300):
            raise ValueError
    except ValueError:
        bot.send_message(message.chat.id, "Please enter a valid number of minutes, e.g. `60`", parse_mode="Markdown")
        return

    _save_and_confirm(message.chat.id, user_id, session["temp"]["work_minutes"], minutes, False)


def _save_and_confirm(chat_id: int, user_id: int, work_minutes: int, lunch_min: int, lunch_inc: bool):
    db.save_user(user_id, work_minutes, lunch_min, lunch_inc)
    _clear(user_id)

    total = work_minutes + (0 if lunch_inc else lunch_min)

    bot.send_message(
        chat_id,
        f"✅ *Schedule saved!*\n\n"
        f"• Work: *{_fmt(work_minutes)}*\n"
        f"• Lunch: {'included in work hours' if lunch_inc else f'*{_fmt(lunch_min)}* on top'}\n"
        f"• Total time at work: *{_fmt(total)}*\n\n"
        f"Use /clockin to get your clock-out time + notification 🚀",
        parse_mode="Markdown",
    )


# ── Scheduler helpers ─────────────────────────────────────────────────────────

def _schedule_notification(user_id: int, chat_id: int, clock_out: datetime):
    job_id = f"notify_{user_id}"
    scheduler.add_job(
        _send_clockout_alert,
        trigger='date',
        run_date=clock_out,
        args=[chat_id, clock_out.strftime('%H:%M')],
        id=job_id,
        replace_existing=True,
        misfire_grace_time=300,
    )


def _remove_job(user_id: int) -> bool:
    job_id = f"notify_{user_id}"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)
        return True
    return False


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == '__main__':
    db.init_db()
    scheduler.start()
    print("ZoneIn bot is running...")
    try:
        bot.infinity_polling()
    finally:
        scheduler.shutdown()
