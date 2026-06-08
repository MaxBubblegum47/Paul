# ZoneIn

A Telegram bot that tells you exactly when to clock out of work.

## What it does

- One-time setup: tell the bot your working hours and lunch break duration
- Every morning, use `/clockin` (or `/clockin HH:MM`) to register your start time
- The bot calculates your clock-out time and **sends you a notification** the moment it's time to leave
- All user data is stored in an **encrypted SQLite database** — safe for multiple users

## Commands

| Command | Description |
|---|---|
| `/start` | Welcome message & schedule summary |
| `/clockin` | Clock in now — bot calculates and notifies clock-out |
| `/clockin HH:MM` | Clock in at a specific time |
| `/cancel` | Cancel the pending clock-out notification |
| `/status` | View your current schedule and pending notification |
| `/config` | Change your work schedule settings |
| `/reset` | Delete all your data |
| `/help` | Show all commands |

## Setup

### 1. Create the bot

Talk to [@BotFather](https://t.me/BotFather) on Telegram and create a new bot. Copy the token.

### 2. Generate an encryption key

```bash
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep this key secret and back it up — losing it means losing access to all stored data.

### 3. Configure environment

```bash
cp .env.example .env
# Edit .env and fill in BOT_TOKEN and ENCRYPTION_KEY
```

### 4a. Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r src/requirements.txt
python src/main.py
```

### 4b. Run with Docker

```bash
docker compose up -d
```

## Stack

- [pyTelegramBotAPI](https://github.com/eternnoir/pyTelegramBotAPI) — Telegram bot library
- [APScheduler](https://apscheduler.readthedocs.io/) — clock-out notification scheduling (persisted across restarts)
- [cryptography](https://cryptography.io/) — Fernet encryption for user data at rest
- SQLite — lightweight embedded database
