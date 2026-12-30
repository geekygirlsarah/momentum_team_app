from datetime import timedelta

from django.contrib.auth.models import Group, User
from django.test import Client
from django.utils import timezone

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import UserOrganizationMembership
from organizations.utils import get_default_organization
from programs.models import (
    Adult,
    Enrollment,
    Program,
    ProgramFeature,
    RolePermission,
    Student,
)


def make_program(name="Test Program", active=True, start_date=None, end_date=None):
    if start_date is None:
        start_date = timezone.now().date()
    if end_date is None:
        end_date = start_date + timedelta(days=365)
    program = Program.objects.create(
        name=name, active=active, start_date=start_date, end_date=end_date
    )
    feat, _ = ProgramFeature.objects.get_or_create(
        key="attendance", defaults={"name": "Attendance"}
    )
    program.features.add(feat)
    return program


def make_lead_mentor_user(username="lead_mentor", password="password123"):  # nosec B107
    user = User.objects.create_user(username=username, password=password)
    group, _ = Group.objects.get_or_create(name="LeadMentor")
    user.groups.add(group)
    UserOrganizationMembership.objects.create(
        user=user,
        organization=get_default_organization(),
        role="LeadMentor",
        is_active=True,
    )
    return user


def make_mentor_user(username="mentor", password="password123"):  # nosec B107
    user = User.objects.create_user(username=username, password=password)
    organization = get_default_organization()
    Adult.objects.create(
        user=user,
        organization=organization,
        legal_first_name="Mentor",
        last_name="User",
        is_mentor=True,
    )
    UserOrganizationMembership.objects.get_or_create(
        user=user,
        organization=organization,
        defaults={"role": "Mentor", "is_active": True},
    )
    RolePermission.objects.update_or_create(
        role="Mentor",
        section="attendance",
        defaults={"can_read": True, "can_write": True},
    )
    return user


def make_parent_user(username="parent", password="password123"):  # nosec B107
    user = User.objects.create_user(username=username, password=password)
    organization = get_default_organization()
    Adult.objects.create(
        user=user,
        organization=organization,
        legal_first_name="Parent",
        last_name="User",
        is_parent=True,
    )
    UserOrganizationMembership.objects.get_or_create(
        user=user,
        organization=organization,
        defaults={"role": "Parent", "is_active": True},
    )
    return user


def make_student(preferred_first_name="Test", last_name="Student", **kwargs):
    return Student.objects.create(
        preferred_first_name=preferred_first_name, last_name=last_name, **kwargs
    )


def make_adult(legal_first_name="Adult", last_name="User", **kwargs):
    return Adult.objects.create(
        legal_first_name=legal_first_name, last_name=last_name, **kwargs
    )


def make_client():
    return Client()


def scoped_test_login(client, user, *, organization=None, host=None, platform=False):
    if platform:
        return scoped_login(client, user, platform=True, host=host)
    if organization is None:
        memberships = list(
            UserOrganizationMembership.objects.filter(user=user, is_active=True)
            .select_related("organization")
            .order_by("pk")[:2]
        )
        if len(memberships) == 1:
            organization = memberships[0].organization

    if organization is not None:
        organization_settings = dict(organization.settings or {})
        organization_settings.update(
            org_account_enabled=True,
            org_email_domain="example.test",
        )
        organization.settings = organization_settings
        organization.save(update_fields=["settings"])

    return scoped_login(
        client,
        user,
        organization=organization,
        host=host,
        login_email=f"test-user-{user.pk}@example.test",
    )
