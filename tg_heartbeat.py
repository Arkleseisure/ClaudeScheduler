"""Session lock heartbeat — keeps tg_session.lock fresh.

Writes the same format as tg_listen.py's create_lock() so the router
recognises the session as active.
"""
import json
import time
from datetime import datetime
from pathlib import Path

LOCK = Path(__file__).parent / "tg_session.lock"

while True:
    time.sleep(60)
    if LOCK.exists():
        LOCK.write_text(json.dumps({
            "created": datetime.now().isoformat(),
            "pid": "claude-code-heartbeat"
        }))
    else:
        break  # Lock removed = session ended
