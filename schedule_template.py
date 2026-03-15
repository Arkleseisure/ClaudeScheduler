"""Template-based weekly schedule generator.

Used by Claude during Sunday reviews to generate the coming week's schedule.
Sean provides overrides in conversation; Claude calls generate_week() with them.

Usage (from Claude Code):
    from schedule_template import generate_week, push_week, preview_week

    # Generate default week
    events = generate_week(date(2026, 3, 9))

    # Generate with overrides
    events = generate_week(date(2026, 3, 9), overrides={
        "skip": [("wed", "work_1"), ("thu", "walk")],
        "relabel": {("mon", "work_1"): "Instrumental Convergence"},
        "add": [{"day": "thu", "start": "15:00", "end": "15:30",
                 "title": "1-1 with Alex", "busy": True}],
        "remove_meetings": ["bluedot_agi"],  # e.g. course ended
    })

    # Preview before pushing
    preview_week(events)

    # Push to Google Calendar
    push_week(events)
"""

import json
from datetime import datetime, date, timedelta, time
from pathlib import Path
from google_calendar import authenticate, create_event, list_events, clear_schedule_events

def _day_end_hour():
    """Night owl boundary: times before this hour are treated as previous day."""
    try:
        config = json.loads((Path(__file__).parent / "digest_config.json").read_text())
        return config.get("day_end_hour", 6)
    except Exception:
        return 6


# ============================================================
# DAILY TEMPLATE
# ============================================================
# Each block: (id, start_time, end_time, title, description, busy)
# Times are (hour, minute) tuples. busy=True for real meetings.

DEFAULT_DAY = [
    ("reading",   (10, 30), (12, 30), "Reading Time",
     "Curated reading: LessWrong, Alignment Forum, AI news, backlog", False),
    ("lunch",     (12, 30), (13, 30), "Lunch", "", False),
    ("work_1",    (14,  0), (15, 30), "Work Block 1",
     "90-min deep work block", False),
    ("walk",      (15, 30), (16, 15), "Walk",
     "30-45 min, catch sun before mountain shadow", False),
    ("tea",       (16, 15), (16, 45), "Tea Break", "", False),
    ("work_2",    (17,  0), (18, 30), "Work Block 2",
     "90-min work block", False),
    ("dinner",    (19,  0), (20,  0), "Dinner", "", False),
    ("work_3",    (20, 30), (22,  0), "Work Block 3",
     "90-min work block (or family/social)", False),
    ("mgmt",      (22,  0), (23,  0), "Management Block",
     "Admin, schedule review, Claude chat, overflow work", False),
    ("duolingo",  (23,  0), (23, 30), "Duolingo", "", False),
    ("work_4",    (23, 30), ( 1,  0), "Work Block 4",
     "90-min late work block", False),
    ("journal",   ( 1, 30), ( 2,  0), "Journaling",
     "Alignment thoughts, day review, capture ideas", False),
    ("reading_pm",( 2,  0), ( 2, 30), "Reading (Wind-Down)",
     "Physical book, no screens", False),
]

# Friday: BlueDot AGI Strategy 20:00-22:00 replaces work_3,
# but management block at 22:00 absorbs the transition naturally.
FRIDAY_OVERRIDES = {}

# ============================================================
# DUOLINGO ROTATION
# ============================================================

DUOLINGO_LANGS = {
    0: "Czech",     # Monday
    1: "German",    # Tuesday
    2: "Italian",   # Wednesday
    3: "Czech",     # Thursday
    4: "Spanish",   # Friday
    5: "German",    # Saturday
    6: "Italian",   # Sunday
}

# ============================================================
# FIXED WEEKLY MEETINGS
# ============================================================
# (id, weekday 0=Mon, start, end, title, description, end_date or None)

FIXED_MEETINGS = [
    ("bluedot_project", 0, (11,  0), (12,  0),
     "BlueDot Project Meeting", "Facilitation",
     date(2026, 4, 13)),  # 6 weeks from Mar 9

    ("bluedot_tech_tue", 1, (13, 30), (15, 30),
     "BlueDot Technical", "Facilitation",
     date(2026, 3, 31)),  # ~4 weeks remaining

    ("aisc_meeting", 3, (13,  0), (15,  0),
     "AISC Meeting", "Weekly group meeting",
     date(2026, 4, 27)),  # ends at final presentations

    ("bluedot_agi", 4, (20,  0), (22,  0),
     "BlueDot AGI Strategy", "Facilitation",
     date(2026, 3, 27)),  # ~3 weeks remaining

    ("bluedot_tech_sat", 5, (16,  0), (18,  0),
     "BlueDot Technical", "Facilitation",
     date(2026, 3, 31)),  # ~4 weeks remaining
]


# ============================================================
# GENERATION
# ============================================================

def _time_to_dt(d, t):
    """Combine a date and (hour, minute) tuple.

    Times before day_end_hour are treated as next-day (post-midnight blocks).
    """
    if t[0] < _day_end_hour():
        return datetime.combine(d + timedelta(days=1), time(t[0], t[1]))
    return datetime.combine(d, time(t[0], t[1]))


def _get_day_blocks(weekday, week_start):
    """Get the template blocks for a specific weekday, with day-specific adjustments."""
    day_date = week_start + timedelta(days=weekday)
    lang = DUOLINGO_LANGS.get(weekday, "Czech")
    is_friday = weekday == 4

    blocks = []
    for block_id, start, end, title, desc, busy in DEFAULT_DAY:
        # Apply Friday overrides
        if is_friday and block_id in FRIDAY_OVERRIDES:
            start, end, title, desc, busy = FRIDAY_OVERRIDES[block_id]

        # Insert language into Duolingo title
        if block_id == "duolingo":
            title = title.replace("{lang}", lang) if "{lang}" in title else f"Duolingo ({lang})"

        # Sunday WB4 is always Weekly Review + Schedule
        if weekday == 6 and block_id == "work_4":
            title = "Weekly Review + Schedule"
            desc = "Run /week: review past week's adherence, then generate next week's schedule"

        blocks.append({
            "id": block_id,
            "day": weekday,
            "date": day_date,
            "start": _time_to_dt(day_date, start),
            "end": _time_to_dt(day_date, end),
            "title": title,
            "description": desc,
            "busy": busy,
        })

    return blocks


def _get_meetings(weekday, week_start):
    """Get fixed meetings for a specific weekday, respecting end dates."""
    day_date = week_start + timedelta(days=weekday)
    meetings = []

    for mid, mday, start, end, title, desc, end_date in FIXED_MEETINGS:
        if mday != weekday:
            continue
        if end_date and day_date > end_date:
            continue  # Meeting series has ended

        meetings.append({
            "id": mid,
            "day": weekday,
            "date": day_date,
            "start": _time_to_dt(day_date, start),
            "end": _time_to_dt(day_date, end),
            "title": title,
            "description": desc,
            "busy": True,
        })

    return meetings


    # Blocks that are naturally short — don't drop these when trimmed
SHORT_BLOCKS = {"tea", "duolingo", "journal", "reading_pm", "lunch", "walk"}


def _trim_around_meetings(block, meetings, min_duration_min=45):
    """Trim a template block around meetings. Returns list of 0-2 trimmed blocks.

    If a meeting partially overlaps, keeps the non-overlapping portion(s)
    as long as they're at least min_duration_min minutes.
    """
    remaining = [(block["start"], block["end"])]

    for m in meetings:
        new_remaining = []
        for start, end in remaining:
            if start >= m["end"] or end <= m["start"]:
                # No overlap
                new_remaining.append((start, end))
            else:
                # Overlap — keep portions before and after meeting
                if start < m["start"]:
                    new_remaining.append((start, m["start"]))
                if end > m["end"]:
                    new_remaining.append((m["end"], end))
        remaining = new_remaining

    # Filter by minimum duration (short blocks like tea/duolingo are exempt)
    is_short_block = block["id"] in SHORT_BLOCKS
    result = []
    for start, end in remaining:
        duration = (end - start).total_seconds() / 60
        if duration >= min_duration_min or (is_short_block and duration >= 15):
            trimmed = dict(block)
            trimmed["start"] = start
            trimmed["end"] = end
            if start != block["start"] or end != block["end"]:
                mins = int(duration)
                trimmed["title"] = f"{block['title']} ({mins}min)"
            result.append(trimmed)

    return result


def generate_week(week_start, overrides=None):
    """Generate a full week of events starting from week_start (a Monday date).

    Args:
        week_start: date object for the Monday of the week
        overrides: dict with optional keys:
            "skip": list of (day_name, block_id) to remove
                    e.g. [("wed", "work_1"), ("thu", "walk")]
            "relabel": dict of (day_name, block_id) -> new title
                    e.g. {("mon", "work_1"): "Instrumental Convergence"}
            "add": list of event dicts with day, start, end, title, busy
                    e.g. [{"day": "thu", "start": "15:00", "end": "15:30",
                           "title": "1-1 with Alex", "busy": True}]
            "remove_meetings": list of meeting IDs to skip
                    e.g. ["bluedot_agi"]
            "skip_days": list of day names to skip entirely
                    e.g. ["sat", "sun"]

    Returns:
        list of event dicts ready for push_week()
    """
    if overrides is None:
        overrides = {}

    day_names = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    skip_set = set(overrides.get("skip", []))
    relabel = overrides.get("relabel", {})
    extra_events = overrides.get("add", [])
    remove_meetings = set(overrides.get("remove_meetings", []))
    skip_days = set(overrides.get("skip_days", []))

    all_events = []

    for weekday in range(7):
        day_name = day_names[weekday]
        if day_name in skip_days:
            continue

        # Get template blocks and meetings
        blocks = _get_day_blocks(weekday, week_start)
        meetings = [m for m in _get_meetings(weekday, week_start)
                    if m["id"] not in remove_meetings]

        # Remove skipped blocks
        blocks = [b for b in blocks if (day_name, b["id"]) not in skip_set]

        # Apply relabels
        for b in blocks:
            key = (day_name, b["id"])
            if key in relabel:
                b["title"] = relabel[key]

        # Trim template blocks around meetings (keeps partial blocks)
        for b in blocks:
            trimmed = _trim_around_meetings(b, meetings)
            all_events.extend(trimmed)
        all_events.extend(meetings)

    # Add extra events
    day_name_to_num = {n: i for i, n in enumerate(day_names)}
    for ev in extra_events:
        day_num = day_name_to_num.get(ev["day"], 0)
        day_date = week_start + timedelta(days=day_num)

        start_parts = [int(x) for x in ev["start"].split(":")]
        end_parts = [int(x) for x in ev["end"].split(":")]

        all_events.append({
            "id": "custom",
            "day": day_num,
            "date": day_date,
            "start": _time_to_dt(day_date, tuple(start_parts)),
            "end": _time_to_dt(day_date, tuple(end_parts)),
            "title": ev["title"],
            "description": ev.get("description", ""),
            "busy": ev.get("busy", True),
        })

    # Sort by start time
    all_events.sort(key=lambda e: e["start"])
    return all_events


def preview_week(events):
    """Print a human-readable preview of the week's events."""
    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    current_day = None

    lines = []
    for e in events:
        day = e["start"].strftime("%a %d %b")
        if day != current_day:
            current_day = day
            lines.append(f"\n  {day}")
            lines.append(f"  {'─' * 40}")

        start = e["start"].strftime("%H:%M")
        end = e["end"].strftime("%H:%M")
        busy = " [BUSY]" if e["busy"] else ""
        lines.append(f"  {start}-{end}  {e['title']}{busy}")

    header = f"Schedule: {events[0]['start'].strftime('%d %b')} - {events[-1]['start'].strftime('%d %b %Y')}"
    lines.insert(0, header)
    lines.append(f"\n  Total events: {len(events)}")

    return "\n".join(lines)


def push_week(events, clear_existing=False):
    """Push events to Google Calendar.

    Args:
        events: list from generate_week()
        clear_existing: if True, clears template events for the week first
    """
    service = authenticate()

    if clear_existing and events:
        # Clear the week range
        week_start = events[0]["start"].replace(hour=0, minute=0)
        week_end = events[-1]["end"].replace(hour=23, minute=59)
        clear_schedule_events(service, week_start, week_end)

    created = 0
    for e in events:
        create_event(
            service,
            subject=e["title"],
            start=e["start"],
            end=e["end"],
            description=e.get("description", ""),
            busy=e["busy"],
        )
        created += 1

    print(f"Created {created} events on Google Calendar.")
    return created
