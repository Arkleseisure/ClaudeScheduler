"""
Telegram command bot for Sean's scheduling system.
Polls for messages and handles commands.
Run as: python telegram_bot.py
"""

import json
import time
import sys
import requests
from datetime import datetime, timedelta
from pathlib import Path

from daily_digest import (
    load_telegram_config, send_telegram_message,
    generate_digest, _load_backlog, _save_backlog,
)
from google_calendar import authenticate as gc_auth, list_events, create_event, delete_event

CONFIG_FILE = Path(__file__).parent / "digest_config.json"


def _day_end_hour():
    try:
        return json.loads(CONFIG_FILE.read_text()).get("day_end_hour", 6)
    except Exception:
        return 6


def get_updates(token, offset=None):
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    params = {"timeout": 30}  # Long polling
    if offset:
        params["offset"] = offset
    resp = requests.get(url, params=params)
    resp.raise_for_status()
    return resp.json().get("result", [])


def send(text, token=None, chat_id=None):
    """Send a message, handling markdown errors gracefully."""
    result = send_telegram_message(text, token, chat_id)
    if result is None:
        # Retry without markdown if it failed
        if token is None or chat_id is None:
            t, c = load_telegram_config()
            token = token or t
            chat_id = chat_id or c
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        requests.post(url, json={"chat_id": chat_id, "text": text})


def handle_message(text, token, chat_id):
    """Route a message to the right handler."""
    text = text.strip()
    lower = text.lower()

    if lower == "help":
        send(HELP_TEXT, token, chat_id)

    elif lower == "schedule" or lower == "today":
        handle_schedule(token, chat_id)

    elif lower.startswith("schedule "):
        handle_schedule(token, chat_id, date_str=text[9:].strip())

    elif lower == "digest":
        handle_digest(token, chat_id)

    elif lower == "digest debug":
        handle_digest_debug(token, chat_id)

    elif lower == "digest resend":
        handle_digest_resend(token, chat_id)

    elif lower == "backlog":
        handle_backlog(token, chat_id)

    elif lower.startswith("add backlog "):
        handle_add_backlog(text[12:], token, chat_id)

    elif lower.startswith("prepend backlog "):
        handle_add_backlog(text[16:], token, chat_id, position=0)

    elif lower.startswith("insert backlog "):
        handle_insert_backlog(text[15:], token, chat_id)

    elif lower.startswith("add event "):
        handle_add_event(text[10:], token, chat_id)

    elif lower.startswith("replace event "):
        handle_replace_event(text[14:], token, chat_id)

    elif lower.startswith("move backlog "):
        handle_move_backlog(text[13:], token, chat_id)

    elif lower.startswith("remove backlog "):
        handle_remove_backlog(text[15:], token, chat_id)

    elif lower.startswith("remove event "):
        handle_remove_event(text[13:], token, chat_id)

    else:
        send("Didn't recognise that command. Send 'help' for options.", token, chat_id)


HELP_TEXT = """Commands:

schedule - Show today's remaining events
schedule [YYYY-MM-DD] or [DD/MM] - Show events for a date
digest - Send today's reading digest
digest debug - Show scoring/budget breakdown
digest resend - Clear seen posts and resend
backlog - Show reading backlog

add backlog [title] | [url] - Add to end of backlog
prepend backlog [title] | [url] - Add to front of backlog
insert backlog [position] [title] | [url] - Insert at position
move backlog [from] [to] - Move item to new position
remove backlog [number] - Remove item by number

add event [HH:MM-HH:MM] [title] - Add event today (free)
add event [HH:MM-HH:MM] [title]! - Add busy event (or append 'busy')
add event [YYYY-MM-DD] [HH:MM-HH:MM] [title] - Add event on date
replace event [old title] | [HH:MM-HH:MM] [new title] - Replace an event today
remove event [title] - Remove an event today by title match

help - Show this message

Any other message will be forwarded to Claude if a session is active, or queued for the next session."""


def handle_schedule(token, chat_id, date_str=None):
    """Show events for today or a given date."""
    try:
        service = gc_auth()
        if date_str:
            try:
                day = datetime.strptime(date_str, "%Y-%m-%d")
            except ValueError:
                try:
                    day = datetime.strptime(date_str, "%d/%m")
                    day = day.replace(year=datetime.now().year)
                except ValueError:
                    send("Date format: YYYY-MM-DD or DD/MM", token, chat_id)
                    return
            start = day.replace(hour=0, minute=0, second=0)
            end = day + timedelta(days=1, hours=_day_end_hour())
        else:
            start = datetime.now()
            end = start.replace(hour=0, minute=0, second=0) + timedelta(days=1, hours=_day_end_hour())

        events = list_events(service, start, end, max_results=20)

        if not events:
            label = date_str if date_str else "today"
            send(f"No events for {label}.", token, chat_id)
            return

        lines = [f"Schedule ({start.strftime('%a %d %b')}):"]
        for e in events:
            start = e["start"].get("dateTime", "")
            if start:
                t = start[11:16]
            else:
                t = "all day"
            lines.append(f"  {t}  {e.get('summary', '?')}")

        send("\n".join(lines), token, chat_id)
    except Exception as e:
        send(f"Error fetching schedule: {e}", token, chat_id)


def handle_digest(token, chat_id):
    """Send the reading digest."""
    try:
        digest_text, _ = generate_digest()
        send(digest_text, token, chat_id)
    except Exception as e:
        send(f"Error generating digest: {e}", token, chat_id)


def handle_digest_debug(token, chat_id):
    """Show digest debug breakdown."""
    try:
        from daily_digest import (
            fetch_recent_posts, fetch_alignment_forum_posts,
            score_post, _load_state, _get_reading_budget_mins, _adjusted_read_time,
        )

        state = _load_state()
        seen = set(state.get("seen_ids", []))
        budget, n_meetings = _get_reading_budget_mins()

        lw = fetch_recent_posts(days=2, min_karma=30)
        af = fetch_alignment_forum_posts(days=3, min_karma=10)
        all_posts = {p.get("_id"): p for p in lw + af}

        new_posts = {k: v for k, v in all_posts.items() if k not in seen}
        seen_posts = {k: v for k, v in all_posts.items() if k in seen}

        lines = [f"Digest Debug\n"]
        lines.append(f"Budget: {budget} min ({n_meetings} busy events)")
        lines.append(f"Seen IDs: {len(seen)}")
        lines.append(f"Fetched: {len(all_posts)} (LW: {len(lw)}, AF: {len(af)})")
        lines.append(f"New: {len(new_posts)}, Already seen: {len(seen_posts)}\n")

        if new_posts:
            scored = sorted(
                [(score_post(p), p) for p in new_posts.values()],
                key=lambda x: x[0], reverse=True,
            )
            lines.append("New posts (score | read time | title):")
            for s, p in scored:
                rt = _adjusted_read_time(p)
                karma = p.get("baseScore", 0)
                lines.append(f"  {s:.0f} | {rt}min | {p.get('title', '?')[:50]} ({karma} karma)")

        if seen_posts:
            lines.append(f"\nFiltered as seen:")
            for p in list(seen_posts.values())[:5]:
                lines.append(f"  {p.get('title', '?')[:50]}")
            if len(seen_posts) > 5:
                lines.append(f"  ...and {len(seen_posts) - 5} more")

        send("\n".join(lines), token, chat_id)
    except Exception as e:
        send(f"Debug error: {e}", token, chat_id)


def handle_digest_resend(token, chat_id):
    """Clear seen IDs and resend digest."""
    try:
        from daily_digest import _load_state, _save_state, generate_digest

        state = _load_state()
        old_count = len(state.get("seen_ids", []))
        state["seen_ids"] = []
        _save_state(state)

        digest_text, items = generate_digest()
        send(digest_text, token, chat_id)
        send(f"(Cleared {old_count} seen IDs, resent digest with {len(items)} items)", token, chat_id)
    except Exception as e:
        send(f"Resend error: {e}", token, chat_id)


def handle_backlog(token, chat_id):
    """Show the reading backlog."""
    backlog = _load_backlog()
    items = backlog.get("items", [])
    if not items:
        send("Backlog is empty.", token, chat_id)
        return

    lines = [f"Reading backlog ({len(items)} items):"]
    for i, item in enumerate(items[:15], 1):  # Cap at 15 to avoid message limit
        lines.append(f"  {i}. {item['title']}")
    if len(items) > 15:
        lines.append(f"  ... and {len(items) - 15} more")

    send("\n".join(lines), token, chat_id)


def handle_add_backlog(text, token, chat_id, position=None):
    """Add item to backlog. Format: title | url"""
    parts = text.split("|", 1)
    title = parts[0].strip()
    url = parts[1].strip() if len(parts) > 1 else ""

    if not title:
        send("Usage: add backlog [title] | [url]", token, chat_id)
        return

    backlog = _load_backlog()
    item = {
        "title": title,
        "url": url,
        "source": "telegram",
        "added": datetime.now().isoformat(),
    }

    if position is not None:
        backlog["items"].insert(position, item)
        send(f"Added to position {position + 1}: {title}", token, chat_id)
    else:
        backlog["items"].append(item)
        send(f"Added to backlog: {title}", token, chat_id)

    _save_backlog(backlog)


def handle_insert_backlog(text, token, chat_id):
    """Insert at position. Format: [number] title | url"""
    parts = text.split(None, 1)
    if len(parts) < 2:
        send("Usage: insert backlog [position] [title] | [url]", token, chat_id)
        return

    try:
        position = int(parts[0]) - 1  # 1-indexed for user
        handle_add_backlog(parts[1], token, chat_id, position=max(0, position))
    except ValueError:
        send("Position must be a number. Usage: insert backlog 3 [title] | [url]", token, chat_id)


def handle_remove_backlog(text, token, chat_id):
    """Remove backlog item by number."""
    try:
        num = int(text.strip()) - 1
        backlog = _load_backlog()
        items = backlog.get("items", [])
        if 0 <= num < len(items):
            removed = items.pop(num)
            _save_backlog(backlog)
            send(f"Removed: {removed['title']}", token, chat_id)
        else:
            send(f"Invalid number. Backlog has {len(items)} items.", token, chat_id)
    except ValueError:
        send("Usage: remove backlog [number]", token, chat_id)


def handle_move_backlog(text, token, chat_id):
    """Move backlog item from one position to another. E.g. 'move backlog 7 2'."""
    try:
        parts = text.strip().split()
        if len(parts) != 2:
            send("Usage: move backlog [from] [to]", token, chat_id)
            return
        from_pos = int(parts[0]) - 1
        to_pos = int(parts[1]) - 1
        backlog = _load_backlog()
        items = backlog.get("items", [])
        if not (0 <= from_pos < len(items)) or not (0 <= to_pos < len(items)):
            send(f"Invalid positions. Backlog has {len(items)} items.", token, chat_id)
            return
        item = items.pop(from_pos)
        items.insert(to_pos, item)
        _save_backlog(backlog)
        send(f"Moved '{item['title']}' from #{from_pos+1} to #{to_pos+1}", token, chat_id)
    except ValueError:
        send("Usage: move backlog [from] [to]", token, chat_id)


def handle_add_event(text, token, chat_id):
    """Add calendar event. Formats:
    HH:MM-HH:MM title
    YYYY-MM-DD HH:MM-HH:MM title
    Append ! to title or add 'busy' keyword to mark as busy (opaque).
    """
    parts = text.split(None, 2)
    if len(parts) < 2:
        send("Usage: add event [HH:MM-HH:MM] [title]\nAdd ! or 'busy' to mark as busy.", token, chat_id)
        return

    try:
        date = datetime.now().date()
        if "-" in parts[0] and ":" not in parts[0]:
            # Date provided: YYYY-MM-DD HH:MM-HH:MM title
            date = datetime.strptime(parts[0], "%Y-%m-%d").date()
            time_range = parts[1]
            title = parts[2] if len(parts) > 2 else "Event"
        else:
            # No date: HH:MM-HH:MM title
            time_range = parts[0]
            title = " ".join(parts[1:])

        # Check for busy flag: trailing ! or 'busy' keyword
        busy = False
        if title.endswith("!"):
            busy = True
            title = title[:-1].rstrip()
        elif title.lower().endswith(" busy"):
            busy = True
            title = title[:-5].rstrip()

        start_str, end_str = time_range.split("-")
        start = datetime.combine(date, datetime.strptime(start_str, "%H:%M").time())
        end = datetime.combine(date, datetime.strptime(end_str, "%H:%M").time())

        service = gc_auth()
        create_event(service, title, start, end, busy=busy)
        status = " (busy)" if busy else " (free)"
        send(f"Created: {title}{status} ({start.strftime('%a %d %b %H:%M')}-{end.strftime('%H:%M')})", token, chat_id)

    except Exception as e:
        send(f"Error: {e}\nUsage: add event [HH:MM-HH:MM] [title]\nAdd ! or 'busy' to mark as busy.", token, chat_id)


def handle_replace_event(text, token, chat_id):
    """Replace an event today. Format: old title | HH:MM-HH:MM new title"""
    parts = text.split("|", 1)
    if len(parts) < 2:
        send("Usage: replace event [old title] | [HH:MM-HH:MM] [new title]", token, chat_id)
        return

    old_title = parts[0].strip().lower()
    new_parts = parts[1].strip().split(None, 1)

    try:
        service = gc_auth()
        today_start = datetime.now().replace(hour=0, minute=0, second=0)
        today_end = datetime.now().replace(hour=23, minute=59, second=59)
        events = list_events(service, today_start, today_end, max_results=50)

        # Find matching event
        matched = None
        for e in events:
            if old_title in e.get("summary", "").lower():
                matched = e
                break

        if not matched:
            send(f"No event found matching '{old_title}' today.", token, chat_id)
            return

        # Parse new time and title
        time_range = new_parts[0]
        new_title = new_parts[1] if len(new_parts) > 1 else matched.get("summary", "Event")
        start_str, end_str = time_range.split("-")
        date = datetime.now().date()
        start = datetime.combine(date, datetime.strptime(start_str, "%H:%M").time())
        end = datetime.combine(date, datetime.strptime(end_str, "%H:%M").time())

        # Delete old, create new
        delete_event(service, matched["id"])
        create_event(service, new_title, start, end)
        send(f"Replaced '{matched.get('summary')}' with '{new_title}' ({start.strftime('%H:%M')}-{end.strftime('%H:%M')})", token, chat_id)

    except Exception as e:
        send(f"Error: {e}", token, chat_id)


def handle_remove_event(text, token, chat_id):
    """Remove an event today by title match. Format: remove event [title fragment]"""
    search = text.strip().lower()
    if not search:
        send("Usage: remove event [title or part of title]", token, chat_id)
        return

    try:
        service = gc_auth()
        today_start = datetime.now().replace(hour=0, minute=0, second=0)
        today_end = datetime.now().replace(hour=23, minute=59, second=59)
        events = list_events(service, today_start, today_end, max_results=50)

        matched = None
        for e in events:
            if search in e.get("summary", "").lower():
                matched = e
                break

        if not matched:
            send(f"No event found matching '{search}' today.", token, chat_id)
            return

        delete_event(service, matched["id"])
        send(f"Removed: {matched.get('summary')}", token, chat_id)

    except Exception as e:
        send(f"Error: {e}", token, chat_id)


def main():
    """Main polling loop.

    WARNING: This should NOT run alongside tg_router.py.
    The router imports handle_message() directly — only one script should call getUpdates.
    """
    # Guard: refuse to start if the router is running
    heartbeat_file = Path(__file__).parent / ".tg_router_heartbeat"
    if heartbeat_file.exists():
        from datetime import datetime as _dt
        try:
            last = _dt.fromisoformat(heartbeat_file.read_text().strip())
            if (_dt.now() - last).total_seconds() < 120:
                print("ERROR: tg_router.py is running (heartbeat <2min old).")
                print("The router handles all message polling. This bot's polling loop is disabled.")
                print("The router imports handle_message() from this file — no need to run separately.")
                sys.exit(1)
        except Exception:
            pass

    token, chat_id = load_telegram_config()
    if not token or not chat_id:
        print("Telegram not configured. Run daily_digest.py setup first.")
        sys.exit(1)

    print(f"Bot started. Listening for messages...")
    send("Bot is online. Send 'help' for commands.", token, chat_id)

    offset = None
    while True:
        try:
            updates = get_updates(token, offset)
            for update in updates:
                offset = update["update_id"] + 1
                msg = update.get("message", {})
                text = msg.get("text", "")
                msg_chat_id = msg.get("chat", {}).get("id")

                if text and msg_chat_id == chat_id:
                    print(f"[{datetime.now().strftime('%H:%M')}] Received: {text}")
                    handle_message(text, token, chat_id)

        except requests.exceptions.ReadTimeout:
            continue
        except KeyboardInterrupt:
            print("\nBot stopped.")
            break
        except Exception as e:
            print(f"Error: {e}")
            time.sleep(5)


if __name__ == "__main__":
    main()
