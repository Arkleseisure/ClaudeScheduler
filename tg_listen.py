"""Watch tg_inbox.json for unread messages. Blocks until one arrives.

Used by Claude Code sessions to receive Telegram messages via the router.
Creates/refreshes the session lock so the router knows Claude is online.

Usage:
    python tg_listen.py          # Block until unread message exists, then exit (wake-up only)
    python tg_listen.py lock     # Just create/refresh the session lock
    python tg_listen.py unlock   # Remove the session lock
    python tg_listen.py check    # Non-blocking: print unread messages, mark read
"""

import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).parent
SESSION_LOCK = BASE_DIR / "tg_session.lock"
INBOX_FILE = BASE_DIR / "tg_inbox.json"


def create_lock():
    """Create/refresh the session lock."""
    lock = {"created": datetime.now().isoformat(), "pid": "claude-code"}
    SESSION_LOCK.write_text(json.dumps(lock))


def remove_lock():
    """Remove the session lock."""
    SESSION_LOCK.unlink(missing_ok=True)


def get_unread():
    """Get unread messages from inbox."""
    if not INBOX_FILE.exists():
        return []
    try:
        inbox = json.loads(INBOX_FILE.read_text())
    except (json.JSONDecodeError, ValueError):
        return []
    return [m for m in inbox if not m.get("read", False)]


def mark_read():
    """Mark all inbox messages as read."""
    if not INBOX_FILE.exists():
        return
    try:
        inbox = json.loads(INBOX_FILE.read_text())
        for m in inbox:
            m["read"] = True
        INBOX_FILE.write_text(json.dumps(inbox, indent=2))
    except (json.JSONDecodeError, ValueError):
        pass


def wait_for_message(timeout=300, poll_interval=2):
    """Block until an unread message exists or timeout. Does NOT read or mark."""
    create_lock()
    elapsed = 0
    while elapsed < timeout:
        if get_unread():
            print("WAKE")  # Signal only — Claude should use 'check' to read
            return True
        time.sleep(poll_interval)
        elapsed += poll_interval
        if elapsed % 300 == 0:
            create_lock()
    return False


def check():
    """Non-blocking check for unread messages. Prints but does NOT mark read.

    Safe to call from hooks — won't consume messages.
    Use 'read' command to explicitly mark messages as read.
    """
    create_lock()
    unread = get_unread()
    if unread:
        for m in unread:
            print(f"[{m.get('time', '?')}] {m['text']}")
    # No output if nothing unread


def peek():
    """Non-blocking peek at unread messages. Prints but does NOT mark read."""
    unread = get_unread()
    if unread:
        for m in unread:
            print(f"[{m.get('time', '?')}] {m['text']}")
    else:
        print("(no unread)")


def read_and_mark():
    """Read unread messages, print them, and mark as read. For explicit use."""
    create_lock()
    unread = get_unread()
    if unread:
        for m in unread:
            print(f"[{m.get('time', '?')}] {m['text']}")
        mark_read()
        print(f"--- {len(unread)} message(s) marked read ---")
    else:
        print("(no unread)")


if __name__ == "__main__":
    if len(sys.argv) >= 2:
        cmd = sys.argv[1]
        if cmd == "lock":
            create_lock()
            print("Session lock created")
        elif cmd == "unlock":
            remove_lock()
            print("Session lock removed")
        elif cmd == "check":
            check()
        elif cmd == "peek":
            peek()
        elif cmd == "read":
            read_and_mark()
        else:
            print(f"Unknown command: {cmd}")
    else:
        # Default: block until unread message exists, then exit.
        # Does NOT read or mark messages — just a wake-up signal.
        # Claude should call 'check' after being woken to read all messages.
        while True:
            if wait_for_message(timeout=300):
                break
