import calendar
import telebot
from telebot import types
from datetime import datetime, timedelta
import database as db
from config import TOKEN, DB_PATH, ADMIN_ID
from scheduler import make_scheduler

bot = telebot.TeleBot(TOKEN)
scheduler = make_scheduler(DB_PATH)

# In-memory conversation state per user: {user_id: {"state": str, "temp": dict}}
_sessions: dict[int, dict] = {}

STATE_NAME          = "user_name"
STATE_COMPANY       = "user_company"
STATE_LUNCH_INC     = "lunch_included"
STATE_WORK_HOURS    = "work_hours"
STATE_LUNCH_DUR     = "lunch_duration"
STATE_MONTHLY_HOURS = "monthly_hours"

# Persistent reply keyboard
_MAIN_KB = types.ReplyKeyboardMarkup(resize_keyboard=True)
_MAIN_KB.row(
    types.KeyboardButton("⏰ Clock In"),
    types.KeyboardButton("🏁 Clock Out"),
)
_MAIN_KB.row(
    types.KeyboardButton("📋 Status"),
    types.KeyboardButton("❓ Help"),
)
_BUTTON_TEXTS = {"⏰ Clock In", "🏁 Clock Out", "📋 Status", "❓ Help"}


def _session(user_id: int) -> dict:
    if user_id not in _sessions:
        _sessions[user_id] = {"state": None, "temp": {}}
    return _sessions[user_id]


def _clear(user_id: int):
    _sessions[user_id] = {"state": None, "temp": {}}


def _in_state(state: str):
    return lambda m: _session(m.from_user.id)["state"] == state


def _fmt(minutes: int) -> str:
    h, m = divmod(abs(minutes), 60)
    return f"{h}h {m}m" if m else f"{h}h"


def _monthly_summary(user_id: int, config: dict) -> str:
    if not config['monthly_minutes']:
        return ""
    now = datetime.now()
    logged    = db.get_month_logged(user_id, now.year, now.month)
    holidays  = db.get_month_holidays(user_id, now.year, now.month)
    deduction = len(holidays) * config['work_minutes']
    effective = max(0, config['monthly_minutes'] - deduction)
    remaining = max(0, effective - logged)
    return (
        f"\n• Monthly ({now.strftime('%b')}): *{_fmt(logged)}* / *{_fmt(effective)}*"
        f" — *{_fmt(remaining)}* to go"
    )


def _balance_summary(user_id: int, config: dict) -> str:
    now      = datetime.now()
    sessions = db.get_month_sessions(user_id, now.year, now.month)
    if not sessions:
        return ""
    balance  = sum(s['minutes'] - config['work_minutes'] for s in sessions)
    sign     = "+" if balance >= 0 else "–"
    emoji    = "💪" if balance >= 0 else "📉"
    return f"\n• Balance ({now.strftime('%b')}): *{sign}{_fmt(abs(balance))}* {emoji}"


# ── Notification callback (module-level: required to be picklable by APScheduler) ──

def _send_clockout_alert(chat_id: int, user_id: int, clock_out_iso: str, session_date: str):
    clock_out_dt = datetime.fromisoformat(clock_out_iso)
    db.mark_auto_clock_out(user_id, session_date, clock_out_iso)
    bot.send_message(
        chat_id,
        f"🔔 *Time to clock out!*\n"
        f"It's {clock_out_dt.strftime('%H:%M')} — pack up and have a great rest of your day! 🎉",
        parse_mode="Markdown",
    )


# ── /start ────────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['start'])
def cmd_start(message):
    user_id = message.from_user.id
    _clear(user_id)
    config = db.get_user(user_id)
    if config and config.get('name') and config.get('company'):
        total      = config['work_minutes'] + (0 if config['lunch_included'] else config['lunch_minutes'])
        lunch_line = "included in work hours" if config['lunch_included'] else f"*{_fmt(config['lunch_minutes'])}* on top"
        bot.send_message(
            message.chat.id,
            f"Hey *{config['name']}*! 👋  _@ {config['company']}_\n\n"
            f"• Work: *{_fmt(config['work_minutes'])}*\n"
            f"• Lunch: {lunch_line}\n"
            f"• Total at work: *{_fmt(total)}*"
            f"{_monthly_summary(user_id, config)}\n\n"
            f"Use /clockin to start your day or /config to change settings.",
            parse_mode="Markdown",
            reply_markup=_MAIN_KB,
        )
    else:
        _begin_setup(message.chat.id, user_id)


# ── Quick-button handler ───────────────────────────────────────────────────────

@bot.message_handler(func=lambda m: m.text in _BUTTON_TEXTS)
def handle_quick_button(message):
    _clear(message.from_user.id)
    text = message.text
    if text == "⏰ Clock In":
        message.text = "/clockin"
        cmd_clockin(message)
    elif text == "🏁 Clock Out":
        message.text = "/clockout"
        cmd_clockout(message)
    elif text == "📋 Status":
        cmd_status(message)
    elif text == "❓ Help":
        cmd_help(message)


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

    work_min  = config['work_minutes']
    lunch     = config['lunch_minutes']
    included  = config['lunch_included']
    total_min = work_min + (0 if included else lunch)
    clock_out = clock_in + timedelta(minutes=total_min)

    today_str = clock_in.strftime("%Y-%m-%d")
    already_in = db.get_session_clock_in(user_id, today_str)
    if already_in:
        prev = datetime.fromisoformat(already_in).strftime('%H:%M')
        bot.send_message(
            message.chat.id,
            f"⚠️ You already clocked in today at *{prev}*. Resetting to *{clock_in.strftime('%H:%M')}*.",
            parse_mode="Markdown",
        )

    db.set_session_clock_in(user_id, today_str, clock_in.isoformat(), work_min)
    _schedule_notification(user_id, message.chat.id, clock_out, today_str)

    breakdown = f"{_fmt(work_min)} work" + (f" + {_fmt(lunch)} lunch" if not included else "")
    bot.send_message(
        message.chat.id,
        f"⏰ Clock-in:  *{clock_in.strftime('%H:%M')}*\n"
        f"🏁 Clock-out: *{clock_out.strftime('%H:%M')}*\n"
        f"🔔 I'll notify you at *{clock_out.strftime('%H:%M')}*!\n\n"
        f"_({breakdown} = {_fmt(total_min)} total)_\n\n"
        f"Use 🏁 Clock Out or /cancel to stop early.",
        parse_mode="Markdown",
    )


# ── /clockout ─────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['clockout'])
def cmd_clockout(message):
    user_id = message.from_user.id
    config  = db.get_user(user_id)
    if not config:
        bot.send_message(message.chat.id, "No schedule configured. Use /start to set up.")
        return

    active = db.get_active_session(user_id)
    if not active:
        bot.send_message(message.chat.id, "You haven't clocked in. Use ⏰ Clock In first.")
        return

    session_date = active['date']
    clock_in_dt  = datetime.fromisoformat(active['clock_in'])

    parts = message.text.split()
    if len(parts) > 1:
        try:
            t = datetime.strptime(parts[1], "%H:%M")
            clock_out_dt = datetime.now().replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
            if clock_out_dt < clock_in_dt:
                bot.send_message(message.chat.id, "Clock-out time is before clock-in. Did you mean today?", parse_mode="Markdown")
                return
        except ValueError:
            bot.send_message(message.chat.id, "Invalid time. Use HH:MM — e.g. `/clockout 18:00`", parse_mode="Markdown")
            return
    else:
        clock_out_dt = datetime.now().replace(second=0, microsecond=0)

    raw_min = max(0, int((clock_out_dt - clock_in_dt).total_seconds() // 60))

    # Subtract lunch break — it's not counted as work time when not included
    lunch_min  = config['lunch_minutes'] if not config['lunch_included'] else 0
    actual_min = max(0, raw_min - lunch_min)

    db.clock_out_session(user_id, session_date, actual_min, clock_out_dt.isoformat())
    _remove_job(user_id)

    scheduled  = config['work_minutes']
    diff       = actual_min - scheduled
    lunch_note = f" _(–{_fmt(lunch_min)} lunch)_" if lunch_min else ""

    now_month  = datetime.now()
    sessions   = db.get_month_sessions(user_id, now_month.year, now_month.month)
    balance    = sum(s['minutes'] - scheduled for s in sessions)
    bal_sign   = "+" if balance >= 0 else "–"
    bal_emoji  = "💪" if balance >= 0 else "📉"
    bal_line   = f"\n• {now_month.strftime('%b')} balance: *{bal_sign}{_fmt(abs(balance))}* {bal_emoji}"

    if diff >= 0:
        diff_line = f"_+{_fmt(diff)} over today's schedule_"
    else:
        diff_line = f"_–{_fmt(-diff)} under today's schedule_"

    bot.send_message(
        message.chat.id,
        f"🏁 *Clocked out!*\n\n"
        f"• Start:     *{clock_in_dt.strftime('%H:%M')}*\n"
        f"• End:       *{clock_out_dt.strftime('%H:%M')}*\n"
        f"• Worked:    *{_fmt(actual_min)}*{lunch_note}\n"
        f"• Scheduled: *{_fmt(scheduled)}*\n\n"
        f"{diff_line}"
        f"{bal_line}",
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
    user_id = message.from_user.id
    config  = db.get_user(user_id)
    if not config:
        bot.send_message(message.chat.id, "No schedule found. Use /start to set up.")
        return

    total      = config['work_minutes'] + (0 if config['lunch_included'] else config['lunch_minutes'])
    job        = scheduler.get_job(f"notify_{user_id}")
    pending    = f"\n🔔 Notification set for *{job.next_run_time.strftime('%H:%M')}*" if job else ""
    lunch_line = "included in work hours" if config['lunch_included'] else f"*{_fmt(config['lunch_minutes'])}* (added on top)"
    name_line  = f"*{config['name']}*" if config['name'] else "_not set_"
    co_line    = f"*{config['company']}*" if config['company'] else "_not set_"

    active = db.get_active_session(user_id)
    if active:
        clock_in_dt = datetime.fromisoformat(active['clock_in'])
        elapsed     = int((datetime.now() - clock_in_dt).total_seconds() // 60)
        live_line   = f"\n🟢 Clocked in since *{clock_in_dt.strftime('%H:%M')}* ({_fmt(elapsed)} ago)"
    else:
        live_line = "\n⚪ Not clocked in today"

    bot.send_message(
        message.chat.id,
        f"📋 *Status*\n"
        f"• Name:       {name_line}\n"
        f"• Company:    {co_line}\n"
        f"• Work hours: *{_fmt(config['work_minutes'])}*\n"
        f"• Lunch:      {lunch_line}\n"
        f"• Total at work: *{_fmt(total)}*"
        f"{_balance_summary(user_id, config)}"
        f"{_monthly_summary(user_id, config)}"
        f"{live_line}"
        f"{pending}\n\n"
        f"Use /config to change settings.",
        parse_mode="Markdown",
    )


# ── /progress ─────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['progress'])
def cmd_progress(message):
    user_id = message.from_user.id
    config  = db.get_user(user_id)
    if not config:
        bot.send_message(message.chat.id, "No schedule configured. Use /start to set up.")
        return
    if not config['monthly_minutes']:
        bot.send_message(message.chat.id, "Monthly tracking is not enabled. Use /config to set a monthly target.")
        return

    now   = datetime.now()
    today = now.date()
    year, month = now.year, now.month

    monthly_target = config['monthly_minutes']
    logged         = db.get_month_logged(user_id, year, month)
    holidays       = db.get_month_holidays(user_id, year, month)
    holiday_set    = set(holidays)
    deduction      = len(holidays) * config['work_minutes']
    effective      = max(0, monthly_target - deduction)
    remaining      = effective - logged

    today_str = today.strftime("%Y-%m-%d")
    start_day = today.day if not db.has_session(user_id, today_str) else today.day + 1
    last_day  = calendar.monthrange(year, month)[1]
    days_left = sum(
        1 for d in range(start_day, last_day + 1)
        if today.replace(day=d).weekday() < 5
        and today.replace(day=d).strftime("%Y-%m-%d") not in holiday_set
    )

    lines = [f"*📅 Monthly Progress — {now.strftime('%B %Y')}*\n"]
    if holidays:
        lines.append(f"• Target: *{_fmt(monthly_target)}* → *{_fmt(effective)}* (–{_fmt(deduction)} for {len(holidays)} holiday(s))")
    else:
        lines.append(f"• Target: *{_fmt(monthly_target)}*")
    lines.append(f"• Logged: *{_fmt(logged)}*")

    if remaining <= 0:
        lines.append(f"• Remaining: *0h* 🎉")
        lines.append(f"\n🎉 Monthly target complete! You're *{_fmt(-remaining)}* ahead.")
    else:
        lines.append(f"• Remaining: *{_fmt(remaining)}*")
        if days_left > 0:
            lines.append(f"\n📊 *{_fmt(round(remaining / days_left))}/day* needed across *{days_left}* working day(s) left.")
        else:
            lines.append(f"\n⚠️ No more working days this month — *{_fmt(remaining)}* short.")

    bot.send_message(message.chat.id, "\n".join(lines), parse_mode="Markdown")


# ── /report ───────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['report'])
def cmd_report(message):
    user_id  = message.from_user.id
    config   = db.get_user(user_id)
    if not config:
        bot.send_message(message.chat.id, "No schedule configured. Use /start to set up.")
        return

    now      = datetime.now()
    year, month = now.year, now.month
    sessions = db.get_month_sessions(user_id, year, month)
    if not sessions:
        bot.send_message(message.chat.id, f"No sessions logged for {now.strftime('%B %Y')} yet.")
        return

    total_logged = sum(s['minutes'] for s in sessions)
    days_worked  = len(sessions)
    avg_daily    = total_logged / days_worked
    scheduled    = days_worked * config['work_minutes']
    diff         = total_logged - scheduled

    bal_sign  = "+" if diff >= 0 else "–"
    bal_emoji = "💪" if diff >= 0 else "📉"
    diff_line = f"• Balance:     *{bal_sign}{_fmt(abs(diff))}* {bal_emoji}"

    lines = [
        f"*📊 Your Report — {now.strftime('%B %Y')}*\n",
        f"• Days worked: *{days_worked}*",
        f"• Total hours: *{_fmt(total_logged)}*",
        f"• Avg/day:     *{_fmt(round(avg_daily))}*",
        diff_line,
    ]

    holidays = db.get_month_holidays(user_id, year, month)
    if holidays:
        lines.append(f"• Holidays:    *{len(holidays)}*")

    recent = sorted(sessions, key=lambda x: x['date'], reverse=True)[:7]
    lines.append(f"\n*Last {len(recent)} sessions:*")
    for s in recent:
        dt   = datetime.strptime(s['date'], '%Y-%m-%d')
        flag = " ✓" if s['minutes'] >= config['work_minutes'] else f" (–{_fmt(config['work_minutes'] - s['minutes'])})"
        lines.append(f"  *{dt.strftime('%a %d')}*  {_fmt(s['minutes'])}{flag}")

    bot.send_message(message.chat.id, "\n".join(lines), parse_mode="Markdown")


# ── /holiday ──────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['holiday'])
def cmd_holiday(message):
    user_id = message.from_user.id
    config  = db.get_user(user_id)
    if not config:
        bot.send_message(message.chat.id, "No schedule configured. Use /start to set up.")
        return

    parts = message.text.split()
    if len(parts) > 1:
        try:
            holiday_date = datetime.strptime(parts[1], "%Y-%m-%d").date()
        except ValueError:
            bot.send_message(message.chat.id, "Invalid date. Use YYYY-MM-DD — e.g. `/holiday 2026-06-15`", parse_mode="Markdown")
            return
    else:
        holiday_date = datetime.now().date()

    date_str     = holiday_date.strftime("%Y-%m-%d")
    db.add_holiday(user_id, date_str)

    weekend_note = "\n⚠️ _Note: this is a weekend — won't affect your weekday count._" if holiday_date.weekday() >= 5 else ""
    monthly_note = f"\n_{_fmt(config['work_minutes'])}_ deducted from your {holiday_date.strftime('%B')} target." if config['monthly_minutes'] else ""

    bot.send_message(
        message.chat.id,
        f"🏖 *{holiday_date.strftime('%A, %d %B %Y')}* marked as a holiday."
        f"{monthly_note}{weekend_note}\n\n"
        f"Use `/unholiday {date_str}` to undo.",
        parse_mode="Markdown",
    )


# ── /unholiday ────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['unholiday'])
def cmd_unholiday(message):
    user_id = message.from_user.id
    parts   = message.text.split()
    if len(parts) > 1:
        try:
            holiday_date = datetime.strptime(parts[1], "%Y-%m-%d").date()
        except ValueError:
            bot.send_message(message.chat.id, "Invalid date. Use YYYY-MM-DD — e.g. `/unholiday 2026-06-15`", parse_mode="Markdown")
            return
    else:
        holiday_date = datetime.now().date()

    db.remove_holiday(user_id, holiday_date.strftime("%Y-%m-%d"))
    bot.send_message(message.chat.id, f"✅ *{holiday_date.strftime('%A, %d %B %Y')}* removed from holidays.", parse_mode="Markdown")


# ── /holidays ─────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['holidays'])
def cmd_holidays(message):
    user_id  = message.from_user.id
    config   = db.get_user(user_id)
    now      = datetime.now()
    holidays = db.get_month_holidays(user_id, now.year, now.month)
    if not holidays:
        bot.send_message(message.chat.id, f"No holidays set for {now.strftime('%B %Y')}.")
        return
    lines = [f"*{datetime.strptime(d, '%Y-%m-%d').strftime('%d %b')}*  {datetime.strptime(d, '%Y-%m-%d').strftime('%A')}" for d in holidays]
    deducted = len(holidays) * config['work_minutes'] if config else 0
    summary  = (
        f"\n_{len(holidays)} day(s) · –{_fmt(deducted)} off your monthly target_"
        if config and config['monthly_minutes'] else f"\n_{len(holidays)} day(s)_"
    )
    bot.send_message(
        message.chat.id,
        f"🏖 *{now.strftime('%B %Y')} Holidays*\n\n" + "\n".join(lines) + summary,
        parse_mode="Markdown",
    )


# ── /admin ────────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['admin'])
def cmd_admin(message):
    if not ADMIN_ID or message.from_user.id != ADMIN_ID:
        return

    now   = datetime.now()
    parts = message.text.split(maxsplit=2)

    if len(parts) >= 3 and parts[1].lower() == 'company':
        company = parts[2]
        users   = db.get_company_users(company, now.year, now.month)
        if not users:
            bot.send_message(message.chat.id, f"No users found for company *{company}*.", parse_mode="Markdown")
            return
        lines = [f"*🏢 {company} — {now.strftime('%B %Y')}*\n"]
        for u in users:
            lines.append(f"• *{u['name']}*: {_fmt(u['minutes'])} ({u['days']}d)")
        bot.send_message(message.chat.id, "\n".join(lines), parse_mode="Markdown")
        return

    stats = db.get_global_stats(now.year, now.month)
    lines = [
        f"*📊 Admin — {now.strftime('%B %Y')}*\n",
        f"• Total users:  *{stats['total_users']}*",
        f"• Active:       *{stats['active']}*",
        f"• Hours logged: *{_fmt(stats['total_minutes'])}*",
    ]
    if stats['companies']:
        lines.append("\n*By company:*")
        for co in stats['companies']:
            lines.append(f"  🏢 *{co['name']}*: {co['active']}/{co['users']} active · {_fmt(co['minutes'])}")
    lines.append("\n_/admin company NAME — drill into a company_\n_/export — download CSV_")
    bot.send_message(message.chat.id, "\n".join(lines), parse_mode="Markdown")


@bot.message_handler(commands=['export'])
def cmd_export(message):
    if not ADMIN_ID or message.from_user.id != ADMIN_ID:
        return
    now      = datetime.now()
    parts    = message.text.split()
    try:
        year  = int(parts[1]) if len(parts) > 1 else now.year
        month = int(parts[2]) if len(parts) > 2 else now.month
    except ValueError:
        bot.send_message(message.chat.id, "Usage: /export [YYYY] [MM]")
        return
    csv_bytes = db.export_csv(year, month)
    filename  = f"zonein_{year}_{month:02d}.csv"
    bot.send_document(
        message.chat.id,
        (filename, csv_bytes, 'text/csv'),
        caption=f"📎 Export for {datetime(year, month, 1).strftime('%B %Y')} — all sessions decrypted.",
    )


# ── /help ─────────────────────────────────────────────────────────────────────

@bot.message_handler(commands=['help'])
def cmd_help(message):
    bot.send_message(
        message.chat.id,
        "*ZoneIn — Work Clock-Out Bot*\n\n"
        "/start — Welcome & show your schedule\n"
        "/clockin — Clock in now (or /clockin HH:MM)\n"
        "/clockout — Clock out and log actual hours (or /clockout HH:MM)\n"
        "/cancel — Cancel the clock-out notification\n"
        "/status — Your schedule + monthly remaining\n"
        "/progress — Monthly hours breakdown\n"
        "/report — Your personal monthly stats\n"
        "/holiday [YYYY-MM-DD] — Mark a holiday (default: today)\n"
        "/unholiday [YYYY-MM-DD] — Remove a holiday\n"
        "/holidays — List this month's holidays\n"
        "/config — Change your schedule settings\n"
        "/reset — Delete all your data\n"
        "/help — Show this message",
        parse_mode="Markdown",
        reply_markup=_MAIN_KB,
    )


# ── Setup flow ────────────────────────────────────────────────────────────────

def _begin_setup(chat_id: int, user_id: int):
    existing = db.get_user(user_id)
    if existing:
        _session(user_id)["temp"]["name"]    = existing['name']
        _session(user_id)["temp"]["company"] = existing['company']

    if existing and existing.get('name') and existing.get('company'):
        # Fully set up returning user — only reconfigure schedule
        _ask_lunch_included(chat_id, user_id)
    elif existing and existing.get('name'):
        # Has name but missing company
        _session(user_id)["state"] = STATE_COMPANY
        bot.send_message(
            chat_id,
            f"Hey *{existing['name']}*! One more thing — what company do you work for?\n"
            "_E.g._ `Acme Corp`",
            parse_mode="Markdown",
        )
    else:
        # New user or missing name
        _session(user_id)["state"] = STATE_NAME
        intro = (
            "👋 Welcome to *ZoneIn* — your work hours tracker.\n\n"
            "I'll record when you clock in and out each day so your employer "
            "can run accurate reports. Let's set up your profile.\n\n"
            if not existing else ""
        )
        bot.send_message(
            chat_id,
            f"{intro}"
            "*Your name*\n"
            "Choose a unique display name — this is how you'll appear in reports.\n"
            "_E.g._ `Lorenzo`",
            parse_mode="Markdown",
        )


@bot.message_handler(func=_in_state(STATE_NAME))
def handle_name(message):
    user_id = message.from_user.id
    name    = message.text.strip()
    if len(name) < 2 or len(name) > 32:
        bot.send_message(message.chat.id, "Name must be 2–32 characters. Try again.")
        return
    if db.is_name_taken(name):
        bot.send_message(message.chat.id, f"The name *{name}* is already taken. Choose another.", parse_mode="Markdown")
        return
    _session(user_id)["temp"]["name"]  = name
    _session(user_id)["state"]         = STATE_COMPANY
    bot.send_message(
        message.chat.id,
        f"Got it, *{name}*! 👋\n\n"
        "*Your company*\n"
        "What company do you work for? This groups your data in reports.\n"
        "_E.g._ `Acme Corp`",
        parse_mode="Markdown",
    )


@bot.message_handler(func=_in_state(STATE_COMPANY))
def handle_company(message):
    user_id = message.from_user.id
    company = message.text.strip()
    if len(company) < 1 or len(company) > 64:
        bot.send_message(message.chat.id, "Company name must be 1–64 characters. Try again.")
        return
    _session(user_id)["temp"]["company"] = company
    _ask_lunch_included(message.chat.id, user_id)


def _ask_lunch_included(chat_id: int, user_id: int):
    _session(user_id)["state"] = STATE_LUNCH_INC
    markup = types.InlineKeyboardMarkup()
    markup.row(
        types.InlineKeyboardButton("✅ Yes, it's included", callback_data="linc_yes"),
        types.InlineKeyboardButton("❌ No, it's separate", callback_data="linc_no"),
    )
    bot.send_message(
        chat_id,
        "*Lunch break*\n"
        "Is your lunch break included in your contracted working hours?\n\n"
        "_Yes → e.g. contracted 8h, lunch is part of those 8h_\n"
        "_No  → e.g. contracted 8h + 1h lunch on top = 9h at the office_",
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
        f"Got it — lunch {'✅ included' if included else '❌ not included'} in your hours.\n\n"
        "*Work hours*\n"
        "How many hours do you work per day?\n"
        "_E.g._ `8` _or_ `7.5`",
        parse_mode="Markdown",
    )


@bot.message_handler(func=_in_state(STATE_WORK_HOURS))
def handle_work_hours(message):
    user_id = message.from_user.id
    session = _session(user_id)
    try:
        hours = float(message.text.strip().replace(",", "."))
        if not (0 < hours <= 24):
            raise ValueError
    except ValueError:
        bot.send_message(message.chat.id, "Please enter a valid number of hours, e.g. `8` or `7.5`", parse_mode="Markdown")
        return

    session["temp"]["work_minutes"] = round(hours * 60)

    if session["temp"]["lunch_included"]:
        session["temp"]["lunch_minutes"] = 0
        _ask_monthly_hours(message.chat.id, user_id)
    else:
        session["state"] = STATE_LUNCH_DUR
        bot.send_message(
            message.chat.id,
            f"Work: *{_fmt(session['temp']['work_minutes'])}* ✓\n\n"
            "*Lunch duration*\n"
            "How long is your lunch break?\n"
            "_Enter in minutes, e.g._ `60`",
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

    session["temp"]["lunch_minutes"] = minutes
    _ask_monthly_hours(message.chat.id, user_id)


def _ask_monthly_hours(chat_id: int, user_id: int):
    _session(user_id)["state"] = STATE_MONTHLY_HOURS
    markup = types.InlineKeyboardMarkup()
    markup.row(types.InlineKeyboardButton("⏭ Skip", callback_data="monthly_skip"))
    bot.send_message(
        chat_id,
        "*Monthly target (optional)*\n\n"
        "How many hours are you contracted to work this month?\n"
        "I'll track your progress and tell you how many hours you still owe.\n"
        "_E.g._ `168` _— or press Skip to disable monthly tracking._",
        parse_mode="Markdown",
        reply_markup=markup,
    )


@bot.message_handler(func=_in_state(STATE_MONTHLY_HOURS))
def handle_monthly_hours(message):
    user_id = message.from_user.id
    text    = message.text.strip().lower().replace(",", ".")
    if text in ("skip", "no", "-"):
        _finalize_setup(message.chat.id, user_id, None)
        return
    try:
        hours = float(text)
        if not (0 < hours <= 744):
            raise ValueError
        monthly_min = round(hours * 60)
    except ValueError:
        bot.send_message(message.chat.id, "Please enter a valid number of hours, e.g. `168`, or press Skip.", parse_mode="Markdown")
        return
    _finalize_setup(message.chat.id, user_id, monthly_min)


@bot.callback_query_handler(func=lambda c: c.data == "monthly_skip")
def cb_monthly_skip(call):
    user_id = call.from_user.id
    if _session(user_id)["state"] != STATE_MONTHLY_HOURS:
        bot.answer_callback_query(call.id)
        return
    bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
    bot.answer_callback_query(call.id)
    _finalize_setup(call.message.chat.id, user_id, None)


def _finalize_setup(chat_id: int, user_id: int, monthly_minutes: int | None):
    session   = _session(user_id)
    work_min  = session["temp"]["work_minutes"]
    lunch_min = session["temp"]["lunch_minutes"]
    lunch_inc = session["temp"]["lunch_included"]
    name      = session["temp"].get("name")
    company   = session["temp"].get("company")

    db.save_user(user_id, work_min, lunch_min, lunch_inc, monthly_minutes, name=name, company=company)
    _clear(user_id)

    total        = work_min + (0 if lunch_inc else lunch_min)
    monthly_line = f"\n• Monthly target: *{_fmt(monthly_minutes)}*" if monthly_minutes else ""
    company_line = f" @ {company}" if company else ""

    bot.send_message(
        chat_id,
        f"✅ *All set{company_line}!*\n\n"
        f"• Work: *{_fmt(work_min)}*\n"
        f"• Lunch: {'included in work hours' if lunch_inc else f'*{_fmt(lunch_min)}* on top'}\n"
        f"• Total at work: *{_fmt(total)}*"
        f"{monthly_line}\n\n"
        f"Use ⏰ Clock In to start tracking! 🚀",
        parse_mode="Markdown",
        reply_markup=_MAIN_KB,
    )


# ── Scheduler helpers ─────────────────────────────────────────────────────────

def _schedule_notification(user_id: int, chat_id: int, clock_out: datetime, session_date: str):
    job_id = f"notify_{user_id}"
    scheduler.add_job(
        _send_clockout_alert,
        trigger='date',
        run_date=clock_out,
        args=[chat_id, user_id, clock_out.isoformat(), session_date],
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
