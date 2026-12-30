"""Tests for travel → calendar sync signals."""

from datetime import date, time
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from calendar_feeds.models import CalendarEvent, CalendarFeed
from calendar_feeds.sources.travel import initial_sync
from calendar_feeds.tests.factories import make_feed, make_program
from organizations.utils import update_organization_settings
from travel.models import TravelDeparture, TravelEvent


class TravelSyncTests(TestCase):
    def setUp(self):
        self.program = make_program("Travel Program")
        self.feed = make_feed(
            name="Travel Feed",
            slug="travel",
            source_type=CalendarFeed.SOURCE_TRAVEL,
            visibility=CalendarFeed.VISIBILITY_MEMBERS,
            program=self.program,
        )

    def test_initial_sync_loads_organization_settings_once_for_all_events(self):
        update_organization_settings(
            self.program.organization, {"time_zone": "Europe/London"}
        )
        for index in range(3):
            TravelEvent.objects.create(
                program=self.program,
                name=f"Settings Sync Trip {index}",
                start_date=date(2026, 12, 12),
                end_date=date(2026, 12, 12),
                start_time=time(9),
                end_time=time(16),
            )

        with CaptureQueriesContext(connection) as queries:
            count = initial_sync(self.feed)

        self.assertEqual(count, 3)
        settings_queries = [
            query["sql"]
            for query in queries
            if query["sql"].lstrip().upper().startswith("SELECT")
            and "organizations_organizationsettings" in query["sql"]
        ]
        self.assertEqual(len(settings_queries), 1)
        for event in CalendarEvent.objects.filter(feed=self.feed):
            self.assertEqual(
                timezone.localtime(
                    event.start_datetime, ZoneInfo("Europe/London")
                ).time(),
                time(9),
            )

    def test_travel_event_creates_calendar_event(self):
        travel = TravelEvent.objects.create(
            program=self.program,
            name="Regional Competition",
            start_date=date(2026, 10, 20),
            end_date=date(2026, 10, 22),
            location_name="Sports Arena",
            location_address="123 Arena Way",
            description="Bring safety glasses and team shirts.",
        )
        self.assertTrue(
            CalendarEvent.objects.filter(
                feed=self.feed,
                title="Regional Competition",
                source_id=str(travel.pk),
            ).exists()
        )
        cal_event = CalendarEvent.objects.get(source_id=str(travel.pk))
        self.assertTrue(cal_event.all_day)
        self.assertEqual(cal_event.location, "Sports Arena, 123 Arena Way")
        self.assertIn("Bring safety glasses", cal_event.description)

    def test_rich_travel_description_is_plain_text_in_calendar_event(self):
        travel = TravelEvent.objects.create(
            program=self.program,
            name="Formatted Trip",
            start_date=date(2026, 10, 20),
            end_date=date(2026, 10, 22),
            description=(
                "<h2>Itinerary</h2><ol><li>Board the bus</li>"
                "<li>Arrive at the venue</li></ol>"
            ),
        )

        cal_event = CalendarEvent.objects.get(source_id=str(travel.pk))

        self.assertIn("Itinerary", cal_event.description)
        self.assertIn("Board the bus", cal_event.description)
        self.assertNotIn("<h2", cal_event.description)
        self.assertNotIn("<ol", cal_event.description)

    def test_travel_event_update_updates_calendar_event(self):
        travel = TravelEvent.objects.create(
            program=self.program,
            name="Championships",
            start_date=date(2026, 11, 10),
            end_date=date(2026, 11, 12),
        )
        cal_event = CalendarEvent.objects.get(source_id=str(travel.pk))
        self.assertEqual(cal_event.title, "Championships")

        travel.name = "World Championships"
        travel.save()

        cal_event.refresh_from_db()
        self.assertEqual(cal_event.title, "World Championships")

    def test_timed_competition_syncs_as_timed_calendar_event(self):
        travel = TravelEvent.objects.create(
            program=self.program,
            name="Local Competition",
            start_date=date(2026, 12, 12),
            end_date=date(2026, 12, 12),
            is_competition=True,
            start_time=time(9, 0),
            end_time=time(16, 30),
        )

        cal_event = CalendarEvent.objects.get(source_id=str(travel.pk))
        local_start = timezone.localtime(
            cal_event.start_datetime,
            ZoneInfo(travel.organization.get_setting("time_zone", settings.TIME_ZONE)),
        )
        local_end = timezone.localtime(
            cal_event.end_datetime,
            ZoneInfo(travel.organization.get_setting("time_zone", settings.TIME_ZONE)),
        )
        self.assertFalse(cal_event.all_day)
        self.assertEqual(local_start.date(), travel.start_date)
        self.assertEqual(local_start.time(), time(9, 0))
        self.assertEqual(local_end.time(), time(16, 30))

    def test_travel_event_delete_removes_calendar_event(self):
        travel = TravelEvent.objects.create(
            program=self.program,
            name="Pre-season Scrimmage",
            start_date=date(2026, 9, 20),
            end_date=date(2026, 9, 21),
        )
        self.assertTrue(CalendarEvent.objects.filter(source_id=str(travel.pk)).exists())
        travel.delete()
        self.assertFalse(
            CalendarEvent.objects.filter(source_id=str(travel.pk)).exists()
        )

    def test_travel_departure_sync_updates_description(self):
        travel = TravelEvent.objects.create(
            program=self.program,
            name="Bus Trip",
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 2),
            description="Trip info",
        )
        TravelDeparture.objects.create(
            event=travel,
            label="Bus 1",
            leave_date=date(2026, 12, 1),
            meeting_location="High School Parking Lot",
        )
        cal_event = CalendarEvent.objects.get(source_id=str(travel.pk))
        self.assertIn("Bus 1", cal_event.description)
        self.assertIn("High School Parking Lot", cal_event.description)
