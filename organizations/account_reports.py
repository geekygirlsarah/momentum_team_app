"""Read-only account health reports for platform administrators.

Each report points at an existing repair (merge, retire, link, legacy-group
removal, membership sync, or the organization's student merge page) rather
than changing anything itself.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.db.models import Q
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from organizations.account_repair import LEGACY_ROLE_GROUPS, RETIRED_USERNAME
from organizations.models import AccountOwnership, UserOrganizationMembership
from organizations.utils import get_organization_url
from programs.models import Adult, Student

User = get_user_model()

ABANDONED_DAY_CHOICES = (180, 365, 730, 1095)
DEFAULT_ABANDONED_DAYS = 365


def _address_key(value):
    return (value or "").strip().casefold()


def _profile_addresses(profile):
    return {
        key
        for key in (
            _address_key(profile.personal_email),
            _address_key(profile.org_email),
        )
        if key
    }


def _profiles_by_user(user_ids):
    """``user id`` -> ``[(type, pk, organization name)]`` for linked profiles."""
    result = defaultdict(list)
    for profile_type, model in (("adult", Adult), ("student", Student)):
        rows = model._base_manager.filter(user_id__in=user_ids).values_list(
            "user_id", "pk", "organization__name"
        )
        for user_id, pk, organization in rows:
            result[user_id].append((profile_type, pk, organization))
    return result


# -------------------------------------------------------- address conflicts
def address_conflict_report():
    """Login and contact addresses that point at more than one person or account.

    * ``shared_logins``: one address is a login address on several accounts.
    * ``claimed_elsewhere``: a linked profile's contact address is a verified
      login address of a different account (often a duplicate account).
    * ``cross_organization``: profiles in different organizations share a
      contact address. This is expected for families in two organizations and is
      listed for awareness only.
    """
    owners = defaultdict(list)
    verified_owners = defaultdict(set)
    for user_id, email, verified, primary in EmailAddress.objects.values_list(
        "user_id", "email", "verified", "primary"
    ):
        key = _address_key(email)
        if not key:
            continue
        owners[key].append(
            {"user_id": user_id, "verified": verified, "primary": primary}
        )
        if verified:
            verified_owners[key].add(user_id)

    shared = {
        key: rows
        for key, rows in owners.items()
        if len({row["user_id"] for row in rows}) > 1
    }

    profiles = []
    for profile_type, model in (("adult", Adult), ("student", Student)):
        profiles.extend(
            (profile_type, profile)
            for profile in model.objects.select_related("organization").order_by("pk")
        )

    claimed = []
    by_address = defaultdict(list)
    for profile_type, profile in profiles:
        for key in sorted(_profile_addresses(profile)):
            by_address[key].append((profile_type, profile))
            other_owners = verified_owners.get(key, set()) - {profile.user_id}
            if profile.user_id and other_owners:
                claimed.append(
                    {
                        "profile_type": profile_type,
                        "profile": profile,
                        "address": key,
                        "owner_ids": sorted(other_owners),
                    }
                )

    cross = []
    for key, matches in sorted(by_address.items()):
        organizations = {profile.organization_id for _, profile in matches}
        if len(organizations - {None}) > 1:
            cross.append(
                {
                    "address": key,
                    "profiles": [
                        {"profile_type": profile_type, "profile": profile}
                        for profile_type, profile in matches
                    ],
                }
            )

    user_ids = {row["user_id"] for rows in shared.values() for row in rows}
    user_ids.update(owner for row in claimed for owner in row["owner_ids"])
    users = User._base_manager.in_bulk(user_ids)
    linked = _profiles_by_user(user_ids)
    shared_rows = []
    for key in sorted(shared):
        rows = []
        for row in sorted(shared[key], key=lambda r: r["user_id"]):
            rows.append(
                dict(
                    row,
                    user=users.get(row["user_id"]),
                    profiles=linked.get(row["user_id"], []),
                )
            )
        shared_rows.append({"address": key, "accounts": rows})
    for row in claimed:
        row["owners"] = [
            {"user": users.get(pk), "profiles": linked.get(pk, [])}
            for pk in row["owner_ids"]
        ]
    return {
        "shared_logins": shared_rows,
        "claimed_elsewhere": claimed,
        "cross_organization": cross,
    }


# ------------------------------------------------------ legacy role groups
def legacy_group_report():
    """Accounts whose legacy role groups still grant roles in every organization.

    The fallback applies only to accounts without any membership rows. Linked
    accounts are fixed by syncing their memberships; floating accounts by
    removing the groups or retiring the account.
    """
    users = list(
        User.objects.filter(groups__name__in=LEGACY_ROLE_GROUPS)
        .distinct()
        .prefetch_related("groups")
        .order_by("pk")
    )
    with_memberships = set(
        UserOrganizationMembership.objects.filter(
            user_id__in=[user.pk for user in users]
        ).values_list("user_id", flat=True)
    )
    fallback = [user for user in users if user.pk not in with_memberships]
    linked = _profiles_by_user([user.pk for user in fallback])
    rows = []
    for user in fallback:
        profiles = linked.get(user.pk, [])
        rows.append(
            {
                "user": user,
                "groups": sorted(
                    group.name
                    for group in user.groups.all()
                    if group.name in LEGACY_ROLE_GROUPS
                ),
                "profiles": profiles,
                "protected": user.is_staff or user.is_superuser,
            }
        )
    return {"rows": rows, "inert_count": len(users) - len(fallback)}


# ------------------------------------------------------- abandoned accounts
def abandoned_accounts(days=DEFAULT_ABANDONED_DAYS):
    """Floating, unowned, non-staff accounts unused for ``days`` days.

    Retired accounts are excluded. Each row is a candidate for the existing
    one-account retire repair, which repeats its own checks.
    """
    cutoff = timezone.now() - timedelta(days=days)
    queryset = (
        User.objects.filter(is_staff=False, is_superuser=False)
        .filter(
            Q(last_login__lt=cutoff)
            | Q(last_login__isnull=True, date_joined__lt=cutoff)
        )
        .exclude(
            pk__in=Adult._base_manager.filter(user__isnull=False).values("user_id")
        )
        .exclude(
            pk__in=Student._base_manager.filter(user__isnull=False).values("user_id")
        )
        .exclude(pk__in=UserOrganizationMembership.objects.values("user_id"))
        .exclude(pk__in=AccountOwnership.objects.values("user_id"))
        .prefetch_related("groups")
        .order_by("last_login", "date_joined", "pk")
    )
    return [
        user
        for user in queryset
        if user.username != RETIRED_USERNAME.format(pk=user.pk)
    ]


# --------------------------------------------------------- duplicate students
def _student_name_key(student):
    return (
        (student.legal_first_name or "").strip().casefold(),
        (student.last_name or "").strip().casefold(),
    )


def _student_merge_url(organization):
    base = get_organization_url(organization)
    if not base:
        return ""
    try:
        return base + reverse("student_merge")
    except NoReverseMatch:
        return ""


def duplicate_student_report():
    """Student records within one organization that may be the same person.

    ``strong`` groups share a name plus a matching date of birth or contact
    address; ``review`` groups share only a name, or share an address under
    different names. Dates of birth are compared but never displayed.
    """
    students = list(
        Student.objects.select_related("organization", "user").order_by("pk")
    )
    by_name = defaultdict(list)
    by_address = defaultdict(list)
    for student in students:
        if student.organization_id is None:
            continue
        first, last = _student_name_key(student)
        if first and last:
            by_name[(student.organization_id, first, last)].append(student)
        for key in _profile_addresses(student):
            by_address[(student.organization_id, key)].append(student)

    groups, seen = [], set()

    def add(members, kind):
        pks = frozenset(student.pk for student in members)
        if len(pks) < 2 or pks in seen:
            return
        seen.add(pks)
        members = sorted(members, key=lambda s: s.pk)
        dobs = {s.date_of_birth for s in members if s.date_of_birth}
        shared_address = bool(
            set.intersection(*(_profile_addresses(s) for s in members))
        )
        same_dob = len(dobs) == 1 and all(s.date_of_birth for s in members)
        strong = kind == "name" and (same_dob or shared_address)
        groups.append(
            {
                "kind": kind,
                "strong": strong,
                "organization": members[0].organization,
                "students": members,
                "same_dob": same_dob,
                "dob_conflict": len(dobs) > 1,
                "shared_address": shared_address,
                "multiple_logins": sum(1 for s in members if s.user_id) > 1,
            }
        )

    for members in by_name.values():
        add(members, "name")
    for members in by_address.values():
        if len({_student_name_key(s) for s in members}) > 1:
            add(members, "address")

    merge_urls = {}
    for group in groups:
        organization = group["organization"]
        if organization.pk not in merge_urls:
            merge_urls[organization.pk] = _student_merge_url(organization)
        group["merge_url"] = merge_urls[organization.pk]
    groups.sort(key=lambda g: (g["organization"].name, g["students"][0].pk))
    return {
        "strong": [group for group in groups if group["strong"]],
        "review": [group for group in groups if not group["strong"]],
    }
