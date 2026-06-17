# ZoneIn

A Telegram bot that tracks your work hours, notifies you when it's time to clock out, and keeps a monthly log across multiple users and companies.

## What it does

- **Setup once per user:** name, company, daily work hours, lunch break, and optional monthly target
- **Clock in** every morning — the bot calculates your expected clock-out time and schedules a notification
- **Clock out manually** at any time — records the exact clock-out timestamp and actual hours worked
- If you don't clock out manually, the **scheduled notification auto-records the clock-out time** so the data is always complete
- **Monthly tracking** — see how many hours you still owe before the month ends, adjusted for holidays
- **Holiday management** — mark days off to automatically reduce your monthly target
- **Personal reports** — day-by-day breakdown with clock-in/out times, actual vs scheduled hours
- **Admin analytics** — global and per-company stats, plus CSV export with full timestamps for external analysis
- All sensitive data stored in an **encrypted SQLite database** (Fernet encryption at rest); timestamps and dates are plaintext for efficient querying

## Commands

### Daily use

| Command | Description |
|---|---|
| `/clockin` | Clock in now — calculates clock-out time and schedules a notification |
| `/clockin HH:MM` | Clock in at a specific time |
| `/clockout` | Clock out manually — logs actual hours worked |
| `/cancel` | Cancel the pending clock-out notification |
| `/status` | Your schedule + today's notification + monthly remaining |
| `/progress` | Full monthly hours breakdown and daily average needed |
| `/report` | Personal stats: days worked, total hours, recent sessions |

### Holidays

| Command | Description |
|---|---|
| `/holiday` | Mark today as a holiday (deducts daily hours from monthly target) |
| `/holiday YYYY-MM-DD` | Mark a specific date as a holiday |
| `/unholiday` | Remove today's holiday |
| `/unholiday YYYY-MM-DD` | Remove a specific holiday |
| `/holidays` | List all holidays this month |

### Settings

| Command | Description |
|---|---|
| `/start` | Welcome message and schedule summary |
| `/config` | Change your work schedule settings |
| `/reset` | Delete all your data |
| `/help` | Show all commands |

### Admin only

These commands are only available to the user whose Telegram ID is set as `ADMIN_ID` in `.env`.

| Command | Description |
|---|---|
| `/admin` | Global stats: active users, hours logged, breakdown by company |
| `/admin company NAME` | Drill into a specific company |
| `/export` | Download a decrypted CSV of all sessions for the current month |
| `/export YYYY MM` | Export a specific month |

## Quick buttons

The bot shows a persistent keyboard at the bottom of the chat:

```
[ ⏰ Clock In ]  [ 🏁 Clock Out ]
[  📋 Status  ]  [   ❓ Help    ]
```

## Setup

### 1. Create the bot

Talk to [@BotFather](https://t.me/BotFather) on Telegram and create a new bot. Copy the token.

### 2. Generate an encryption key

```bash
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep this key secret and back it up — losing it means all stored data becomes unreadable.

### 3. Find your Telegram user ID (for admin access)

Message [@userinfobot](https://t.me/userinfobot) on Telegram — it replies with your numeric ID.

### 4. Configure environment

```bash
cp .env.example .env
# Fill in BOT_TOKEN, ENCRYPTION_KEY, and optionally ADMIN_ID
```

`.env` reference:

```env
BOT_TOKEN=...           # from @BotFather
ENCRYPTION_KEY=...      # generated in step 2
DB_PATH=data/zonein.db  # path inside the container
ADMIN_ID=               # your Telegram user ID (optional)
```

### 5a. Run with Docker (recommended)

```bash
./deploy.sh
```

This builds the image, stops any running instance, starts the container, and tails the logs.

After the first run, use plain Docker commands:

```bash
docker start zonein    # start
docker stop zonein     # stop
docker logs -f zonein  # live logs
```

> **Note:** `docker compose` requires the Compose plugin. If it's not available (e.g. SteamOS), use `./deploy.sh` or plain `docker` commands instead.

### 5b. Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r src/requirements.txt
python src/main.py
```

## Data & encryption

All sensitive fields (name, company, work hours, session minutes) are encrypted with [Fernet](https://cryptography.io/) symmetric encryption using the `ENCRYPTION_KEY` from your `.env`.

Plaintext fields (needed for date queries): `user_id`, `date`, `clock_in` timestamp.

To export decrypted data for analysis, use the `/export` admin command — it sends a CSV directly to your Telegram chat.

## Stack

- [pyTelegramBotAPI](https://github.com/eternnoir/pyTelegramBotAPI) — Telegram bot library
- [APScheduler](https://apscheduler.readthedocs.io/) — clock-out notification scheduling, persisted across restarts
- [cryptography](https://cryptography.io/) — Fernet encryption for all user data at rest
- SQLite — lightweight embedded database, no server required
