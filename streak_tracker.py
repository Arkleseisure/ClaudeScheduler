"""Schedule adherence tracker.

Compares planned schedule (from schedule_template.py) against actual calendar
events to measure how closely Sean sticks to his intended routine.

Usage:
    python streak_tracker.py checkin          # Interactive daily check-in
    python streak_tracker.py status           # Show current streak & stats
    python streak_tracker.py history [days]   # Show recent history
    python streak_tracker.py telegram         # Send status via Telegram
"""

import json
import sys
from datetime import datetime, timedelta, date
from pathlib import Path

from google_calendar import authenticate as gc_auth, list_events
from daily_digest import load_telegram_config, send_telegram_message

TRACKER_FILE = Path(__file__).parent / ".streak_data.json"

# Schedule blocks to track (id, label, typical start, typical end)
# These match schedule_template.py DEFAULT_DAY
TRACKABLE_BLOCKS = [
    ("reading", "Reading", "10:30", "12:30"),
    ("work_1", "Work Block 1", "14:00", "15:30"),
    ("walk", "Walk", "15:30", "16:15"),
    ("work_2", "Work Block 2", "17:00", "18:30"),
    ("work_3", "Work Block 3", "20:30", "22:00"),
    ("duolingo", "Duolingo", "23:00", "23:30"),
    ("work_4", "Work Block 4", "23:30", "01:00"),
    ("journal", "Journaling", "01:30", "02:00"),
]

ADHERENCE_THRESHOLD = 0.7  # 70% to count as a "good" day for streak


def _load_data():
    if TRACKER_FILE.exists():
        return json.loads(TRACKER_FILE.read_text())
    return {"days": {}, "streak": 0, "best_streak": 0}


def _save_data(data):
    TRACKER_FILE.write_text(json.dumps(data, indent=2))


def _get_calendar_events(day):
    """Get calendar events for a specific date."""
    service = gc_auth()
    start = datetime.combine(day, datetime.min.time())
    end = start + timedelta(days=1)
    return list_events(service, start, end, max_results=50)


def _check_block_in_calendar(block_id, block_label, events):
    """Check if a scheduled block appears to have happened based on calendar."""
    label_lower = block_label.lower()
    for e in events:
        summary = (e.get("summary") or "").lower()
        if label_lower in summary or block_id in summary:
            return True
    return None  # Can't determine from calendar alone


def checkin(day=None):
    """Interactive daily check-in. Ask about each block."""
    if day is None:
        day = date.today()

    day_str = day.isoformat()
    data = _load_data()

    if day_str in data["days"]:
        existing = data["days"][day_str]
        print(f"Already have data for {day_str} ({existing['adherence']:.0%} adherence)")
        resp = input("Overwrite? [y/N] ").strip().lower()
        if resp != "y":
            return

    print(f"\nDaily Check-in: {day.strftime('%A %d %B')}")
    print("For each block, enter: y (did it), n (skipped/drifted), j (justified skip), s (skip tracking)")
    print()

    results = {}
    done_count = 0
    tracked_count = 0

    for block_id, label, start, end in TRACKABLE_BLOCKS:
        resp = input(f"  {label} ({start}-{end}): ").strip().lower()
        if resp == "s":
            continue
        tracked_count += 1
        if resp == "y":
            results[block_id] = "done"
            done_count += 1
        elif resp == "j":
            results[block_id] = "justified"
            done_count += 1  # Justified skips count as adherent
        else:
            results[block_id] = "missed"

    adherence = done_count / max(tracked_count, 1)

    # Optional notes
    notes = input("\nNotes (optional): ").strip()

    day_data = {
        "date": day_str,
        "blocks": results,
        "adherence": adherence,
        "tracked": tracked_count,
        "done": done_count,
        "notes": notes,
    }

    data["days"][day_str] = day_data

    # Update streak
    _update_streak(data)
    _save_data(data)

    print(f"\nAdherence: {adherence:.0%} ({done_count}/{tracked_count} blocks)")
    print(f"Streak: {data['streak']} days | Best: {data['best_streak']} days")

    if adherence >= ADHERENCE_THRESHOLD:
        print("Good day!")
    else:
        missed = [bid for bid, status in results.items() if status == "missed"]
        if missed:
            labels = {bid: lab for bid, lab, _, _ in TRACKABLE_BLOCKS}
            print(f"Missed: {', '.join(labels.get(b, b) for b in missed)}")


def _update_streak(data):
    """Recalculate current streak from day data."""
    days = data["days"]
    if not days:
        data["streak"] = 0
        return

    # Sort days and count backwards from most recent
    sorted_dates = sorted(days.keys(), reverse=True)
    streak = 0

    for i, day_str in enumerate(sorted_dates):
        day_data = days[day_str]
        if day_data.get("adherence", 0) >= ADHERENCE_THRESHOLD:
            # Check it's consecutive (or the first one)
            if i == 0:
                streak = 1
            else:
                prev_date = date.fromisoformat(sorted_dates[i - 1])
                curr_date = date.fromisoformat(day_str)
                if (prev_date - curr_date).days == 1:
                    streak += 1
                else:
                    break
        else:
            if i == 0:
                streak = 0
            break

    data["streak"] = streak
    data["best_streak"] = max(data.get("best_streak", 0), streak)


def status():
    """Show current streak and recent stats."""
    data = _load_data()
    days = data.get("days", {})

    if not days:
        print("No data yet. Run 'checkin' to start tracking.")
        return

    streak = data.get("streak", 0)
    best = data.get("best_streak", 0)

    # Last 7 days average
    sorted_dates = sorted(days.keys(), reverse=True)
    recent = sorted_dates[:7]
    recent_adherence = [days[d].get("adherence", 0) for d in recent]
    avg = sum(recent_adherence) / len(recent_adherence)

    lines = [
        f"Current streak: {streak} days",
        f"Best streak: {best} days",
        f"Last {len(recent)} days avg: {avg:.0%}",
        "",
    ]

    # Show last 7 days
    for day_str in recent:
        d = days[day_str]
        adh = d.get("adherence", 0)
        marker = "+" if adh >= ADHERENCE_THRESHOLD else "-"
        day_name = date.fromisoformat(day_str).strftime("%a %d")
        notes = f" — {d['notes']}" if d.get("notes") else ""
        lines.append(f"  {marker} {day_name}: {adh:.0%} ({d['done']}/{d['tracked']}){notes}")

    print("\n".join(lines))
    return "\n".join(lines)


def history(n_days=14):
    """Show extended history."""
    data = _load_data()
    days = data.get("days", {})
    sorted_dates = sorted(days.keys(), reverse=True)[:n_days]

    if not sorted_dates:
        print("No data yet.")
        return

    print(f"\nAdherence History (last {len(sorted_dates)} days):\n")
    for day_str in sorted_dates:
        d = days[day_str]
        adh = d.get("adherence", 0)
        bar_len = int(adh * 20)
        bar = "#" * bar_len + "." * (20 - bar_len)
        day_name = date.fromisoformat(day_str).strftime("%a %d %b")
        print(f"  {day_name}  [{bar}] {adh:.0%}")


def send_status_telegram():
    """Send current status via Telegram."""
    data = _load_data()
    days = data.get("days", {})

    if not days:
        text = "No streak data yet. Start tracking with a check-in!"
    else:
        streak = data.get("streak", 0)
        best = data.get("best_streak", 0)
        sorted_dates = sorted(days.keys(), reverse=True)
        recent = sorted_dates[:7]
        recent_adh = [days[d].get("adherence", 0) for d in recent]
        avg = sum(recent_adh) / len(recent_adh)

        lines = [
            f"Schedule Adherence Tracker",
            f"Streak: {streak} days (best: {best})",
            f"7-day avg: {avg:.0%}",
            "",
        ]
        for day_str in recent:
            d = days[day_str]
            adh = d.get("adherence", 0)
            icon = "+" if adh >= ADHERENCE_THRESHOLD else "-"
            day_name = date.fromisoformat(day_str).strftime("%a %d")
            lines.append(f"  {icon} {day_name}: {adh:.0%}")

        text = "\n".join(lines)

    send_telegram_message(text)
    print("Sent to Telegram.")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage:")
        print("  python streak_tracker.py checkin          # Daily check-in")
        print("  python streak_tracker.py checkin yesterday # Check in for yesterday")
        print("  python streak_tracker.py status           # Current streak")
        print("  python streak_tracker.py history [days]   # Extended history")
        print("  python streak_tracker.py telegram         # Send status via Telegram")
        sys.exit(0)

    cmd = sys.argv[1]

    if cmd == "checkin":
        if len(sys.argv) >= 3 and sys.argv[2] == "yesterday":
            checkin(date.today() - timedelta(days=1))
        else:
            checkin()
    elif cmd == "status":
        status()
    elif cmd == "history":
        n = int(sys.argv[2]) if len(sys.argv) >= 3 else 14
        history(n)
    elif cmd == "telegram":
        send_status_telegram()
    else:
        print(f"Unknown command: {cmd}")
