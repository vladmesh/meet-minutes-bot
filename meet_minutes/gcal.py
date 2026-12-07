"""Optional Google Calendar lookup of the meeting and its Meet link.

Config:
  "calendar": {
    "token_file": "secrets/google-token.json",   # authorized-user JSON (google-auth), read-only scope is enough
    "calendar_id": "primary",
    "query": "Weekly sync",                       # text search, also matched against the event title
    "attendee_emails": ["someone@example.com"]    # optional: keep only events with one of these guests
  }
Needs the "calendar" extra: pip install 'meet-minutes-bot[calendar]'.
"""
from __future__ import annotations

import datetime as dt
import re

MEET_RE = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}")
SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]  # enough when creating a token for the bot


def pick_event(items: list[dict], query: str, attendee_emails: list[str] | None = None) -> dict | None:
    """First non-cancelled event whose title contains `query` (and, if given, has one of the guests)."""
    wanted = {e.lower() for e in attendee_emails or []}
    for ev in items:
        if ev.get("status") == "cancelled":
            continue
        if query.lower() not in (ev.get("summary") or "").lower():
            continue
        guests = {a.get("email", "").lower() for a in ev.get("attendees", [])}
        if wanted and not wanted & guests:
            continue
        return ev
    return None


def meet_link(ev: dict, fallback: str | None = None) -> str | None:
    """hangoutLink, a video entry point, a Meet URL in location/description, else `fallback`."""
    if ev.get("hangoutLink"):
        return ev["hangoutLink"]
    for ep in (ev.get("conferenceData") or {}).get("entryPoints", []):
        if ep.get("entryPointType") == "video" and "meet.google.com" in ep.get("uri", ""):
            return ep["uri"]
    m = MEET_RE.search((ev.get("location") or "") + " " + (ev.get("description") or ""))
    return m.group(0) if m else fallback


def find_event(cal: dict, now: dt.datetime) -> dict | None:
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    # Keep the scopes stored in the token (it may be shared with other tools and hold broader ones);
    # asking for a scope that was not granted, even a narrower one, fails the refresh.
    creds = Credentials.from_authorized_user_file(cal["token_file"])
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)
    res = service.events().list(
        calendarId=cal.get("calendar_id", "primary"),
        timeMin=(now - dt.timedelta(hours=1)).isoformat(), timeMax=(now + dt.timedelta(hours=3)).isoformat(),
        singleEvents=True, orderBy="startTime", q=cal["query"]).execute()
    return pick_event(res.get("items", []), cal["query"], cal.get("attendee_emails"))
