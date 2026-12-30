"""Shared test helpers for the calendar_feeds app."""

from datetime import timedelta

from django.contrib.auth.models import Group, User
from django.utils import timezone

from calendar_feeds.models import CalendarEvent, CalendarFeed, CalendarFeedACL
from momentum.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.models import Adult, Enrollment, Program, Student


def make_lead_mentor_user(username="lead", password="password123"):  # nosec B106, B107
    user = User.objects.create_user(username=username, password=password)
    group, _ = Group.objects.get_or_create(name="LeadMentor")
    user.groups.add(group)
    UserOrganizationMembership.objects.create(
        user=user,
        organization=Organization.objects.get(subdomain="gos"),
        role="LeadMentor",
        is_active=True,
    )
    return user


def make_mentor_user(username="mentor", password="password123"):  # nosec B106, B107
    user = User.objects.create_user(username=username, password=password)
    Adult.objects.create(
        user=user,
        legal_first_name="Mentor",
        last_name="User",
        is_mentor=True,
        mentor_active=True,
    )
    return user


def make_parent_user(username="parent", password="password123"):  # nosec B106, B107
    user = User.objects.create_user(username=username, password=password)
    Adult.objects.create(
        user=user,
        legal_first_name="Parent",
        last_name="User",
        is_parent=True,
    )
    return user


def make_student_user(username="student", password="password123"):  # nosec B106, B107
    user = User.objects.create_user(username=username, password=password)
    student = Student.objects.create(
        user=user,
        legal_first_name="Test",
        last_name="Student",
        graduation_year=timezone.now().year + 1,
    )
    return user, student


def scoped_test_login(client, user, organization=None, host=None):
    organization = organization or Organization.objects.get(subdomain="gos")
    org_settings = dict(organization.settings or {})
    org_settings.update(
        org_account_enabled=True,
        org_email_domain="example.test",
    )
    from organizations.utils import update_organization_settings

    update_organization_settings(organization, org_settings)
    return scoped_login(
        client,
        user,
        organization=organization,
        host=host or "testserver",
        login_email=user.email or f"{user.username}@example.test",
    )


def make_program(name="Test Program", *, features=None, active=True, **kwargs):
    program = Program.objects.create(name=name, active=active, **kwargs)
    if features:
        for key, display in features:
            program.features.get_or_create(key=key, defaults={"name": display})
    return program


def make_enrollment(student, program, active=True):
    return Enrollment.objects.create(
        student=student,
        program=program,
        active=active,
        start_date=timezone.localdate(),
        end_date=timezone.localdate() + timedelta(days=180),
    )


def make_feed(
    *,
    name="Test Feed",
    slug=None,
    visibility=CalendarFeed.VISIBILITY_MEMBERS,
    source_type=CalendarFeed.SOURCE_MANUAL,
    program=None,
    acls=None,
    **kwargs,
):
    """Create a CalendarFeed (and optional ACLs).

    ``acls`` is a dict mapping role -> (can_read, can_write), e.g.
    ``{"Mentor": (True, True), "Student": (True, False)}``.
    """
    feed = CalendarFeed.objects.create(
        name=name,
        slug=slug,
        visibility=visibility,
        source_type=source_type,
        program=program,
        **kwargs,
    )
    if acls:
        for role, (can_read, can_write) in acls.items():
            CalendarFeedACL.objects.create(
                feed=feed, role=role, can_read=can_read, can_write=can_write
            )
    return feed


def make_event(
    feed,
    *,
    title="Test Event",
    start_datetime=None,
    end_datetime=None,
    all_day=False,
    rrule_ical="",
    **kwargs,
):
    if start_datetime is None:
        start_datetime = timezone.make_aware(
            timezone.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
            + timedelta(days=3),
            timezone.get_current_timezone(),
        )
    if end_datetime is None:
        end_datetime = start_datetime + timedelta(hours=1)
    return CalendarEvent.objects.create(
        feed=feed,
        title=title,
        start_datetime=start_datetime,
        end_datetime=end_datetime,
        all_day=all_day,
        rrule_ical=rrule_ical,
        **kwargs,
    )
