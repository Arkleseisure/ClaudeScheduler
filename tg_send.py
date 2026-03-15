"""Unified Telegram send function.

All scripts that need to send Telegram messages should import from here.
This is the ONLY approved way to send messages.

Usage:
    from tg_send import send_message
    send_message("Hello Sean!")
"""

import json
import requests
from pathlib import Path

CONFIG_FILE = Path(__file__).parent / "digest_config.json"


def _load_config():
    config = json.loads(CONFIG_FILE.read_text())
    return config["telegram_token"], config["telegram_chat_id"]


def send_message(text, parse_mode="Markdown"):
    """Send a message to Sean via Telegram.

    Handles chunking for long messages and markdown fallback.
    """
    token, chat_id = _load_config()
    url = f"https://api.telegram.org/bot{token}/sendMessage"

    success = True
    while text:
        chunk = text[:4000]
        text = text[4000:]

        payload = {
            "chat_id": chat_id,
            "text": chunk,
            "disable_web_page_preview": True,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode

        resp = requests.post(url, json=payload)
        result = resp.json()

        # If markdown parsing fails, retry without it
        if not result.get("ok") and parse_mode:
            payload.pop("parse_mode")
            resp = requests.post(url, json=payload)
            result = resp.json()

        if not result.get("ok"):
            success = False

    return success


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        msg = " ".join(sys.argv[1:])
        ok = send_message(msg)
        if not ok:
            print("SEND FAILED", file=sys.stderr)
            sys.exit(1)
    else:
        print("Usage: python tg_send.py <message>", file=sys.stderr)
        sys.exit(1)
