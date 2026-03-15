"""
Google Calendar integration for Sean's scheduling system.
Uses OAuth2 for authentication -- first run opens browser for consent.
"""

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/calendar"]
CREDENTIALS_FILE = Path(__file__).parent / "credentials.json"
TOKEN_FILE = Path(__file__).parent / ".google_token.json"
DEFAULT_TIMEZONE = "Europe/Zurich"
_TZ_CONFIG_FILE = Path(__file__).parent / "digest_config.json"


def _get_timezone():
    """Get IANA timezone from config, falling back to default."""
    if _TZ_CONFIG_FILE.exists():
        try:
            config = json.loads(_TZ_CONFIG_FILE.read_text())
            return config.get("timezone", DEFAULT_TIMEZONE)
        except (json.JSONDecodeError, KeyError):
            pass
    return DEFAULT_TIMEZONE


def _local_offset_str():
    """Get the local UTC offset as a string like '+01:00' or '-07:00'."""
    offset = datetime.now(timezone.utc).astimezone().utcoffset()
    total_seconds = int(offset.total_seconds())
    sign = "+" if total_seconds >= 0 else "-"
    hours, remainder = divmod(abs(total_seconds), 3600)
    minutes = remainder // 60
    return f"{sign}{hours:02d}:{minutes:02d}"


def authenticate():
    """Authenticate and return Google Calendar service."""
    creds = None

    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None
        if not creds or not creds.valid:
            if not CREDENTIALS_FILE.exists():
                print(f"Error: {CREDENTIALS_FILE} not found.")
                print("Download it from Google Cloud Console > Credentials.")
                raise FileNotFoundError(str(CREDENTIALS_FILE))

            flow = InstalledAppFlow.from_client_secrets_file(
                str(CREDENTIALS_FILE), SCOPES
            )
            creds = flow.run_local_server(
                port=8400,
                open_browser=True,
                timeout_seconds=120,
            )

        TOKEN_FILE.write_text(creds.to_json())

    service = build("calendar", "v3", credentials=creds)
    return service


def list_events(service=None, start_date=None, end_date=None, max_results=50):
    """List calendar events in a date range."""
    if service is None:
        service = authenticate()
    if start_date is None:
        start_date = datetime.now().replace(hour=0, minute=0, second=0)
    if end_date is None:
        end_date = start_date + timedelta(days=7)

    offset = _local_offset_str()
    time_min = start_date.isoformat() + offset
    time_max = end_date.isoformat() + offset

    result = service.events().list(
        calendarId="primary",
        timeMin=time_min,
        timeMax=time_max,
        maxResults=max_results,
        singleEvents=True,
        orderBy="startTime",
    ).execute()

    return result.get("items", [])


def create_event(service, subject, start, end, description="", busy=False):
    """Create a calendar event.

    busy: if True, shows as opaque (busy). If False, transparent (free).
    """
    event_body = {
        "summary": subject,
        "start": {
            "dateTime": start.strftime("%Y-%m-%dT%H:%M:%S"),
            "timeZone": _get_timezone(),
        },
        "end": {
            "dateTime": end.strftime("%Y-%m-%dT%H:%M:%S"),
            "timeZone": _get_timezone(),
        },
        "transparency": "opaque" if busy else "transparent",
    }
    if description:
        event_body["description"] = description

    result = service.events().insert(calendarId="primary", body=event_body).execute()
    print(f"  Created: {subject} ({start.strftime('%a %d %b %H:%M')})")
    return result


def create_events_bulk(service, events):
    """Create multiple events. Each event is a dict with keys:
    subject, start (datetime), end (datetime), description (str), busy (bool)
    """
    created = []
    for event in events:
        result = create_event(
            service,
            subject=event["subject"],
            start=event["start"],
            end=event["end"],
            description=event.get("description", ""),
            busy=event.get("busy", False),
        )
        created.append(result)
    print(f"\nCreated {len(created)} events.")
    return created


def delete_event(service, event_id):
    """Delete a calendar event by ID."""
    service.events().delete(calendarId="primary", eventId=event_id).execute()


def clear_schedule_events(service, start_date, end_date):
    """Clear all schedule-generated events in a date range."""
    prefixes = [
        "Morning Routine", "Reading Time", "Lunch", "DEEP WORK",
        "Walk", "Tea Break", "Break", "AISC Work", "Flex",
        "Dinner", "Wind-Down", "Lights Out", "Room Tidying",
        "Weekly Review", "Duolingo",
    ]
    events = list_events(service, start_date, end_date, max_results=200)

    deleted = 0
    for event in events:
        summary = event.get("summary", "")
        for prefix in prefixes:
            if summary.startswith(prefix):
                print(f"  Deleting: {summary}")
                delete_event(service, event["id"])
                deleted += 1
                break

    print(f"Cleared {deleted} schedule events.")
    return deleted


def test_connection():
    """Test by listing the next 7 days of events."""
    print("Authenticating with Google Calendar...\n")
    service = authenticate()
    print("Connected!\n")

    events = list_events(service)
    if not events:
        print("No events found in the next 7 days.")
    for event in events:
        start = event["start"].get("dateTime", event["start"].get("date"))
        print(f"  {start[:16]}  {event.get('summary', '(no title)')}")
    print(f"\nTotal: {len(events)} events")


if __name__ == "__main__":
    test_connection()
