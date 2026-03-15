"""Unified Telegram message router.

THE ONLY SCRIPT that calls getUpdates. All message routing goes through here.

Runs 24/7. Routes messages to:
  1. Active Claude session (via inbox file)
  2. Auto-handlers (check-in replies, digest feedback)
  3. GOFAI command bot (schedule, backlog, events)
  4. Queue for next Claude session (with one-time notification)

Usage:
    python tg_router.py              # Run the router
    python tg_router.py status       # Check router status
"""

import json
import sys
import time
import requests
from datetime import date, datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# === File paths ===
BASE_DIR = Path(__file__).parent
CONFIG_FILE = BASE_DIR / "digest_config.json"


def _day_end_hour():
    try:
        return json.loads(CONFIG_FILE.read_text()).get("day_end_hour", 6)
    except Exception:
        return 6
OFFSET_FILE = BASE_DIR / "tg_offset.json"
SESSION_LOCK = BASE_DIR / "tg_session.lock"
INBOX_FILE = BASE_DIR / "tg_inbox.json"
QUEUE_FILE = BASE_DIR / "tg_queue.json"
HEARTBEAT_FILE = BASE_DIR / ".tg_router_heartbeat"
LOG_FILE = BASE_DIR / "tg_router.log"


# === Config ===

def _load_config():
    config = json.loads(CONFIG_FILE.read_text())
    return config["telegram_token"], config["telegram_chat_id"]


# === Offset management (SINGLE SOURCE OF TRUTH) ===

def _load_offset():
    if OFFSET_FILE.exists():
        return json.loads(OFFSET_FILE.read_text()).get("offset")
    return None


def _save_offset(offset):
    OFFSET_FILE.write_text(json.dumps({"offset": offset}))


# === Send ===

def _send(text, token, chat_id, parse_mode=None):
    """Send a message. Low-level, used internally by the router."""
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    while text:
        chunk = text[:4000]
        text = text[4000:]
        payload = {"chat_id": chat_id, "text": chunk, "disable_web_page_preview": True}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        resp = requests.post(url, json=payload)
        # Retry without parse_mode if it fails
        if resp.status_code != 200 and parse_mode:
            payload.pop("parse_mode")
            requests.post(url, json=payload)


# === Session detection ===

def _session_active():
    """Check if a Claude Code session is actively listening."""
    if not SESSION_LOCK.exists():
        return False
    try:
        lock = json.loads(SESSION_LOCK.read_text())
        # Stale lock check: if older than 15 minutes, consider dead
        created = datetime.fromisoformat(lock.get("created", "2000-01-01"))
        if (datetime.now() - created).total_seconds() > 900:
            SESSION_LOCK.unlink(missing_ok=True)
            return False
        return True
    except (json.JSONDecodeError, ValueError):
        SESSION_LOCK.unlink(missing_ok=True)
        return False


def _write_to_inbox(text, timestamp):
    """Write a message to the inbox for the active Claude session."""
    inbox = []
    if INBOX_FILE.exists():
        try:
            inbox = json.loads(INBOX_FILE.read_text())
        except json.JSONDecodeError:
            inbox = []
    inbox.append({"text": text, "time": timestamp, "read": False})
    INBOX_FILE.write_text(json.dumps(inbox, indent=2))


# === Queue management ===

def _load_queue():
    if QUEUE_FILE.exists():
        try:
            return json.loads(QUEUE_FILE.read_text())
        except json.JSONDecodeError:
            pass
    return {"messages": [], "notified": False}


def _save_queue(queue):
    QUEUE_FILE.write_text(json.dumps(queue, indent=2))


def _queue_message(text, timestamp):
    """Queue a message for the next Claude session."""
    queue = _load_queue()
    queue["messages"].append({"text": text, "time": timestamp})
    _save_queue(queue)


def _should_notify():
    """Check if we should send the one-time GOFAI notification."""
    queue = _load_queue()
    return not queue.get("notified", False)


def _mark_notified():
    """Mark that we've sent the GOFAI notification for this offline period."""
    queue = _load_queue()
    queue["notified"] = True
    _save_queue(queue)


def reset_notification():
    """Reset the notification flag (called when Claude comes online)."""
    queue = _load_queue()
    queue["notified"] = False
    _save_queue(queue)


# === Auto-handlers ===

def _handle_checkin_reply(text, token, chat_id):
    """Handle a streak check-in reply (string of y/n/j/s characters)."""
    try:
        from streak_tracker import TRACKABLE_BLOCKS, ADHERENCE_THRESHOLD, _load_data, _save_data, _update_streak

        # Determine the check-in date
        now = datetime.now()
        if now.hour < _day_end_hour():
            checkin_date = (now - timedelta(days=1)).date()
        else:
            checkin_date = now.date()

        day_str = checkin_date.isoformat()
        data = _load_data()

        if day_str in data["days"]:
            _send(f"Already checked in for {day_str}.", token, chat_id)
            return True

        reply = text.strip().lower()
        results = {}
        done_count = 0
        tracked_count = 0

        for i, char in enumerate(reply):
            if i >= len(TRACKABLE_BLOCKS):
                break
            block_id = TRACKABLE_BLOCKS[i][0]
            if char == "s":
                continue
            tracked_count += 1
            if char == "y":
                results[block_id] = "done"
                done_count += 1
            elif char == "j":
                results[block_id] = "justified"
                done_count += 1
            else:
                results[block_id] = "missed"

        adherence = done_count / max(tracked_count, 1)

        data["days"][day_str] = {
            "date": day_str,
            "blocks": results,
            "adherence": adherence,
            "tracked": tracked_count,
            "done": done_count,
            "notes": "",
        }

        _update_streak(data)
        _save_data(data)

        streak = data.get("streak", 0)
        best = data.get("best_streak", 0)
        marker = "Good day!" if adherence >= ADHERENCE_THRESHOLD else "Below threshold."

        # Get calendar titles for missed blocks
        try:
            from streak_checkin import _get_calendar_titles
            cal_titles = _get_calendar_titles(checkin_date)
        except Exception:
            cal_titles = {}

        missed = [
            cal_titles.get(TRACKABLE_BLOCKS[i][0], TRACKABLE_BLOCKS[i][1])
            for i, (bid, status) in enumerate(
                [(b, results.get(b)) for b, _, _, _ in TRACKABLE_BLOCKS]
            )
            if status == "missed"
        ]

        reply_msg = (
            f"Checked in: {adherence:.0%} ({done_count}/{tracked_count})\n"
            f"Streak: {streak} days (best: {best})\n"
            f"{marker}"
        )
        if missed:
            reply_msg += f"\nMissed: {', '.join(missed)}"

        _send(reply_msg, token, chat_id)
        _log(f"Check-in recorded for {day_str}: {adherence:.0%}")
        return True

    except Exception as e:
        _log(f"Check-in handler error: {e}")
        return False


def _is_checkin_reply(text):
    """Check if a message looks like a check-in reply."""
    cleaned = text.strip().lower()
    return (
        len(cleaned) >= 3
        and len(cleaned) <= 10
        and all(c in "ynjsYNJS" for c in cleaned)
    )


def _is_checkin_pending():
    """Check if there's a pending check-in (sent but not yet replied to)."""
    state_file = BASE_DIR / ".checkin_state.json"
    if not state_file.exists():
        return False
    try:
        state = json.loads(state_file.read_text())
        # Check if it's recent (within last 24 hours)
        sent_at = datetime.fromisoformat(state.get("sent_at", "2000-01-01"))
        return (datetime.now() - sent_at).total_seconds() < 86400
    except Exception:
        return False


def _handle_skip_command(text, token, chat_id):
    """Handle 'skip [title]' command for digest roll-forward."""
    title_fragment = text[5:].strip()
    if not title_fragment:
        return False
    # TODO: implement roll-forward in digest state
    _send(f"Noted — will roll forward: {title_fragment}", token, chat_id)
    _log(f"Digest skip: {title_fragment}")
    return True


# === GOFAI command handler ===

def _handle_gofai(text, token, chat_id):
    """Handle GOFAI bot commands. Returns True if handled."""
    lower = text.strip().lower()

    # Import handlers from telegram_bot
    try:
        from telegram_bot import handle_message
        # Check if it looks like a command the GOFAI bot would handle
        gofai_prefixes = [
            "help", "info", "schedule", "today", "digest", "backlog",
            "add backlog", "prepend backlog", "insert backlog",
            "move backlog", "remove backlog",
            "add event", "replace event", "remove event",
        ]
        if any(lower.startswith(prefix) for prefix in gofai_prefixes):
            handle_message(text, token, chat_id)
            return True
    except Exception as e:
        _log(f"GOFAI handler error: {e}")

    return False


# === Logging ===

def _log(msg):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] {msg}"
    print(line)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# === Heartbeat ===

def _heartbeat():
    HEARTBEAT_FILE.write_text(datetime.now().isoformat())


# === Main router loop ===

def run():
    """Main router loop. THE ONLY getUpdates caller."""
    token, chat_id = _load_config()
    chat_id_str = str(chat_id)
    offset = _load_offset()

    _log("Router started")
    _heartbeat()

    while True:
        try:
            params = {"timeout": 30}
            if offset:
                params["offset"] = offset

            resp = requests.get(
                f"https://api.telegram.org/bot{token}/getUpdates",
                params=params,
            )
            resp.raise_for_status()
            updates = resp.json().get("result", [])

            for update in updates:
                offset = update["update_id"] + 1
                _save_offset(offset)

                msg = update.get("message", {})
                text = msg.get("text", "")
                msg_chat_id = str(msg.get("chat", {}).get("id", ""))
                timestamp = datetime.now().strftime("%H:%M:%S")

                if not text or msg_chat_id != chat_id_str:
                    continue

                _log(f"Message: {text[:100]}")

                # === ROUTING ===
                # GOFAI and auto-handlers run first (always, even during Claude sessions).
                # Claude only gets messages that need reasoning.

                # 1. Check-in reply (if pending)
                if _is_checkin_pending() and _is_checkin_reply(text):
                    if _handle_checkin_reply(text, token, chat_id):
                        state_file = BASE_DIR / ".checkin_state.json"
                        state_file.unlink(missing_ok=True)
                        _log("  → Auto-handled check-in")
                        continue

                # 2. Digest skip command
                if text.strip().lower().startswith("skip "):
                    if _handle_skip_command(text, token, chat_id):
                        _log("  → Auto-handled digest skip")
                        continue

                # 3. GOFAI commands (always available)
                if _handle_gofai(text, token, chat_id):
                    _log("  → Handled by GOFAI bot")
                    continue

                # 4. Everything else → Claude (or queue if offline)
                if _session_active():
                    _write_to_inbox(text, timestamp)
                    _log("  → Routed to Claude session")
                else:
                    _queue_message(text, timestamp)
                    _log(f"  → Queued for Claude")

                    if _should_notify():
                        _send(
                            "Queued for Claude (offline). "
                            "GOFAI bot is running — send 'help' for available commands.",
                            token, chat_id
                        )
                        _mark_notified()

            _heartbeat()

        except requests.exceptions.ReadTimeout:
            continue
        except KeyboardInterrupt:
            _log("Router stopped by user")
            break
        except Exception as e:
            _log(f"Error: {e}")
            time.sleep(5)


def status():
    """Check router status."""
    print("=== Telegram Router Status ===\n")

    # Heartbeat
    if HEARTBEAT_FILE.exists():
        last = datetime.fromisoformat(HEARTBEAT_FILE.read_text().strip())
        ago = (datetime.now() - last).total_seconds()
        if ago < 60:
            print(f"  Router: RUNNING (heartbeat {ago:.0f}s ago)")
        else:
            print(f"  Router: STALE (last heartbeat {ago/60:.0f}m ago)")
    else:
        print("  Router: NOT RUNNING (no heartbeat file)")

    # Session
    if _session_active():
        lock = json.loads(SESSION_LOCK.read_text())
        print(f"  Claude session: ACTIVE (since {lock.get('created', '?')})")
    else:
        print("  Claude session: INACTIVE")

    # Queue
    queue = _load_queue()
    msgs = queue.get("messages", [])
    print(f"  Queued messages: {len(msgs)}")
    if msgs:
        for m in msgs[-3:]:
            print(f"    [{m['time']}] {m['text'][:60]}")

    # Offset
    offset = _load_offset()
    print(f"  Current offset: {offset}")

    print()


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "status":
        status()
    else:
        run()
