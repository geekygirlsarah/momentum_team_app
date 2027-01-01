"""Read-only investigation of user accounts and their Student/Adult profiles.

Platform administrators use these helpers to understand why an account and a
profile are (or are not) linked before making any repair. Nothing here writes
to the database.

The live code-login prediction mirrors ``momentum.adapter``'s
``link_unclaimed_profiles`` using the adapter's own email policy helpers, and
reference discovery reuses ``merge_user_accounts`` so the counts match what a
merge would touch.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from allauth.account.models import EmailAddress
from django.apps import apps
from django.contrib.auth import get_user_model
from django.db.models import Count, Max, Min, Q

from audit.events import AuditEvent
from audit.models import AuditLog
from momentum.adapter import _adult_email_allowed, _student_email_allowed
from organizations.models import (
    AccountOwnership,
    Organization,
    UserOrganizationMembership,
)
from programs.management.commands.find_disconnected_accounts import (
    Command as DisconnectedAccountsCommand,
)
from programs.management.commands.find_disconnected_accounts import (
    _find_pairs,
)
from programs.management.commands.merge_user_accounts import _user_fk_fields
from programs.models import Adult, Student

User = get_user_model()

PROFILE_MODELS = {"adult": Adult, "student": Student}
AUDIT_TRAIL_LIMIT = 50

DANGER = "danger"
WARNING = "warning"
INFO = "info"


def profile_type_of(profile):
    return "student" if isinstance(profile, Student) else "adult"


def _event_model(profile_type):
    return apps.get_model("programs", f"{profile_type.title()}Event")


def _normalize(value):
    return (value or "").strip().lower()


def profile_roles(profile):
    if isinstance(profile, Student):
        return ["Student (graduated)" if profile.graduated else "Student"]
    roles = [
        label
        for flag, label in (
            ("is_mentor", "Mentor"),
            ("is_parent", "Parent"),
            ("is_alumni", "Alumni"),
        )
        if getattr(profile, flag)
    ]
    return roles or ["No role flags"]


@dataclass
class Finding:
    level: str
    message: str


@dataclass
class ProfileRef:
    """A profile plus its type so templates can build investigation URLs."""

    type: str
    profile: object

    @property
    def label(self):
        return f"{self.type.title()} #{self.profile.pk}"

    @property
    def roles(self):
        return profile_roles(self.profile)


@dataclass
class HistoryLink:
    """Aggregated pghistory snapshots that recorded one profile/user pair."""

    type: str
    profile_id: int
    user_id: int
    rows: int
    first_seen: object
    last_seen: object
    profile: object = None
    user: object = None

    @property
    def label(self):
        return f"{self.type.title()} #{self.profile_id}"

    @property
    def currently_linked(self):
        return self.profile is not None and self.profile.user_id == self.user_id


@dataclass
class EmailMatch:
    """A profile whose contact email matches an account address (or vice versa)."""

    ref: ProfileRef
    address: str
    fields: list
    allowed_by_live_login: bool


@dataclass
class CodeLoginOutcome:
    """What ``link_unclaimed_profiles`` would do for one verified login address."""

    address: str
    type: str
    candidates: list
    skipped_reason: str = ""

    @property
    def would_link(self):
        return not self.skipped_reason and len(self.candidates) == 1


@dataclass
class UserInvestigation:
    user: object
    addresses: list = field(default_factory=list)
    groups: list = field(default_factory=list)
    memberships: list = field(default_factory=list)
    ownership: object = None
    linked_profiles: list = field(default_factory=list)
    history: list = field(default_factory=list)
    link_audit: list = field(default_factory=list)
    account_audit: list = field(default_factory=list)
    references: list = field(default_factory=list)
    history_references: list = field(default_factory=list)
    email_matches: list = field(default_factory=list)
    code_login: list = field(default_factory=list)
    legacy_roles: list = field(default_factory=list)
    findings: list = field(default_factory=list)


@dataclass
class ProfileInvestigation:
    ref: ProfileRef
    history: list = field(default_factory=list)
    link_audit: list = field(default_factory=list)
    matching_accounts: list = field(default_factory=list)
    shared_profiles: list = field(default_factory=list)
    contact_policy: list = field(default_factory=list)
    findings: list = field(default_factory=list)


# --------------------------------------------------------------------- helpers
def _profiles_by_ids(profile_type, ids):
    if not ids:
        return {}
    return {
        profile.pk: profile
        for profile in PROFILE_MODELS[profile_type]
        .all_objects.filter(pk__in=ids)
        .select_related("organization")
    }


def _history_for_users(user_ids):
    """Return HistoryLinks recorded for any of ``user_ids`` (all profile types)."""
    links = []
    for profile_type in PROFILE_MODELS:
        rows = (
            _event_model(profile_type)
            .objects.filter(user_id__in=user_ids)
            .values("pgh_obj_id", "user_id")
            .annotate(
                rows=Count("pgh_id"),
                first_seen=Min("pgh_created_at"),
                last_seen=Max("pgh_created_at"),
            )
        )
        rows = list(rows)
        profiles = _profiles_by_ids(profile_type, {row["pgh_obj_id"] for row in rows})
        for row in rows:
            links.append(
                HistoryLink(
                    type=profile_type,
                    profile_id=row["pgh_obj_id"],
                    user_id=row["user_id"],
                    rows=row["rows"],
                    first_seen=row["first_seen"],
                    last_seen=row["last_seen"],
                    profile=profiles.get(row["pgh_obj_id"]),
                )
            )
    return sorted(links, key=lambda link: link.last_seen, reverse=True)


def _history_for_profiles(profile_type, profile_ids):
    """Return HistoryLinks recording which accounts ``profile_ids`` pointed to."""
    rows = list(
        _event_model(profile_type)
        .objects.filter(pgh_obj_id__in=profile_ids, user_id__isnull=False)
        .values("pgh_obj_id", "user_id")
        .annotate(
            rows=Count("pgh_id"),
            first_seen=Min("pgh_created_at"),
            last_seen=Max("pgh_created_at"),
        )
    )
    users = User.objects.in_bulk({row["user_id"] for row in rows})
    return sorted(
        (
            HistoryLink(
                type=profile_type,
                profile_id=row["pgh_obj_id"],
                user_id=row["user_id"],
                rows=row["rows"],
                first_seen=row["first_seen"],
                last_seen=row["last_seen"],
                user=users.get(row["user_id"]),
            )
            for row in rows
        ),
        key=lambda link: link.last_seen,
        reverse=True,
    )


def _profiles_matching_emails(addresses):
    """Return EmailMatches for every profile (any org) using one of ``addresses``."""
    addresses = {_normalize(address) for address in addresses if address}
    if not addresses:
        return []
    matches = []
    for profile_type, model in PROFILE_MODELS.items():
        query = Q()
        for address in addresses:
            query |= Q(personal_email__iexact=address) | Q(org_email__iexact=address)
        allowed = _adult_email_allowed if model is Adult else _student_email_allowed
        for profile in model.all_objects.filter(query).select_related("organization"):
            for address in sorted(addresses):
                fields = [
                    field_name
                    for field_name in ("personal_email", "org_email")
                    if _normalize(getattr(profile, field_name)) == address
                ]
                if fields:
                    matches.append(
                        EmailMatch(
                            ref=ProfileRef(profile_type, profile),
                            address=address,
                            fields=fields,
                            allowed_by_live_login=allowed(profile, address),
                        )
                    )
    return matches


def _audit_for_profile_links(query):
    return list(
        AuditLog.objects.filter(event=AuditEvent.PROFILE_LINK_CHANGED)
        .filter(query)
        .select_related("actor")
        .order_by("-timestamp")[:AUDIT_TRAIL_LIMIT]
    )


def predict_code_login_links(user):
    """Mirror ``link_unclaimed_profiles`` for each of ``user``'s verified addresses.

    Live code login links using the one address the person signed in with, so
    each verified address is evaluated independently.
    """
    addresses = sorted(
        {
            _normalize(address)
            for address in EmailAddress.objects.filter(
                user=user, verified=True
            ).values_list("email", flat=True)
            if address
        }
    )
    has_adult = Adult.objects.filter(user=user).exists()
    has_student = Student.objects.filter(user=user).exists()
    outcomes = []
    for address in addresses:
        for profile_type, model, allowed, already_linked in (
            ("adult", Adult, _adult_email_allowed, has_adult),
            ("student", Student, _student_email_allowed, has_student),
        ):
            if already_linked:
                continue
            candidates = [
                profile
                for profile in model.objects.filter(user__isnull=True)
                .filter(
                    Q(personal_email__iexact=address) | Q(org_email__iexact=address)
                )
                .select_related("organization")
                if allowed(profile, address)
            ]
            if not candidates:
                continue
            outcomes.append(
                CodeLoginOutcome(
                    address=address,
                    type=profile_type,
                    candidates=[ProfileRef(profile_type, p) for p in candidates],
                    skipped_reason=(
                        f"{len(candidates)} matching profiles; none would be linked."
                        if len(candidates) > 1
                        else ""
                    ),
                )
            )
    return outcomes


def _legacy_roles(user, memberships):
    """Roles the legacy (membership-less) fallback grants, per active organization."""
    from programs.permission_views import get_user_role

    if user.is_superuser or memberships:
        return []
    roles = []
    for organization in Organization.objects.filter(is_active=True).order_by("name"):
        role = get_user_role(user, organization)
        if role:
            roles.append((organization, role))
    return roles


# ---------------------------------------------------------------- user view
def investigate_user(user):
    user_investigation = UserInvestigation(user=user)
    user_investigation.addresses = list(
        EmailAddress.objects.filter(user=user).order_by("-primary", "email")
    )
    user_investigation.groups = sorted(user.groups.values_list("name", flat=True))
    user_investigation.memberships = list(
        UserOrganizationMembership.objects.filter(user=user)
        .select_related("organization")
        .order_by("organization__name", "role")
    )
    user_investigation.ownership = (
        AccountOwnership.objects.filter(user=user)
        .select_related("organization")
        .first()
    )
    for profile_type, model in PROFILE_MODELS.items():
        for profile in model.all_objects.filter(user=user).select_related(
            "organization"
        ):
            user_investigation.linked_profiles.append(ProfileRef(profile_type, profile))

    user_investigation.history = _history_for_users([user.pk])
    user_investigation.link_audit = _audit_for_profile_links(
        Q(before__user_id=user.pk) | Q(after__user_id=user.pk)
    )
    user_investigation.account_audit = list(
        AuditLog.objects.filter(resource_type="User", resource_id=str(user.pk))
        .select_related("actor")
        .order_by("-timestamp")[:AUDIT_TRAIL_LIMIT]
    )

    for model, fk in _user_fk_fields():
        count = model._base_manager.filter(**{fk.name: user.pk}).count()
        if not count:
            continue
        row = (model._meta.label_lower, fk.name, count)
        if any(f.name == "pgh_obj" for f in model._meta.fields):
            user_investigation.history_references.append(row)
        else:
            user_investigation.references.append(row)

    account_addresses = {a.email for a in user_investigation.addresses}
    if user.email:
        account_addresses.add(user.email)
    user_investigation.email_matches = _profiles_matching_emails(account_addresses)
    user_investigation.code_login = predict_code_login_links(user)
    user_investigation.legacy_roles = _legacy_roles(
        user, user_investigation.memberships
    )
    user_investigation.findings = _user_findings(user_investigation)
    return user_investigation


def _user_findings(user_investigation):
    user = user_investigation.user
    findings = []
    linked_keys = {
        (ref.type, ref.profile.pk) for ref in user_investigation.linked_profiles
    }
    history_keys = {(link.type, link.profile_id) for link in user_investigation.history}

    if user_investigation.legacy_roles:
        roles = ", ".join(
            f"{role} in {organization.name}"
            for organization, role in user_investigation.legacy_roles
        )
        findings.append(
            Finding(
                DANGER if not user_investigation.linked_profiles else WARNING,
                "No organization memberships, so the legacy profile/group fallback "
                f"applies in every organization: {roles}.",
            )
        )

    for outcome in user_investigation.code_login:
        if not outcome.would_link:
            findings.append(
                Finding(
                    INFO,
                    f"Code login with {outcome.address} matches "
                    f"{len(outcome.candidates)} unlinked {outcome.type} profiles; "
                    "live login skips ambiguous matches.",
                )
            )
            continue
        ref = outcome.candidates[0]
        message = (
            f"The next code login with {outcome.address} would automatically link "
            f"{ref.label} ({ref.profile.display_name}"
            f"{', ' + ref.profile.organization.name if ref.profile.organization else ''})"
            f" and grant its roles."
        )
        if history_keys and (ref.type, ref.profile.pk) not in history_keys:
            message += " Profile history has never linked this account to that profile."
        message += (
            " This applies only until the switch-over. If this is the right person, "
            "no action is needed; if not, correct the profile's email first."
        )
        findings.append(Finding(DANGER, message))

    if not user_investigation.linked_profiles and not user.is_superuser:
        lost = [
            link for link in user_investigation.history if not link.currently_linked
        ]
        if lost:
            findings.append(
                Finding(
                    WARNING,
                    "Floating account: profile history shows it was previously linked to "
                    + ", ".join(link.label for link in lost)
                    + ".",
                )
            )
        elif user.is_active and not user_investigation.memberships:
            findings.append(
                Finding(
                    WARNING,
                    "Active account with no linked profile, no memberships, and no "
                    "profile history.",
                )
            )

    for match in user_investigation.email_matches:
        key = (match.ref.type, match.ref.profile.pk)
        if key in linked_keys:
            continue
        other_user_id = match.ref.profile.user_id
        if other_user_id:
            findings.append(
                Finding(
                    WARNING,
                    f"{match.address} is also a contact email on {match.ref.label}, "
                    f"which is linked to user #{other_user_id}. This may be a shared "
                    "mailbox; a matching address does not establish identity.",
                )
            )
        elif history_keys and key not in history_keys:
            findings.append(
                Finding(
                    WARNING,
                    f"Contact-email match with unlinked {match.ref.label} is not "
                    "supported by history: this account was previously linked only to "
                    + ", ".join(sorted(f"{t.title()} #{pk}" for t, pk in history_keys))
                    + ".",
                )
            )

    if (
        len(
            {
                (match.ref.type, match.ref.profile.pk)
                for match in user_investigation.email_matches
            }
        )
        > 1
    ):
        findings.append(
            Finding(
                INFO,
                "This account's addresses appear on more than one profile.",
            )
        )
    return findings


# ------------------------------------------------------------- profile view
def investigate_profile(profile_type, profile):
    profile_investigation = ProfileInvestigation(ref=ProfileRef(profile_type, profile))
    profile_investigation.history = _history_for_profiles(profile_type, [profile.pk])
    profile_investigation.link_audit = _audit_for_profile_links(
        Q(resource_type=type(profile).__name__, resource_id=str(profile.pk))
    )

    contacts = {
        _normalize(getattr(profile, name))
        for name in ("personal_email", "org_email")
        if getattr(profile, name)
    }
    allowed = (
        _adult_email_allowed if profile_type == "adult" else _student_email_allowed
    )
    profile_investigation.contact_policy = [
        (address, allowed(profile, address)) for address in sorted(contacts)
    ]

    if contacts:
        address_query = Q()
        user_query = Q()
        for address in contacts:
            address_query |= Q(email__iexact=address)
            user_query |= Q(email__iexact=address)
        accounts = {}
        for row in EmailAddress.objects.filter(address_query).select_related("user"):
            accounts.setdefault(row.user_id, {"user": row.user, "addresses": []})
            accounts[row.user_id]["addresses"].append(
                (_normalize(row.email), row.verified, "login address")
            )
        for user in User.objects.filter(user_query):
            accounts.setdefault(user.pk, {"user": user, "addresses": []})
            accounts[user.pk]["addresses"].append(
                (_normalize(user.email), True, "account email")
            )
        for entry in accounts.values():
            entry["would_link"] = any(
                outcome.would_link
                and outcome.candidates[0].type == profile_type
                and outcome.candidates[0].profile.pk == profile.pk
                for outcome in predict_code_login_links(entry["user"])
            )
        profile_investigation.matching_accounts = sorted(
            accounts.values(), key=lambda entry: entry["user"].pk
        )
        profile_investigation.shared_profiles = [
            match
            for match in _profiles_matching_emails(contacts)
            if not (
                match.ref.type == profile_type and match.ref.profile.pk == profile.pk
            )
        ]

    profile_investigation.findings = _profile_findings(profile_investigation)
    return profile_investigation


def _profile_findings(investigation):
    profile = investigation.ref.profile
    findings = []
    prior = [link for link in investigation.history if link.user_id != profile.user_id]

    if profile.user_id is None and prior:
        findings.append(
            Finding(
                WARNING,
                "Unlinked profile with prior accounts in its history: "
                + ", ".join(
                    f"user #{link.user_id}"
                    + ("" if link.user else " (deleted)")
                    + f" until {link.last_seen:%Y-%m-%d}"
                    for link in prior
                )
                + ".",
            )
        )
    elif profile.user_id and prior:
        findings.append(
            Finding(
                INFO,
                "This profile has been linked to other accounts before: "
                + ", ".join(f"user #{link.user_id}" for link in prior)
                + ".",
            )
        )

    for entry in investigation.matching_accounts:
        if not entry["would_link"]:
            continue
        message = (
            f"User #{entry['user'].pk} would be linked to this profile on its next "
            "code login, based only on a matching verified address."
        )
        if investigation.history and entry["user"].pk not in {
            link.user_id for link in investigation.history
        }:
            message += " Profile history has never linked that account."
        if (
            investigation.ref.type == "adult"
            and not profile.login_enabled
            and not (profile.is_parent or profile.is_alumni)
        ):
            message += (
                " Login is disabled for this adult, so the link would create "
                "memberships and then deactivate the account."
            )
        message += (
            " This applies only until the switch-over. If that account is this "
            "person, no action is needed; if not, correct the profile's email first."
        )
        findings.append(Finding(DANGER, message))

    if investigation.shared_profiles:
        others = sorted(
            {match.ref.label for match in investigation.shared_profiles},
        )
        findings.append(
            Finding(
                WARNING,
                "A contact email on this profile is also used by "
                + ", ".join(others)
                + ". Shared mailboxes cannot identify one person.",
            )
        )

    if profile.user_id and profile.user and not profile.user.is_active:
        findings.append(Finding(INFO, "The linked account is inactive."))
    if profile.is_incomplete_application_profile:
        findings.append(
            Finding(
                INFO,
                "Incomplete application profile; live code login does not link it.",
            )
        )
    return findings


# ------------------------------------------------------ disconnected report
@dataclass
class Suggestion:
    label: str
    ref: ProfileRef
    user: object
    method: str
    assessment: str
    detail: str
    ambiguous: bool = False


def build_disconnected_report():
    """Return floating users, lost profile links, and assessed suggestions."""
    command = DisconnectedAccountsCommand()
    floating, unlinked_students, unlinked_adults = command._collect()
    fixable = [u for u in floating if not (u.is_staff or u.is_superuser)]
    unambiguous, ambiguous = _find_pairs(
        fixable, command._candidates(unlinked_students, unlinked_adults)
    )

    floating_ids = [user.pk for user in floating]
    user_history = defaultdict(list)
    for link in _history_for_users(floating_ids) if floating_ids else []:
        user_history[link.user_id].append(link)

    membership_counts = dict(
        UserOrganizationMembership.objects.filter(user_id__in=floating_ids)
        .values("user_id")
        .annotate(total=Count("pk"))
        .values_list("user_id", "total")
    )
    groups = defaultdict(list)
    for user_id, name in User.groups.through.objects.filter(
        user_id__in=floating_ids
    ).values_list("user_id", "group__name"):
        groups[user_id].append(name)

    floating_rows = [
        {
            "user": user,
            "history": user_history.get(user.pk, []),
            "memberships": membership_counts.get(user.pk, 0),
            "groups": sorted(groups.get(user.pk, [])),
            "legacy_role_risk": bool(
                not user.is_superuser
                and not membership_counts.get(user.pk)
                and groups.get(user.pk)
            ),
        }
        for user in floating
    ]

    profile_history = {}
    lost_links = []
    never_linked = 0
    for profile_type, profiles in (
        ("student", unlinked_students),
        ("adult", unlinked_adults),
    ):
        by_profile = defaultdict(list)
        if profiles:
            for link in _history_for_profiles(profile_type, [p.pk for p in profiles]):
                by_profile[link.profile_id].append(link)
        for profile in profiles:
            links = by_profile.get(profile.pk, [])
            profile_history[(profile_type, profile.pk)] = links
            if links:
                lost_links.append(
                    {"ref": ProfileRef(profile_type, profile), "history": links}
                )
            else:
                never_linked += 1

    suggestions = []
    for pairs, is_ambiguous in ((unambiguous, False), (ambiguous, True)):
        for label, profile, user, method in pairs:
            profile_type = label.lower()
            assessment, detail = _assess_pair(
                profile_type,
                profile,
                user,
                profile_history.get((profile_type, profile.pk), []),
                user_history.get(user.pk, []),
            )
            suggestions.append(
                Suggestion(
                    label=label,
                    ref=ProfileRef(profile_type, profile),
                    user=user,
                    method=method,
                    assessment=assessment,
                    detail=detail,
                    ambiguous=is_ambiguous,
                )
            )

    return {
        "floating": floating_rows,
        "lost_links": lost_links,
        "never_linked_count": never_linked,
        "suggestions": suggestions,
    }


def _assess_pair(profile_type, profile, user, profile_links, user_links):
    if any(link.user_id == user.pk for link in profile_links):
        return "supported", "Profile history shows this account was linked."
    other_profiles = [
        link.label
        for link in user_links
        if (link.type, link.profile_id) != (profile_type, profile.pk)
    ]
    other_users = [f"user #{link.user_id}" for link in profile_links]
    if other_profiles or other_users:
        parts = []
        if other_profiles:
            parts.append(
                "account was linked to " + ", ".join(sorted(set(other_profiles)))
            )
        if other_users:
            parts.append("profile was linked to " + ", ".join(sorted(set(other_users))))
        return "contradicted", "History disagrees: " + "; ".join(parts) + "."
    return "unknown", "No profile history for either record."
