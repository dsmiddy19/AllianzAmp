import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock
from allianz_calendar import (
    parse_list, parse_calendar, months_ahead, build_calendar, publish, scrape, Show, ET,
)

TODAY = date(2026, 12, 21)
MONTHS = months_ahead(TODAY, 12)
PREFIX = "https://www.ticketmaster.com/"
DATA = [
    ("Matchbox Twenty - 30", "matchbox-twenty-30-richmond-virginia-07-14-2027/event/01006541D68FD83E", "7:30PM"),
    ("Jason Isbell and the 400 Unit & Drive-By Truckers", "jason-isbell-and-the-400-unit-richmond-virginia-07-24-2027/event/01006569B08296F4", "7:00PM"),
    ("Russell Dickerson: Summer Smackdown Tour", "russell-dickerson-summer-smackdown-tour-richmond-virginia-08-20-2027/event/010065788E72472A", "7:00PM"),
]
ROWS = [dict(text=name, href=PREFIX+path+"?preferredOfferProvider=LN", title=name+" @ "+clock)
        for name, path, clock in DATA]
PROMO = dict(text="2027 PREMIUM SEASON TICKETS WAITLIST", href="https://premium.livenation.com/3847", title=None)

class CalendarTests(unittest.TestCase):
    def test_live_markup_fixture(self):
        listings = parse_list(ROWS+[PROMO], TODAY, MONTHS)
        shows = parse_calendar(ROWS, listings)
        self.assertEqual(3, len(shows))
        self.assertEqual(19, shows[0].start.hour)
        self.assertEqual(30, shows[0].start.minute)
        data = build_calendar(shows, datetime(2026,12,21,tzinfo=timezone.utc))
        self.assertEqual(3, data.count(b"BEGIN:VEVENT"))
        self.assertIn(b"DTSTART:20270714T233000Z", data)
        self.assertIn(b"UID:6f20f7a9-a674-54ca-bfe1-a5c4a216b59f", data)
        self.assertTrue(all(len(line) <= 75 for line in data.split(b"\r\n")))

    def test_no_empty_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"feed.ics"
            path.write_bytes(b"previous good feed")
            with self.assertRaises(ValueError):
                publish([], path)
            self.assertEqual(path.read_bytes(), b"previous good feed")

    def test_partial_calendar_fails(self):
        listings = parse_list(ROWS+[PROMO], TODAY, MONTHS)
        with self.assertRaisesRegex(ValueError, "missing"):
            parse_calendar(ROWS[:2], listings)

    def test_missing_time_fails(self):
        listings = parse_list(ROWS, TODAY, MONTHS)
        with self.assertRaisesRegex(ValueError, "Missing start time"):
            parse_calendar([dict(ROWS[0], title="No time"), *ROWS[1:]], listings)

    def test_empty_list_fails(self):
        with self.assertRaisesRegex(ValueError, "No upcoming concerts"):
            parse_list([PROMO], TODAY, MONTHS)

    def test_unknown_ticketing_format_fails(self):
        with self.assertRaisesRegex(ValueError, "Unrecognized show link"):
            parse_list(ROWS + [dict(text="New show", href="https://example.com/show")], TODAY, MONTHS)

    def test_scraper_waits_for_every_discovered_id(self):
        page = Mock()
        page.goto.return_value.ok = True
        page.locator.return_value.evaluate_all.side_effect = [ROWS+[PROMO], ROWS[:2], ROWS[2:]]
        shows = scrape(page, TODAY, MONTHS)
        self.assertEqual(3, len(shows))
        self.assertEqual(2, page.wait_for_function.call_count)
        self.assertIn(r"\b", page.wait_for_function.call_args.args[0])
        self.assertEqual(2, len(page.wait_for_function.call_args_list[0].kwargs["arg"]))
        self.assertEqual(1, len(page.wait_for_function.call_args_list[1].kwargs["arg"]))

if __name__ == "__main__":
    unittest.main()
