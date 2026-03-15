"""Send streak tracker check-in prompt via Telegram at bedtime.

Scheduled to run at 01:30 daily via Windows Task Scheduler.
Sends a message listing today's blocks with calendar-aware titles.
Reply processing is handled by tg_router.py (NOT this script).

Usage:
    python streak_checkin.py          # Send check-in prompt
"""

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from tg_send import send_message
from streak_tracker import TRACKABLE_BLOCKS, _load_data

CONFIG_FILE = Path(__file__).parent / "digest_config.json"
STATE_FILE = Path(__file__).parent / ".checkin_state.json"


def _day_end_hour():
    try:
        return json.loads(CONFIG_FILE.read_text()).get("day_end_hour", 6)
    except Exception:
        return 6


def _get_calendar_titles(checkin_date):
    """Get calendar event titles for each trackable block's time slot."""
    try:
        from google_calendar import authenticate, list_events
        service = authenticate()
        start = datetime.combine(checkin_date, datetime.min.time())
        end = start + timedelta(days=2)
        events = list_events(service, start, end, max_results=50)
    except Exception:
        return {}

    titles = {}
    for block_id, label, start_str, end_str in TRACKABLE_BLOCKS:
        bh, bm = map(int, start_str.split(":"))
        eh, em = map(int, end_str.split(":"))

        if bh < 6:
            block_start = datetime.combine(checkin_date + timedelta(days=1), datetime.min.time().replace(hour=bh, minute=bm))
        else:
            block_start = datetime.combine(checkin_date, datetime.min.time().replace(hour=bh, minute=bm))

        if eh < 6:
            block_end = datetime.combine(checkin_date + timedelta(days=1), datetime.min.time().replace(hour=eh, minute=em))
        else:
            block_end = datetime.combine(checkin_date, datetime.min.time().replace(hour=eh, minute=em))

        for ev in events:
            ev_start_str = ev["start"].get("dateTime", "")
            if not ev_start_str:
                continue
            ev_start = datetime.fromisoformat(ev_start_str.replace("Z", "+00:00")).replace(tzinfo=None)
            ev_end_str = ev["end"].get("dateTime", "")
            ev_end = datetime.fromisoformat(ev_end_str.replace("Z", "+00:00")).replace(tzinfo=None)

            overlap_start = max(block_start, ev_start)
            overlap_end = min(block_end, ev_end)
            if overlap_start < overlap_end:
                overlap_mins = (overlap_end - overlap_start).total_seconds() / 60
                block_mins = (block_end - block_start).total_seconds() / 60
                if overlap_mins >= block_mins * 0.5:
                    ev_title = ev.get("summary", "")
                    if ev_title and ev_title != label:
                        titles[block_id] = ev_title
                    break

    return titles


def send_checkin():
    """Send the check-in prompt via Telegram."""
    # Before 06:00, check-in is for "yesterday" (Sean's day ends at 02:30)
    now = datetime.now()
    if now.hour < _day_end_hour():
        checkin_date = (now - timedelta(days=1)).date()
    else:
        checkin_date = now.date()

    day_str = checkin_date.isoformat()

    data = _load_data()
    if day_str in data["days"]:
        send_message(f"Already checked in for {day_str}.")
        return

    cal_titles = _get_calendar_titles(checkin_date)

    lines = []
    for i, (block_id, label, start, end) in enumerate(TRACKABLE_BLOCKS):
        title = cal_titles.get(block_id, label)
        suffix = " (last night)" if block_id == "journal" else ""
        lines.append(f"  {i+1}. {title}{suffix} ({start}-{end})")
    blocks_text = "\n".join(lines)

    msg = (
        f"Daily Check-in: {checkin_date.strftime('%A %d %B')}\n\n"
        f"{blocks_text}\n\n"
        f"Reply with one letter per block (in order), e.g. 'yynjysyy'\n"
        f"y=did it, n=missed, j=justified skip, s=skip tracking"
    )

    send_message(msg, parse_mode=None)

    # Save state so router knows we're waiting for a reply
    state = {"date": day_str, "sent_at": datetime.now().isoformat()}
    STATE_FILE.write_text(json.dumps(state))
    print(f"Check-in prompt sent for {day_str}")


if __name__ == "__main__":
    send_checkin()
