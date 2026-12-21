#!/usr/bin/env python3
"""Generate the venue's subscribable iCalendar feed from its rendered shows pages."""
import argparse
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

SHOWS_URL = "https://www.allianzamphitheater.com/shows"
VENUE_NAME = "Allianz Amphitheater at Riverfront"
VENUE_ADDRESS = "350 Tredegar Street, Richmond, VA 23219"
ET = ZoneInfo("America/New_York")
DATE_IN_URL = re.compile(r"richmond-virginia-(\d{2})-(\d{2})-(\d{4})", re.I)
EVENT_IN_URL = re.compile(r"/event/([a-z0-9]+)(?:/|$)", re.I)
TIME_PATTERN = re.compile(r"@\s*(\d{1,2}:\d{2})\s*([AP]M)\b", re.I)
LIST_SELECTOR = 'a.chakra-linkbox__overlay[href]'
CALENDAR_SELECTOR = 'a[title][href]'

@dataclass(frozen=True)
class Listing:
    event_id: str
    name: str
    day: date
    url: str

@dataclass(frozen=True)
class Show:
    listing: Listing
    start: datetime

def parse_ticket_link(href):
    """Accept only actual local Ticketmaster events, not season-ticket promotions."""
    url = urlsplit(href)
    if url.scheme != "https" or url.hostname not in {"www.ticketmaster.com", "ticketmaster.com"}:
        return None
    event = EVENT_IN_URL.search(url.path)
    day = DATE_IN_URL.search(url.path)
    if not event or not day:
        raise ValueError(f"Unrecognized Ticketmaster event URL: {href}")
    month, day_of_month, year = map(int, day.groups())
    return event.group(1).upper(), date(year, month, day_of_month), urlunsplit(
        (url.scheme, url.netloc, url.path, "", "")
    )

def months_ahead(today, count):
    return {(today.year + (today.month - 1 + i) // 12, (today.month - 1 + i) % 12 + 1)
            for i in range(count)}

def parse_list(rows, today, months):
    result = {}
    for row in rows:
        name = row["text"].strip()
        if not name or "waitlist" in name.lower() or "season tickets" in name.lower():
            continue
        parsed = parse_ticket_link(row["href"])
        if parsed is None:
            # A new ticketing format should not silently remove a show.
            raise ValueError(f"Unrecognized show link: {name}: {row['href']}")
        event_id, day, url = parsed
        if day >= today and (day.year, day.month) in months:
            item = Listing(event_id, name, day, url)
            if event_id in result and result[event_id] != item:
                raise ValueError(f"Conflicting listings for {event_id}")
            result[event_id] = item
    if not result:
        raise ValueError("No upcoming concerts found; refusing to replace the published calendar")
    return result

def parse_calendar(rows, expected):
    found = {}
    for row in rows:
        url = urlsplit(row["href"])
        event = EVENT_IN_URL.search(url.path)
        if not event or event.group(1).upper() not in expected:
            continue
        event_id = event.group(1).upper()
        item = expected[event_id]
        parsed = parse_ticket_link(row["href"])
        if not parsed or parsed[1] != item.day:
            raise ValueError(f"Calendar date mismatch for {item.name}")
        match = TIME_PATTERN.search(row["title"] or "")
        if not match:
            raise ValueError(f"Missing start time for {item.name}")
        clock = datetime.strptime("".join(match.groups()).upper(), "%I:%M%p").time()
        show = Show(item, datetime.combine(item.day, clock, ET))
        if event_id in found and found[event_id] != show:
            raise ValueError(f"Conflicting times for {item.name}")
        found[event_id] = show
    if set(found) != set(expected):
        raise ValueError(f"Calendar did not contain all listed events; missing {sorted(set(expected)-set(found))}")
    return list(found.values())

def navigate(page, url):
    response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
    if response is None or not response.ok:
        raise RuntimeError(f"Could not load {url}: {response.status if response else 'no response'}")

def anchor_rows(page, selector):
    return page.locator(selector).evaluate_all("""links => links.map(a => ({
        href: a.href, text: a.textContent.trim(), title: a.getAttribute('title')
    }))""")

def scrape(page, today, months):
    navigate(page, SHOWS_URL)
    # The list initially displays Loading...; wait for actual hydrated event cards.
    page.locator(LIST_SELECTOR).first.wait_for(state="attached", timeout=45000)
    page.get_by_text("Loading...", exact=True).wait_for(state="hidden", timeout=45000)
    listings = parse_list(anchor_rows(page, LIST_SELECTOR), today, months)
    print(f"Discovered {len(listings)} upcoming concerts", flush=True)
    grouped = {}
    for item in listings.values():
        grouped.setdefault((item.day.year, item.day.month), {})[item.event_id] = item
    shows = []
    for (year, month), expected in sorted(grouped.items()):
        url = f"{SHOWS_URL}/calendar/{year}-{month:02d}"
        navigate(page, url)
        # The calendar grid itself is server-rendered before the event data arrives.
        # Wait for each independently discovered event and its start time.
        page.wait_for_function(r"""ids => ids.every(id =>
            [...document.querySelectorAll('a[title][href]')].some(a =>
                a.href.toUpperCase().includes('/EVENT/' + id) &&
                /@\\s*\\d{1,2}:\\d{2}\\s*[AP]M\\b/i.test(a.title)
            ))""", arg=list(expected), timeout=45000)
        batch = parse_calendar(anchor_rows(page, CALENDAR_SELECTOR), expected)
        shows.extend(batch)
        print(f"{year}-{month:02d}: {len(batch)} verified concerts", flush=True)
    if len(shows) != len(listings):
        raise RuntimeError("Show list and monthly calendars disagree")
    return sorted(shows, key=lambda s: (s.start, s.listing.event_id))

def ics_escape(value):
    return value.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n").replace(
        "\n", "\\n").replace(";", "\\;").replace(",", "\\,")

def fold(line):
    """RFC 5545 folds at 75 UTF-8 octets, never splitting a code point."""
    out, chunk, size = [], "", 0
    for char in line:
        n = len(char.encode("utf-8"))
        if size + n > 75:
            out.append(chunk)
            chunk, size = " ", 1
        chunk += char
        size += n
    out.append(chunk)
    return "\r\n".join(out)

def utc_stamp(dt):
    return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

def build_calendar(shows, now=None):
    if not shows:
        raise ValueError("Refusing to generate an empty calendar")
    now = now or datetime.now(timezone.utc)
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0",
        f"PRODID:-//{VENUE_NAME} Show Calendar//EN",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
        f"X-WR-CALDESC:{ics_escape('Concert schedule for ' + VENUE_NAME + ', Richmond VA')}",
        f"X-WR-CALNAME:{VENUE_NAME} Shows",
        "REFRESH-INTERVAL;VALUE=DURATION:P1D", "X-WR-TIMEZONE:America/New_York",
    ]
    for show in sorted(shows, key=lambda s: (s.start, s.listing.event_id)):
        item = show.listing
        # Preserve the prior feed's deterministic event UID convention.
        uid = uuid5(NAMESPACE_URL, f"{item.name}-{show.start.isoformat()}")
        lines += [
            "BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{utc_stamp(now)}",
            f"DTSTART:{utc_stamp(show.start)}",
            f"DTEND:{utc_stamp(show.start + timedelta(hours=3))}",
            f"SUMMARY:{ics_escape(item.name)}",
            f"LOCATION:{ics_escape(VENUE_NAME + ', ' + VENUE_ADDRESS)}",
            f"URL:{item.url}",
            "DESCRIPTION:" + ics_escape(f"Tickets: {item.url}\n\n{VENUE_NAME}\n{VENUE_ADDRESS}"),
            "END:VEVENT"
        ]
    lines.append("END:VCALENDAR")
    return ("\r\n".join(map(fold, lines)) + "\r\n").encode("utf-8")

def publish(shows, output):
    """Only replace the feed after every expected show was verified."""
    data = build_calendar(shows)
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp_path = Path(f.name)
            f.write(data)
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

def main():
    from playwright.sync_api import sync_playwright
    parser = argparse.ArgumentParser(description="Generate Allianz Amphitheater .ics")
    parser.add_argument("--months", type=int, default=12)
    parser.add_argument("--output", default="allianz_shows.ics")
    args = parser.parse_args()
    if args.months < 1:
        parser.error("--months must be positive")
    today = datetime.now(ET).date()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(locale="en-US")
            try:
                shows = scrape(page, today, months_ahead(today, args.months))
            finally:
                browser.close()
        publish(shows, args.output)
    except Exception as exc:
        print(f"ERROR: {exc}; previous calendar preserved", file=sys.stderr)
        return 1
    print(f"Published {len(shows)} verified events to {args.output}", flush=True)
    return 0

if __name__ == "__main__":
    sys.exit(main())
