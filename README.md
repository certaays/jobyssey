# LinkedIn Job Search Telegram Bot

A lightweight Telegram bot for searching LinkedIn jobs on-demand and subscribing to automated job alerts. Built to run on a low-RAM VPS using `curl_cffi` (Chrome TLS impersonation), SQLite caching, and a rate-limited request queue.

## Features

- **On-demand search (`/search`)**: Search LinkedIn jobs with optional location filtering, backed by an SQLite cache.
- **Custom alerts (`/subscribe`)**: Subscribe to any query and receive DMs only when new jobs appear.
- **VPS-friendly**: No headless browser required; requests are serialized with a jittered delay to protect your IP.

## Commands

| Command | Description | Example |
|---|---|---|
| `/start`, `/help` | Show welcome message and usage | `/help` |
| `/search <query>` | Search jobs in default location | `/search business analyst` |
| `/search <query> \| <location>` | Search jobs in a specific location | `/search business analyst \| Jakarta` |
| `/subscribe <query>` | Subscribe to periodic job alerts | `/subscribe data analyst` |
| `/list` | List your active subscriptions | `/list` |
| `/unsubscribe <id>` | Remove a subscription by ID | `/unsubscribe 1` |

## Local Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and add your bot token from `@BotFather`:

```env
TELEGRAM_BOT_TOKEN=your_bot_token_here
DEFAULT_LOCATION=Indonesia
CACHE_TTL_MINUTES=45
ALERT_INTERVAL_MINUTES=60
DB_PATH=jobs_bot.db
```

Run the bot:

```bash
python bot.py
```

## VPS Deployment (`systemd`)

1. Clone the repo and complete the setup steps above on your VPS.
2. Create `/etc/systemd/system/jobbot.service` (replace `<your-user>` with your Linux username):

```ini
[Unit]
Description=LinkedIn Job Search Telegram Bot
After=network.target

[Service]
Type=simple
User=<your-user>
WorkingDirectory=/home/<your-user>/search-job-bot
ExecStart=/home/<your-user>/search-job-bot/.venv/bin/python bot.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

3. Enable and start the service:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now jobbot
sudo systemctl status jobbot
```

4. View live logs:

```bash
sudo journalctl -u jobbot -f
```

