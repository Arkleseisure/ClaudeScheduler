# ClaudeScheduler

A personal infrastructure toolkit for AI-assisted daily management, built to work with [Claude Code](https://claude.com/claude-code). Manages your schedule, daily reading digest, habit tracking, and Telegram communication through a unified system.

## What It Does

- **Telegram Router** — Unified message routing between you and Claude Code sessions, with GOFAI command handlers for quick schedule/backlog management
- **Daily Digest** — Scrapes LessWrong and the Alignment Forum each morning, curates articles based on your reading budget (inferred from calendar), and delivers via Telegram
- **Schedule Management** — Template-based weekly schedule generation with Google Calendar integration
- **Streak Tracking** — Daily adherence tracking across schedule blocks with check-in prompts

## Architecture

```
tg_router.py          ← THE message hub (only getUpdates caller)
  ├── telegram_bot.py  ← GOFAI commands (schedule, backlog, events)
  ├── tg_send.py       ← All outbound messages
  ├── tg_listen.py     ← Claude Code session listener (lock/check/read modes)
  └── tg_heartbeat.py  ← Session lock keepalive

google_calendar.py     ← Google Calendar API (OAuth2)
schedule_template.py   ← Weekly schedule generator
daily_digest.py        ← LessWrong/AF scraper + Telegram delivery
streak_tracker.py      ← Schedule adherence tracking
streak_checkin.py      ← Nightly check-in prompt
```

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Telegram Bot

1. Create a bot via [@BotFather](https://t.me/botfather)
2. Get your chat ID (send a message to your bot, then check `https://api.telegram.org/bot<TOKEN>/getUpdates`)
3. Copy `digest_config.example.json` to `digest_config.json` and fill in your token and chat ID

### 3. Google Calendar

1. Create a project in [Google Cloud Console](https://console.cloud.google.com)
2. Enable the Google Calendar API
3. Create OAuth2 credentials (Desktop app) and download as `credentials.json`
4. Run `python google_calendar.py` to authenticate (opens browser)
5. **Important**: Publish your OAuth app from Testing to Production to avoid 7-day token expiry

### 4. Windows Task Scheduler (optional)

Set up automated tasks:
- `run_router.bat` — On login (keeps Telegram router running)
- `run_digest.bat` — Daily at your wake time (sends morning digest)
- `run_checkin.bat` — Daily at bedtime (sends check-in prompt)

### 5. Claude Code Integration

Add these to your Claude Code permission allowlist (`~/.claude/settings.json`):
```json
{
  "permissions": {
    "allow": [
      "Bash(python tg_listen.py *)",
      "Bash(python tg_listen.py)",
      "Bash(python tg_send.py *)",
      "Bash(python tg_heartbeat.py)"
    ]
  }
}
```

Then instruct Claude Code (via CLAUDE.md or similar) to start Telegram at the beginning of each session:
1. `python tg_listen.py lock` — create session lock
2. Start heartbeat as detached process
3. Drain `tg_queue.json` for offline messages
4. Run `python tg_listen.py` in background — wakes on new message
5. On session end: `python tg_listen.py unlock`

## Configuration

`digest_config.json`:
- `telegram_token` — Your bot token from BotFather
- `telegram_chat_id` — Your personal chat ID
- `timezone` — IANA timezone (e.g. `Europe/Zurich`, `America/Los_Angeles`)
- `day_end_hour` — Hour that defines "end of day" for night owls (e.g. `6` = 6am)

## Telegram Commands

Once running, you can message your bot:
- `help` — List commands
- `schedule` — Show today's schedule
- `backlog` — Show reading backlog
- `add backlog <item>` — Add to reading backlog
- `add event <name> <start> <end>` — Quick-add calendar event
- `digest` — Resend today's digest
- `digest debug` — Show digest debug info

## License

MIT
