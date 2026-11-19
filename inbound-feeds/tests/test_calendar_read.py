"""Hermetic tests for Calendar live read (Daily Planning v2.0 phase 1).

Run: ./.venv/bin/python -m unittest discover -s tests -v   (from inbound-feeds/)

These do not call Google. Event parse, free-block math, and conflict detection
are the spec.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, time
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import calendar_read as cal  # noqa: E402
import oauth_loop as loop  # noqa: E402

TZ = ZoneInfo("America/Los_Angeles")
DAY = date(2026, 8, 13)


def _dt(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 8, 13, hour, minute, tzinfo=TZ)


def _event(**kwargs) -> cal.CalEvent:
    defaults = dict(
        event_id="e1",
        summary="Event",
        start=_dt(10),
        end=_dt(11),
        all_day=False,
        account="ulc",
        source="ulc_calendar",
        organizer=None,
        attendee_count=0,
    )
    defaults.update(kwargs)
    return cal.CalEvent(**defaults)


class TestParseEvent(unittest.TestCase):
    def test_timed(self):
        event = cal.parse_event(
            {
                "id": "abc",
                "summary": "Michael",
                "status": "confirmed",
                "start": {"dateTime": "2026-08-13T10:00:00-07:00"},
                "end": {"dateTime": "2026-08-13T10:30:00-07:00"},
            },
            account="ulc",
            source="ulc_calendar",
            tz=TZ,
        )
        self.assertIsNotNone(event)
        assert event is not None
        self.assertFalse(event.all_day)
        self.assertEqual(event.start, _dt(10))
        self.assertEqual(event.end, _dt(10, 30))
        self.assertEqual(event.summary, "Michael")
        self.assertEqual(event.account, "ulc")

    def test_all_day(self):
        event = cal.parse_event(
            {
                "id": "day",
                "summary": "Out",
                "start": {"date": "2026-08-13"},
                "end": {"date": "2026-08-14"},
            },
            account="personal",
            source="personal_calendar",
            tz=TZ,
        )
        self.assertIsNotNone(event)
        assert event is not None
        self.assertTrue(event.all_day)
        self.assertIsNone(event.start)

    def test_skips_cancelled(self):
        self.assertIsNone(
            cal.parse_event(
                {
                    "id": "x",
                    "status": "cancelled",
                    "start": {"dateTime": "2026-08-13T10:00:00-07:00"},
                    "end": {"dateTime": "2026-08-13T11:00:00-07:00"},
                },
                account="ulc",
                source="ulc_calendar",
                tz=TZ,
            )
        )

    def test_organizer_captured_when_not_self(self):
        event = cal.parse_event(
            {
                "id": "org",
                "summary": "Weekly Touch Base",
                "organizer": {
                    "email": "anson.switzer@morrowhill.com",
                    "displayName": "Anson Switzer",
                    "self": False,
                },
                "start": {"dateTime": "2026-08-13T11:30:00-07:00"},
                "end": {"dateTime": "2026-08-13T12:00:00-07:00"},
            },
            account="ulc",
            source="ulc_calendar",
            tz=TZ,
        )
        assert event is not None
        self.assertEqual(event.organizer, "Anson Switzer")

    def test_organizer_none_when_self(self):
        event = cal.parse_event(
            {
                "id": "self",
                "summary": "Focus block",
                "organizer": {"email": "samit@example.com", "self": True},
                "start": {"dateTime": "2026-08-13T10:00:00-07:00"},
                "end": {"dateTime": "2026-08-13T10:30:00-07:00"},
            },
            account="ulc",
            source="ulc_calendar",
            tz=TZ,
        )
        assert event is not None
        self.assertIsNone(event.organizer)

    def test_attendee_count_excludes_self_organizer_and_resources(self):
        event = cal.parse_event(
            {
                "id": "att",
                "summary": "Biweekly sync",
                "organizer": {
                    "email": "don@example.com",
                    "displayName": "Don Michael",
                    "self": False,
                },
                "attendees": [
                    {"email": "don@example.com", "self": False},
                    {"email": "samit@example.com", "self": True},
                    {"email": "cam@example.com", "self": False},
                    {"email": "room-12@resource.calendar.google.com",
                     "resource": True},
                ],
                "start": {"dateTime": "2026-08-13T14:30:00-07:00"},
                "end": {"dateTime": "2026-08-13T15:00:00-07:00"},
            },
            account="ulc",
            source="ulc_calendar",
            tz=TZ,
        )
        assert event is not None
        self.assertEqual(event.attendee_count, 1)

    def test_attendee_count_zero_when_no_attendees(self):
        event = cal.parse_event(
            {
                "id": "solo",
                "summary": "Consult",
                "start": {"dateTime": "2026-08-13T15:30:00-07:00"},
                "end": {"dateTime": "2026-08-13T16:30:00-07:00"},
            },
            account="ulc",
            source="ulc_calendar",
            tz=TZ,
        )
        assert event is not None
        self.assertEqual(event.attendee_count, 0)


class TestFreeBlocks(unittest.TestCase):
    def test_gap_around_one_meeting(self):
        window = cal.day_window(DAY, TZ, time(8), time(18))
        frees = cal.free_blocks(window[0], window[1], [_event()])
        self.assertEqual(frees, [(_dt(8), _dt(10)), (_dt(11), _dt(18))])

    def test_adjacent_meetings_merge_busy(self):
        window = cal.day_window(DAY, TZ)
        events = [
            _event(event_id="a", start=_dt(9), end=_dt(10)),
            _event(event_id="b", start=_dt(10), end=_dt(11)),
        ]
        frees = cal.free_blocks(window[0], window[1], events)
        self.assertEqual(frees[0], (_dt(8), _dt(9)))
        self.assertEqual(frees[1], (_dt(11), _dt(18)))

    def test_all_day_does_not_consume_slots(self):
        window = cal.day_window(DAY, TZ)
        events = [
            _event(event_id="d", summary="PTO", start=None, end=None, all_day=True)
        ]
        frees = cal.free_blocks(window[0], window[1], events)
        self.assertEqual(frees, [(window[0], window[1])])


class TestConflicts(unittest.TestCase):
    def test_overlap(self):
        events = [
            _event(event_id="a", summary="A", start=_dt(10), end=_dt(11)),
            _event(event_id="b", summary="B", start=_dt(10, 30), end=_dt(11, 30)),
        ]
        pairs = cal.event_conflicts(events)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0][0].summary, "A")
        self.assertEqual(pairs[0][1].summary, "B")

    def test_no_overlap_when_adjacent(self):
        events = [
            _event(event_id="a", start=_dt(10), end=_dt(11)),
            _event(event_id="b", start=_dt(11), end=_dt(12)),
        ]
        self.assertEqual(cal.event_conflicts(events), [])


class TestRender(unittest.TestCase):
    def test_report_has_sections_and_accounts(self):
        window = cal.day_window(DAY, TZ)
        text = cal.render_report(
            day=DAY,
            events=[
                _event(summary="Michael"),
                _event(
                    event_id="c",
                    summary="Anson sync",
                    start=_dt(13),
                    end=_dt(13, 30),
                    organizer="Anson Switzer",
                ),
                _event(
                    event_id="d",
                    summary="Holiday",
                    start=None,
                    end=None,
                    all_day=True,
                    account="personal",
                ),
            ],
            window_start=window[0],
            window_end=window[1],
            accounts=["ulc", "personal"],
        )
        self.assertIn("date: 2026-08-13", text)
        self.assertIn("accounts: ulc, personal", text)
        self.assertIn("## Timed", text)
        self.assertIn("Michael", text)
        self.assertIn("| Anson sync | ulc | Anson Switzer |", text)
        self.assertIn("| Michael | ulc | you |", text)
        self.assertIn("## All-day", text)
        self.assertIn("Holiday", text)
        self.assertIn("## Free blocks", text)
        self.assertIn("## Conflicts", text)
        self.assertIn("- none", text)
        self.assertNotIn("description", text.lower().split("holiday")[0][-40:])


SHARED_ID = "c_owner@group.calendar.google.com"


def _resource(event_id: str, summary: str, hour: int, **extra) -> dict:
    resource = {
        "id": event_id,
        "iCalUID": f"{event_id}@google.com",
        "summary": summary,
        "start": {"dateTime": f"2026-08-13T{hour:02d}:00:00-07:00"},
        "end": {"dateTime": f"2026-08-13T{hour + 1:02d}:00:00-07:00"},
    }
    resource.update(extra)
    return resource


def _fake_session(calendars: list[dict], events_by_url: dict[str, list[dict]]):
    """Mock session that serves calendarList and per-calendar events."""

    def get(url, params=None):
        if url == cal.CALENDAR_LIST_URL:
            return Mock(status_code=200, json=lambda: {"items": calendars})
        items = events_by_url.get(url, [])
        return Mock(status_code=200, json=lambda: {"items": items})

    session = Mock()
    session.get.side_effect = get
    return session


class TestExtraCalendars(unittest.TestCase):
    def _pull(self, session, source="ulc_calendar"):
        return cal.pull_source(source, day=DAY, tz=TZ, session=session)

    def test_ulc_reads_franchise_owner_calendar(self):
        session = _fake_session(
            [
                {"id": "me@ulc.com", "summary": "me@ulc.com", "primary": True},
                {"id": SHARED_ID, "summary": "ULC Franchise Owner Calendar"},
            ],
            {
                cal.CALENDAR_EVENTS_URL: [_resource("a", "ADP call", 14)],
                cal.events_url(SHARED_ID): [_resource("b", "System-wide call", 11)],
            },
        )
        titles = sorted(event.summary for event in self._pull(session))
        self.assertEqual(titles, ["ADP call", "System-wide call"])

    def test_shared_calendar_id_is_url_encoded(self):
        self.assertIn("c_owner%40group.calendar.google.com", cal.events_url(SHARED_ID))
        self.assertEqual(cal.events_url("primary"), cal.CALENDAR_EVENTS_URL)

    def test_shared_calendar_organizer_is_calendar_not_you(self):
        organizer = {
            "email": SHARED_ID,
            "displayName": "ULC Franchise Owner Calendar",
            "self": True,
        }
        session = _fake_session(
            [{"id": SHARED_ID, "summary": "ULC Franchise Owner Calendar"}],
            {
                cal.events_url(SHARED_ID): [
                    _resource("b", "System-wide call", 11, organizer=organizer)
                ]
            },
        )
        (event,) = self._pull(session)
        self.assertEqual(event.organizer, "ULC Franchise Owner Calendar")

    def test_event_on_both_calendars_listed_once(self):
        same = _resource("b", "System-wide call", 11)
        session = _fake_session(
            [{"id": SHARED_ID, "summary": "ULC Franchise Owner Calendar"}],
            {cal.CALENDAR_EVENTS_URL: [same], cal.events_url(SHARED_ID): [same]},
        )
        self.assertEqual(len(self._pull(session)), 1)

    def test_missing_shared_calendar_warns_and_keeps_primary(self):
        session = _fake_session(
            [], {cal.CALENDAR_EVENTS_URL: [_resource("a", "ADP call", 14)]}
        )
        with patch("sys.stderr", StringIO()) as err:
            events = self._pull(session)
        self.assertEqual([event.summary for event in events], ["ADP call"])
        self.assertIn("ULC Franchise Owner Calendar", err.getvalue())

    def test_personal_reads_primary_only(self):
        session = _fake_session(
            [{"id": SHARED_ID, "summary": "ULC Franchise Owner Calendar"}],
            {cal.CALENDAR_EVENTS_URL: [_resource("a", "Dentist", 9)]},
        )
        self._pull(session, source="personal_calendar")
        urls = [call.args[0] for call in session.get.call_args_list]
        self.assertEqual(urls, [cal.CALENDAR_EVENTS_URL])


class TestCli(unittest.TestCase):
    def test_missing_token_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg"
            with patch("sys.stderr", StringIO()) as err:
                code = cal.main(["--date", "2026-08-13", "--config-dir", str(cfg)])
            self.assertEqual(code, 2)
            self.assertIn("oauth_loop.py", err.getvalue())

    def test_calendar_401_exits_1(self):
        session = Mock()
        session.get.return_value = Mock(status_code=401)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg"
            dest = loop.token_path_for("ulc_calendar", cfg)
            dest.parent.mkdir(parents=True)
            dest.write_text("{}")
            with patch.object(cal, "load_calendar_credentials", return_value=object()):
                with patch.object(loop, "authorized_session", return_value=session):
                    with patch("sys.stderr", StringIO()) as err:
                        code = cal.main(
                            [
                                "--date",
                                "2026-08-13",
                                "--source",
                                "ulc_calendar",
                                "--config-dir",
                                str(cfg),
                            ]
                        )
            self.assertEqual(code, 1)
            self.assertIn("--force", err.getvalue())


if __name__ == "__main__":
    unittest.main()
