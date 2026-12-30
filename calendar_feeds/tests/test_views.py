"""Tests for calendar_feeds views."""

from datetime import datetime, timedelta

from django.contrib.auth.models import Group, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.events import AuditEvent
from audit.models import AuditLog
from calendar_feeds.models import (
    CalendarEvent,
    CalendarFeed,
    CalendarFeedACL,
    EventException,
)
from calendar_feeds.tests.factories import (
    make_event,
    make_feed,
    make_lead_mentor_user,
    make_mentor_user,
    make_parent_user,
    make_program,
    make_student_user,
)
from momentum.test_runner import get_default_organization
from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from organizations.utils import update_organization_settings


def _login_as_default_org_member(client, user):
    organization = get_default_organization()
    org_settings = dict(organization.settings or {})
    org_settings.update(
        org_account_enabled=True,
        org_email_domain="example.test",
    )
    organization.settings = org_settings
    organization.save(update_fields=["settings"])
    return scoped_login(
        client,
        user,
        organization=organization,
        host="testserver",
        login_email=user.email or f"{user.username}@example.test",
    )


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=["*"],
)
class CalendarViewTests(TestCase):
    def setUp(self):
        self.url = reverse("calendar_feeds:calendar_view")
        self.lead = make_lead_mentor_user()
        self.mentor = make_mentor_user()
        self.parent = make_parent_user()
        self.student_user, self.student = make_student_user()

    def test_anonymous_sees_only_public_feeds(self):
        make_feed(name="Public", visibility=CalendarFeed.VISIBILITY_ANONYMOUS)
        make_feed(name="Private", visibility=CalendarFeed.VISIBILITY_MEMBERS)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        feed_names = [f.name for f in resp.context["feeds"]]
        self.assertIn("Public", feed_names)
        self.assertNotIn("Private", feed_names)

    def test_lead_mentor_sees_all(self):
        make_feed(
            name="Members Only",
            visibility=CalendarFeed.VISIBILITY_MEMBERS,
            acls={"Mentor": (False, False)},
        )
        make_feed(name="Public", visibility=CalendarFeed.VISIBILITY_ANONYMOUS)
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["feeds"]), 2)

    def test_mentor_with_acl_can_read(self):
        make_feed(
            name="Members",
            visibility=CalendarFeed.VISIBILITY_MEMBERS,
            acls={"Mentor": (True, True), "Parent": (False, False)},
        )
        _login_as_default_org_member(self.client, self.mentor)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["feeds"]), 1)

    def test_parent_without_acl_cannot_see_restricted_feed(self):
        make_feed(
            name="Mentors Only",
            visibility=CalendarFeed.VISIBILITY_MEMBERS,
            acls={"Mentor": (True, True), "Parent": (False, False)},
        )
        _login_as_default_org_member(self.client, self.parent)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["feeds"]), 0)

    def test_legacy_group_only_lead_is_denied_tenant_access(self):
        lead = User.objects.create_user(username="legacy-lead")
        lead.groups.add(Group.objects.get(name="LeadMentor"))
        self.client.force_login(lead)

        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_inactive_lead_membership_is_denied_tenant_access(self):
        membership = UserOrganizationMembership.objects.get(
            user=self.lead, organization__subdomain="gos", role="LeadMentor"
        )
        membership.is_active = False
        membership.save(update_fields=["is_active"])
        self.client.force_login(self.lead)

        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_lead_membership_in_another_organization_is_denied(self):
        lead = User.objects.create_user(username="other-lead")
        lead.groups.add(Group.objects.get(name="LeadMentor"))
        other = Organization.objects.create(name="Other", subdomain="other")
        UserOrganizationMembership.objects.create(
            user=lead, organization=other, role="LeadMentor", is_active=True
        )
        scoped_login(
            self.client,
            lead,
            organization=other,
            host="other.momentumteam.app",
            login_email="other-lead@example.test",
        )

        self.assertEqual(
            self.client.get(self.url, HTTP_HOST="testserver").status_code, 403
        )


class CalendarEventsAPITests(TestCase):
    def setUp(self):
        self.url = reverse("calendar_feeds:api_events")
        self.feed = make_feed(visibility=CalendarFeed.VISIBILITY_ANONYMOUS)
        self.start = timezone.make_aware(
            timezone.datetime(2026, 9, 3, 10, 0), timezone.UTC
        )
        make_event(
            self.feed,
            title="Recurring",
            start_datetime=self.start,
            end_datetime=self.start + timedelta(hours=1),
            rrule_ical="FREQ=WEEKLY;BYDAY=TU;COUNT=2",
        )

    def test_anonymous_gets_events(self):
        resp = self.client.get(self.url, {"start": "2026-09-01", "end": "2026-09-30"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["events"]), 2)

    def test_private_feed_excluded_for_anonymous(self):
        private = make_feed(name="Private", visibility=CalendarFeed.VISIBILITY_MEMBERS)
        make_event(
            private,
            title="Private Event",
            start_datetime=self.start,
            end_datetime=self.start + timedelta(hours=1),
        )
        resp = self.client.get(self.url, {"start": "2026-09-01", "end": "2026-09-30"})
        self.assertEqual(len(resp.json()["events"]), 2)  # only public feed events

    def test_invalid_dates_returns_empty(self):
        resp = self.client.get(self.url, {"start": "bad", "end": "bad"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["events"], [])


class FeedCreateViewTests(TestCase):
    def setUp(self):
        self.url = reverse("calendar_feeds:feed_create")
        self.lead = make_lead_mentor_user()
        self.mentor = make_mentor_user()

    def test_lead_mentor_can_access(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

    def test_get_renders_access_control_table_with_all_roles(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["acl_formset"].forms), 4)
        content = resp.content.decode("utf-8")
        self.assertIn("Mentor", content)
        self.assertIn("Parent", content)
        self.assertIn("Student", content)
        self.assertIn("Alumni", content)
        # Verify role is rendered as hidden input + plain text label (no select dropdown)
        self.assertNotIn('<select name="acls-0-role"', content)
        self.assertIn('type="hidden" name="acls-0-role" value="Mentor"', content)
        # Verify delete column and DELETE checkboxes are not present
        self.assertNotIn(">Delete</th>", content)
        self.assertNotIn("acls-0-DELETE", content)

    def test_create_renders_grouped_programs(self):
        today = timezone.localdate()
        make_program(
            "Active Season",
            start_date=today - timedelta(days=10),
            end_date=today + timedelta(days=50),
            active=True,
        )
        make_program(
            "Upcoming Season",
            start_date=today + timedelta(days=60),
            end_date=today + timedelta(days=120),
            active=True,
        )
        make_program(
            "Past Season",
            start_date=today - timedelta(days=200),
            end_date=today - timedelta(days=100),
            active=False,
        )
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8")
        self.assertIn("Active Programs", content)
        self.assertIn("Upcoming Programs", content)
        self.assertIn("Past / Archived Programs", content)
        self.assertIn("Active Season", content)
        self.assertIn("Upcoming Season", content)
        self.assertIn("Past Season", content)

    def test_non_lead_redirected_home(self):
        _login_as_default_org_member(self.client, self.mentor)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse("home"))

    def test_create_feed_with_acls(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.post(
            self.url,
            {
                "name": "Test",
                "slug": "test",
                "visibility": "members",
                "source_type": "manual",
                "color": "#ff0000",
                "is_active": "on",
                "acls-TOTAL_FORMS": 4,
                "acls-INITIAL_FORMS": 0,
                "acls-MIN_NUM_FORMS": 0,
                "acls-MAX_NUM_FORMS": 1000,
                "acls-0-role": "Mentor",
                "acls-0-can_read": "on",
                "acls-0-can_write": "on",
                "acls-1-role": "Parent",
                "acls-1-can_read": "on",
                "acls-2-role": "Student",
                "acls-2-can_read": "on",
                "acls-3-role": "Alumni",
                "acls-3-can_read": "on",
                "acls-3-can_write": "on",
            },
        )
        self.assertRedirects(resp, reverse("calendar_feeds:feed_list"))
        feed = CalendarFeed.objects.get(slug="test")
        self.assertTrue(feed.is_active)
        acl_roles = set(feed.acls.values_list("role", flat=True))
        self.assertEqual(acl_roles, {"Mentor", "Parent", "Student", "Alumni"})


class FeedUpdateViewTests(TestCase):
    def setUp(self):
        self.feed = make_feed(name="Original Name")
        self.url = reverse("calendar_feeds:feed_edit", args=[self.feed.pk])
        self.lead = make_lead_mentor_user()

    def test_edit_renders_access_control_table_when_no_acls_in_db(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["acl_formset"].forms), 4)
        content = resp.content.decode("utf-8")
        self.assertIn("Mentor", content)
        self.assertIn("Parent", content)
        self.assertIn("Student", content)
        self.assertIn("Alumni", content)
        self.assertNotIn('<select name="acls-0-role"', content)
        self.assertIn('type="hidden" name="acls-0-role" value="Mentor"', content)
        self.assertNotIn(">Delete</th>", content)
        self.assertNotIn("acls-0-DELETE", content)

    def test_edit_renders_grouped_programs(self):
        today = timezone.localdate()
        make_program(
            "Active Season",
            start_date=today - timedelta(days=10),
            end_date=today + timedelta(days=50),
            active=True,
        )
        make_program(
            "Upcoming Season",
            start_date=today + timedelta(days=60),
            end_date=today + timedelta(days=120),
            active=True,
        )
        make_program(
            "Past Season",
            start_date=today - timedelta(days=200),
            end_date=today - timedelta(days=100),
            active=False,
        )
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8")
        self.assertIn("Active Programs", content)
        self.assertIn("Upcoming Programs", content)
        self.assertIn("Past / Archived Programs", content)

    def test_update_feed(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.post(
            self.url,
            {
                "name": "Updated Name",
                "slug": self.feed.slug,
                "visibility": "members",
                "source_type": "manual",
                "color": "#ff0000",
                "acls-TOTAL_FORMS": 0,
                "acls-INITIAL_FORMS": 0,
                "acls-MIN_NUM_FORMS": 0,
                "acls-MAX_NUM_FORMS": 1000,
            },
        )
        self.assertRedirects(resp, reverse("calendar_feeds:feed_list"))
        self.feed.refresh_from_db()
        self.assertEqual(self.feed.name, "Updated Name")


class FeedDeleteViewTests(TestCase):
    def setUp(self):
        self.feed = make_feed()
        self.url = reverse("calendar_feeds:feed_delete", args=[self.feed.pk])
        self.lead = make_lead_mentor_user()

    def test_delete_feed(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.post(self.url)
        self.assertRedirects(resp, reverse("calendar_feeds:feed_list"))
        self.assertFalse(CalendarFeed.objects.filter(pk=self.feed.pk).exists())

    def test_delete_feed_does_not_cascade_foreign_organization_acl(self):
        other = Organization.objects.create(name="Other", subdomain="delete-acl-other")
        foreign_acl = CalendarFeedACL.objects.create(
            organization=other,
            feed=self.feed,
            role="Parent",
            can_read=True,
            can_write=False,
        )
        _login_as_default_org_member(self.client, self.lead)

        response = self.client.post(self.url)

        self.assertRedirects(response, reverse("calendar_feeds:feed_list"))
        self.assertTrue(CalendarFeed.objects.filter(pk=self.feed.pk).exists())
        self.assertTrue(CalendarFeedACL.objects.filter(pk=foreign_acl.pk).exists())

    def test_delete_feed_does_not_cascade_foreign_organization_event(self):
        other = Organization.objects.create(
            name="Other", subdomain="delete-event-other"
        )
        foreign_event = CalendarEvent.objects.create(
            organization=other,
            feed=self.feed,
            title="Foreign event",
            start_datetime=timezone.now(),
            end_datetime=timezone.now() + timedelta(hours=1),
        )
        _login_as_default_org_member(self.client, self.lead)

        response = self.client.post(self.url)

        self.assertRedirects(response, reverse("calendar_feeds:feed_list"))
        self.assertTrue(CalendarFeed.objects.filter(pk=self.feed.pk).exists())
        self.assertTrue(CalendarEvent.objects.filter(pk=foreign_event.pk).exists())

    def test_delete_feed_does_not_cascade_foreign_organization_exception(self):
        other = Organization.objects.create(
            name="Other", subdomain="delete-exception-other"
        )
        event = CalendarEvent.objects.create(
            organization=self.feed.organization,
            feed=self.feed,
            title="Local event",
            start_datetime=timezone.now(),
            end_datetime=timezone.now() + timedelta(hours=1),
        )
        foreign_exception = EventException.objects.create(
            organization=other,
            event=event,
            original_date=timezone.localdate(),
            change_type=EventException.CHANGE_DELETED,
        )
        _login_as_default_org_member(self.client, self.lead)

        response = self.client.post(self.url)

        self.assertRedirects(response, reverse("calendar_feeds:feed_list"))
        self.assertTrue(CalendarFeed.objects.filter(pk=self.feed.pk).exists())
        self.assertTrue(EventException.objects.filter(pk=foreign_exception.pk).exists())


class EventCreateViewTests(TestCase):
    def setUp(self):
        self.feed = make_feed()
        self.url = reverse("calendar_feeds:event_create", args=[self.feed.pk])
        self.calendar_url = reverse("calendar_feeds:calendar_view")
        self.lead = make_lead_mentor_user()
        self.mentor = make_mentor_user()
        self.parent = make_parent_user()

    def test_lead_can_create(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

    def test_lead_can_return_to_feed_list_from_event_form(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.get(self.url)

        breadcrumb = f'href="{reverse("calendar_feeds:feed_list")}">Feeds</a>'
        self.assertContains(resp, breadcrumb)

    def test_readonly_acl_parent_cannot_create(self):
        _login_as_default_org_member(self.client, self.parent)
        resp = self.client.get(self.url)
        self.assertRedirects(resp, self.calendar_url)

    def test_create_event(self):
        now = timezone.now()
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.post(
            self.url,
            {
                "title": "Test Event",
                "start_datetime": (now + timedelta(days=3)).strftime("%Y-%m-%d %H:%M"),
                "end_datetime": (now + timedelta(days=3, hours=1)).strftime(
                    "%Y-%m-%d %H:%M"
                ),
                "description": "",
                "location": "",
                "all_day": False,
            },
        )
        self.assertRedirects(resp, self.calendar_url)
        self.assertTrue(CalendarEvent.objects.filter(title="Test Event").exists())

    def test_create_event_interprets_input_in_organization_timezone(self):
        update_organization_settings(
            self.feed.organization, {"time_zone": "America/Chicago"}
        )
        _login_as_default_org_member(self.client, self.lead)

        response = self.client.post(
            self.url,
            {
                "title": "Chicago Event",
                "start_datetime": "2026-01-15T10:00",
                "end_datetime": "2026-01-15T11:00",
                "description": "",
                "location": "",
                "all_day": False,
            },
        )

        self.assertRedirects(response, self.calendar_url)
        event = CalendarEvent.objects.get(title="Chicago Event")
        self.assertEqual(
            event.start_datetime,
            timezone.make_aware(datetime(2026, 1, 15, 16), timezone.UTC),
        )


class EventUpdateViewTests(TestCase):
    def setUp(self):
        self.feed = make_feed(acls={"Mentor": (True, True)})
        self.event = make_event(self.feed)
        self.url = reverse("calendar_feeds:event_edit", args=[self.event.pk])
        self.calendar_url = reverse("calendar_feeds:calendar_view")
        self.lead = make_lead_mentor_user()

    def test_update_event(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.post(
            self.url,
            {
                "title": "Updated Event",
                "start_datetime": self.event.start_datetime.strftime("%Y-%m-%d %H:%M"),
                "end_datetime": self.event.end_datetime.strftime("%Y-%m-%d %H:%M"),
                "description": "",
                "location": "",
                "all_day": False,
            },
        )
        self.assertRedirects(resp, self.calendar_url)
        self.event.refresh_from_db()
        self.assertEqual(self.event.title, "Updated Event")


class EventDeleteViewTests(TestCase):
    def setUp(self):
        self.feed = make_feed()
        self.event = make_event(self.feed)
        self.url = reverse("calendar_feeds:event_delete", args=[self.event.pk])
        self.calendar_url = reverse("calendar_feeds:calendar_view")
        self.lead = make_lead_mentor_user()

    def test_delete_event(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.post(self.url)
        self.assertRedirects(resp, self.calendar_url)
        self.assertFalse(CalendarEvent.objects.filter(pk=self.event.pk).exists())
        self.assertTrue(
            AuditLog.objects.filter(
                event=AuditEvent.RECORD_DELETED,
                resource_type="CalendarEvent",
                resource_id=str(self.event.pk),
            ).exists()
        )


class EventExceptionCreateViewTests(TestCase):
    def setUp(self):
        self.feed = make_feed()
        self.event = make_event(
            self.feed,
            rrule_ical="FREQ=WEEKLY;BYDAY=TU;COUNT=4",
        )
        self.url = reverse("calendar_feeds:exception_create", args=[self.event.pk])
        self.calendar_url = reverse("calendar_feeds:calendar_view")
        self.lead = make_lead_mentor_user()

    def test_lead_can_access(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)

    def test_create_deleted_exception(self):
        target = self.event.start_datetime.date() + timedelta(weeks=1)
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.post(
            self.url,
            {
                "original_date": target.isoformat(),
                "change_type": "deleted",
                "note": "Cancelled",
            },
        )
        self.assertRedirects(resp, self.calendar_url)
        self.assertTrue(
            EventException.objects.filter(
                event=self.event, change_type="deleted"
            ).exists()
        )


class EventExceptionListViewTests(TestCase):
    def setUp(self):
        self.feed = make_feed()
        self.event = make_event(
            self.feed,
            rrule_ical="FREQ=WEEKLY;BYDAY=TU;COUNT=4",
        )
        EventException.objects.create(
            event=self.event,
            original_date=self.event.start_datetime.date() + timedelta(weeks=1),
            change_type=EventException.CHANGE_DELETED,
        )
        self.url = reverse("calendar_feeds:exception_list", args=[self.event.pk])
        self.lead = make_lead_mentor_user()

    def test_exceptions_listed(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["exceptions"]), 1)


class FeedACLUpdateViewTests(TestCase):
    def setUp(self):
        self.feed = make_feed(name="Feed Without ACLs")
        self.url = reverse("calendar_feeds:feed_acl_update", args=[self.feed.pk])
        self.lead = make_lead_mentor_user()
        self.mentor = make_mentor_user()

    def test_lead_can_access_and_sees_all_roles(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context["acl_formset"].forms), 4)
        content = resp.content.decode("utf-8")
        self.assertIn("Mentor", content)
        self.assertIn("Parent", content)
        self.assertIn("Student", content)
        self.assertIn("Alumni", content)
        self.assertNotIn('<select name="acls-0-role"', content)
        self.assertIn('type="hidden" name="acls-0-role" value="Mentor"', content)
        self.assertNotIn(">Delete</th>", content)
        self.assertNotIn("acls-0-DELETE", content)

    def test_non_lead_redirected(self):
        _login_as_default_org_member(self.client, self.mentor)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse("home"))

    def test_update_acls_post(self):
        _login_as_default_org_member(self.client, self.lead)
        resp = self.client.post(
            self.url,
            {
                "acls-TOTAL_FORMS": "4",
                "acls-INITIAL_FORMS": "0",
                "acls-MIN_NUM_FORMS": "0",
                "acls-MAX_NUM_FORMS": "1000",
                "acls-0-role": "Mentor",
                "acls-0-can_read": "on",
                "acls-0-can_write": "on",
                "acls-1-role": "Parent",
                "acls-1-can_read": "on",
                "acls-2-role": "Student",
                "acls-2-can_read": "on",
                "acls-3-role": "Alumni",
                "acls-3-can_read": "on",
                "acls-3-can_write": "on",
            },
        )
        self.assertRedirects(resp, reverse("calendar_feeds:feed_list"))
        self.assertEqual(self.feed.acls.count(), 4)
        mentor_acl = self.feed.acls.get(role="Mentor")
        self.assertTrue(mentor_acl.can_read)
        self.assertTrue(mentor_acl.can_write)
        alumni_acl = self.feed.acls.get(role="Alumni")
        self.assertTrue(alumni_acl.can_read)
        self.assertTrue(alumni_acl.can_write)
