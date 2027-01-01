"""Preview-then-confirm repairs for disconnected user accounts.

Each repair has a read-only ``plan_*`` function and an ``apply_*`` function.
``apply_*`` locks the account, rebuilds the plan, and refuses to act when the
plan is refused or when the account fingerprint differs from the one the
operator reviewed. Every applied repair writes an audit entry that carries the
operator and their reason; the change rolls back if that entry fails.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from allauth.account.models import EmailAddress
from django.apps import apps
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction

from audit.events import AuditEvent
from audit.models import LoginAddressAuditDetail
from audit.service import log_event
from calendar_feeds.models import UserCalendarToken
from organizations.models import AccountOwnership, UserOrganizationMembership
from programs.models import Adult, Student

User = get_user_model()

# Groups the legacy (membership-less) role fallback in get_user_role reads.
LEGACY_ROLE_GROUPS = ("LeadMentor", "Mentor", "Parent", "Student")
MIN_REASON_LENGTH = 10
RETIRED_USERNAME = "retired-user-{pk}"
# LoginAddressAuditDetail.new_address is required; record why it has no value.
RETIRED_ADDRESS_MARKER = "(removed; account retired)"


class RepairRefused(Exception):
    """The repair is not allowed or the reviewed preview is stale."""


def account_fingerprint(user):
    """Digest of the account state an operator reviews before a repair."""
    state = {
        "user": [
            user.username,
            user.email,
            user.is_active,
            user.is_staff,
            user.is_superuser,
        ],
        "addresses": sorted(
            [pk, (email or "").lower(), verified, primary]
            for pk, email, verified, primary in EmailAddress.objects.filter(
                user=user
            ).values_list("pk", "email", "verified", "primary")
        ),
        "groups": sorted(user.groups.values_list("pk", flat=True)),
        "permissions": sorted(user.user_permissions.values_list("pk", flat=True)),
        "memberships": sorted(
            list(row)
            for row in UserOrganizationMembership.objects.filter(user=user).values_list(
                "pk", "organization_id", "role", "is_active"
            )
        ),
        "adults": sorted(
            Adult._base_manager.filter(user=user).values_list("pk", flat=True)
        ),
        "students": sorted(
            Student._base_manager.filter(user=user).values_list("pk", flat=True)
        ),
        "ownership": sorted(
            AccountOwnership.objects.filter(user=user).values_list("pk", flat=True)
        ),
        "calendar_tokens": UserCalendarToken.objects.filter(user=user).count(),
    }
    payload = json.dumps(state, sort_keys=True, default=str).encode()
    return hashlib.sha256(payload).hexdigest()


def _clean_reason(reason):
    reason = (reason or "").strip()
    if len(reason) < MIN_REASON_LENGTH:
        raise RepairRefused(
            f"A reason of at least {MIN_REASON_LENGTH} characters is required."
        )
    return reason


def _is_linked(user):
    return (
        Adult._base_manager.filter(user=user).exists()
        or Student._base_manager.filter(user=user).exists()
    )


def _lock_account(user_id):
    user = User._base_manager.select_for_update().filter(pk=user_id).first()
    if user is None:
        raise RepairRefused("The selected account does not exist.")
    list(EmailAddress.objects.select_for_update().filter(user=user))
    list(UserOrganizationMembership.objects.select_for_update().filter(user=user))
    list(AccountOwnership.objects.select_for_update().filter(user=user))
    list(Adult._base_manager.select_for_update().filter(user=user))
    list(Student._base_manager.select_for_update().filter(user=user))
    return user


def _check_fingerprint(user, expected):
    if not expected or account_fingerprint(user) != expected:
        raise RepairRefused(
            "The account changed after the preview was generated. Review the "
            "current preview and try again."
        )


def _require_audit(entry, action):
    if entry is None:
        raise RepairRefused(f"Audit logging failed; the {action} was not applied.")
    return entry


def _base_refusals(user):
    refusals = []
    if user.is_superuser or user.is_staff:
        refusals.append("Staff and superuser accounts cannot be changed here.")
    if _is_linked(user):
        refusals.append(
            "The account is linked to a Student or Adult profile; only floating "
            "accounts can be changed here."
        )
    return refusals


# ------------------------------------------------------------- profile link
@dataclass
class LinkPlan:
    user: object
    profile_type: str
    profile: object
    fingerprint: str
    assessment: str = "unknown"
    assessment_detail: str = ""
    refusals: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def allowed(self):
        return not self.refusals

    @property
    def requires_history_acknowledgement(self):
        return self.assessment == "contradicted"


def plan_profile_link(user, profile_type, profile):
    """Preview linking a floating account to an unlinked profile.

    The ``find_disconnected_accounts --fix`` command repeats every check under
    row locks when the link is applied.
    """
    from organizations.account_investigation import (
        _assess_pair,
        _history_for_profiles,
        _history_for_users,
    )

    plan = LinkPlan(
        user=user,
        profile_type=profile_type,
        profile=profile,
        fingerprint=account_fingerprint(user),
        refusals=_base_refusals(user),
    )
    if profile.user_id is not None:
        plan.refusals.append("The profile is already linked to an account.")
    if profile.organization_id is None:
        plan.refusals.append("The profile has no organization.")
    if user.username == RETIRED_USERNAME.format(pk=user.pk):
        plan.refusals.append("Retired accounts cannot be linked.")
    ownership = AccountOwnership.objects.filter(user=user).first()
    if ownership is not None and ownership.organization_id != profile.organization_id:
        plan.refusals.append("The account has platform or foreign ownership.")
    if (
        UserOrganizationMembership.objects.filter(user=user)
        .exclude(organization_id=profile.organization_id)
        .exists()
    ):
        plan.refusals.append("The account has a membership in another organization.")
    if not user.is_active:
        plan.warnings.append("The account is inactive; linking does not reactivate it.")
    plan.assessment, plan.assessment_detail = _assess_pair(
        profile_type,
        profile,
        user,
        _history_for_profiles(profile_type, [profile.pk]),
        _history_for_users([user.pk]),
    )
    return plan


# ------------------------------------------------------------------ retire
@dataclass
class RetirementPlan:
    user: object
    fingerprint: str
    refusals: list = field(default_factory=list)
    addresses: list = field(default_factory=list)
    groups: list = field(default_factory=list)
    permission_count: int = 0
    active_memberships: list = field(default_factory=list)
    has_calendar_token: bool = False
    new_username: str = ""
    removed_identifiers: list = field(default_factory=list)

    @property
    def allowed(self):
        return not self.refusals


def plan_retirement(user):
    plan = RetirementPlan(
        user=user,
        fingerprint=account_fingerprint(user),
        refusals=_base_refusals(user),
        addresses=list(
            EmailAddress.objects.filter(user=user).order_by("-primary", "email")
        ),
        groups=sorted(user.groups.values_list("name", flat=True)),
        permission_count=user.user_permissions.count(),
        active_memberships=list(
            UserOrganizationMembership.objects.filter(user=user, is_active=True)
            .select_related("organization")
            .order_by("organization__name", "role")
        ),
        has_calendar_token=UserCalendarToken.objects.filter(user=user).exists(),
        new_username=RETIRED_USERNAME.format(pk=user.pk),
    )
    if AccountOwnership.objects.filter(user=user).exists():
        plan.refusals.append(
            "The account has staged ownership; review it with the ownership "
            "tools before retiring it."
        )
    if (
        User._base_manager.filter(username=plan.new_username)
        .exclude(pk=user.pk)
        .exists()
    ):
        plan.refusals.append(f"Another account already uses {plan.new_username}.")
    if (
        not user.is_active
        and user.username == plan.new_username
        and not user.email
        and not plan.addresses
    ):
        plan.refusals.append("The account is already retired.")

    identifiers = {(a.email or "").strip().lower() for a in plan.addresses}
    identifiers.add((user.email or "").strip().lower())
    if "@" in user.username:
        identifiers.add(user.username.strip().lower())
    plan.removed_identifiers = sorted(value for value in identifiers if value)
    return plan


def apply_retirement(user_id, *, reason, expected_fingerprint, actor=None):
    """Retire a floating account so it can neither sign in nor claim profiles."""
    reason = _clean_reason(reason)
    with transaction.atomic():
        user = _lock_account(user_id)
        plan = plan_retirement(user)
        if plan.refusals:
            raise RepairRefused(" ".join(plan.refusals))
        _check_fingerprint(user, expected_fingerprint)

        before = {
            "is_active": user.is_active,
            "username_replaced": user.username != plan.new_username,
            "had_account_email": bool(user.email),
            "login_addresses": len(plan.addresses),
            "verified_login_addresses": sum(1 for a in plan.addresses if a.verified),
            "groups": plan.groups,
            "permissions": plan.permission_count,
            "active_membership_ids": [m.pk for m in plan.active_memberships],
            "calendar_token": plan.has_calendar_token,
        }

        EmailAddress.objects.filter(user=user).delete()
        UserCalendarToken.objects.filter(user=user).delete()
        user.groups.clear()
        user.user_permissions.clear()
        UserOrganizationMembership.objects.filter(
            pk__in=[m.pk for m in plan.active_memberships]
        ).update(is_active=False)

        user.username = plan.new_username
        user.email = ""
        user.is_active = False
        update_fields = ["username", "email", "is_active"]
        if user.has_usable_password():
            user.set_unusable_password()
            update_fields.append("password")
        user.save(update_fields=update_fields)

        # This is an audit flag, not a calendar credential.
        calendar_state = {"calendar_token": False}  # nosec B105
        _require_audit(
            log_event(
                event=AuditEvent.ACCOUNT_DEACTIVATED,
                resource=user,
                actor=actor,
                before=before,
                after={
                    "is_active": False,
                    "login_addresses": 0,
                    "groups": [],
                    "permissions": 0,
                    "active_membership_ids": [],
                    **calendar_state,
                },
                notes=f"Account retired by platform repair. Reason: {reason}",
            ),
            "retirement",
        )
        # Keep removed identifiers recoverable without placing them in the
        # plaintext audit payload or log stream.
        for identifier in plan.removed_identifiers:
            entry = _require_audit(
                log_event(
                    event=AuditEvent.LOGIN_ADDRESS_REPLACED,
                    resource=user,
                    actor=actor,
                    before={"login_identifier_removed": True},
                    notes="Login identifier removed during account retirement.",
                ),
                "retirement",
            )
            LoginAddressAuditDetail.objects.create(
                audit_log=entry,
                old_address=identifier,
                new_address=RETIRED_ADDRESS_MARKER,
            )
    return plan


# ------------------------------------------------------- legacy role groups
@dataclass
class LegacyGroupPlan:
    user: object
    fingerprint: str
    refusals: list = field(default_factory=list)
    groups: list = field(default_factory=list)

    @property
    def allowed(self):
        return not self.refusals


def plan_legacy_group_removal(user):
    plan = LegacyGroupPlan(
        user=user,
        fingerprint=account_fingerprint(user),
        refusals=_base_refusals(user),
        groups=sorted(
            user.groups.filter(name__in=LEGACY_ROLE_GROUPS).values_list(
                "name", flat=True
            )
        ),
    )
    if UserOrganizationMembership.objects.filter(user=user).exists():
        plan.refusals.append(
            "The account has organization memberships, so the legacy group "
            "fallback does not apply."
        )
    if not plan.groups:
        plan.refusals.append("The account has no legacy role groups.")
    return plan


def apply_legacy_group_removal(user_id, *, reason, expected_fingerprint, actor=None):
    """Remove role groups that grant a floating account roles in every org."""
    reason = _clean_reason(reason)
    with transaction.atomic():
        user = _lock_account(user_id)
        plan = plan_legacy_group_removal(user)
        if plan.refusals:
            raise RepairRefused(" ".join(plan.refusals))
        _check_fingerprint(user, expected_fingerprint)

        all_groups = sorted(user.groups.values_list("name", flat=True))
        user.groups.remove(*user.groups.filter(name__in=plan.groups))
        _require_audit(
            log_event(
                event=AuditEvent.ROLE_CHANGED,
                resource=user,
                actor=actor,
                before={"groups": all_groups},
                after={"groups": sorted(user.groups.values_list("name", flat=True))},
                notes=f"Legacy role groups removed by platform repair. Reason: {reason}",
            ),
            "group removal",
        )
    return plan


# ------------------------------------------------------------ account merge
MERGED_ADDRESS_MARKER = "(removed; account merged into user #{pk})"
MEMBERSHIP_MISMATCH = "Cannot merge accounts with different organization memberships."


def is_history_model(model):
    """pghistory snapshots record who was linked at the time; never rewrite them."""
    return any(f.name == "pgh_obj" for f in model._meta.get_fields())


def user_relation_fields():
    """Yield (model, field) for every stored non-M2M relation to the User model."""
    skip = {EmailAddress._meta.label_lower}
    for model in apps.get_models():
        # Proxy models (e.g. pghistory.MiddlewareEvents) expose computed fields.
        if model._meta.proxy or model._meta.managed is False:
            continue
        if model._meta.label_lower in skip:
            continue
        for relation in model._meta.get_fields():
            if (
                getattr(relation, "is_relation", False)
                and hasattr(relation, "related_model")
                and relation.related_model is User
                and not getattr(relation, "many_to_many", False)
            ):
                yield model, relation


def organization_membership_tuples(user, *, lock=False):
    memberships = UserOrganizationMembership.objects.filter(user_id=user.pk)
    if lock:
        memberships = memberships.select_for_update()
    return set(memberships.values_list("organization_id", "role", "is_active"))


def merge_fingerprint(source, target):
    combined = f"{account_fingerprint(source)}:{account_fingerprint(target)}"
    return hashlib.sha256(combined.encode()).hexdigest()


@dataclass
class MergePlan:
    source: object
    target: object
    fingerprint: str
    refusals: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    emails: list = field(default_factory=list)
    groups_added: list = field(default_factory=list)
    permissions_added: int = 0
    references: list = field(default_factory=list)
    history: list = field(default_factory=list)
    fields: list = field(default_factory=list)
    membership_rows: list = field(default_factory=list)
    memberships_match: bool = True

    @property
    def allowed(self):
        return not self.refusals

    @property
    def has_changes(self):
        return bool(
            self.emails
            or self.groups_added
            or self.permissions_added
            or self.references
            or self.fields
        )


def _membership_rows(source, target):
    from organizations.models import Organization

    def by_key(user):
        return {
            (org_id, role): is_active
            for org_id, role, is_active in organization_membership_tuples(user)
        }

    source_rows, target_rows = by_key(source), by_key(target)
    keys = sorted(set(source_rows) | set(target_rows))
    names = Organization.objects.in_bulk({org_id for org_id, _ in keys})
    return [
        {
            "organization": names.get(org_id),
            "role": role,
            "source": source_rows.get((org_id, role)),
            "target": target_rows.get((org_id, role)),
            "same": source_rows.get((org_id, role)) == target_rows.get((org_id, role)),
        }
        for org_id, role in keys
    ]


def plan_account_merge(source, target):
    """Preview folding ``source`` into ``target``; ``source`` is then deleted."""
    plan = MergePlan(
        source=source, target=target, fingerprint=merge_fingerprint(source, target)
    )
    if source.pk == target.pk:
        plan.refusals.append("The source and target must be different accounts.")
        return plan
    if source.is_superuser or source.is_staff:
        plan.refusals.append("Staff and superuser accounts cannot be merged away.")
    if target.username == RETIRED_USERNAME.format(pk=target.pk):
        plan.refusals.append("Accounts cannot be merged into a retired account.")
    if AccountOwnership.objects.filter(user=source).exists():
        plan.refusals.append(
            "The source account has staged ownership; review it with the "
            "ownership tools first."
        )
    plan.membership_rows = _membership_rows(source, target)
    plan.memberships_match = organization_membership_tuples(
        source
    ) == organization_membership_tuples(target)
    if not plan.memberships_match:
        plan.refusals.append(MEMBERSHIP_MISMATCH)

    target_emails = {
        (email or "").lower()
        for email in EmailAddress.objects.filter(user=target).values_list(
            "email", flat=True
        )
    }
    for address in EmailAddress.objects.filter(user=source).order_by("email"):
        plan.emails.append(
            {
                "email": address.email,
                "primary": address.primary,
                "verified": address.verified,
                "duplicate": (address.email or "").lower() in target_emails,
            }
        )

    target_group_ids = set(target.groups.values_list("pk", flat=True))
    plan.groups_added = sorted(
        source.groups.exclude(pk__in=target_group_ids).values_list("name", flat=True)
    )
    plan.permissions_added = source.user_permissions.exclude(
        pk__in=target.user_permissions.values_list("pk", flat=True)
    ).count()

    for model, relation in user_relation_fields():
        manager = model._base_manager
        count = manager.filter(**{relation.name: source}).count()
        if not count:
            continue
        label = model._meta.label_lower
        if is_history_model(model):
            plan.history.append((label, relation.name, count))
            continue
        plan.references.append((label, relation.name, count))
        if (
            relation.unique
            and model is not UserOrganizationMembership
            and manager.filter(**{relation.name: target}).exists()
        ):
            plan.refusals.append(
                f"Both accounts have a {label}.{relation.name} record, which "
                "allows only one per account; resolve it first."
            )

    for name in ("first_name", "last_name"):
        if not getattr(target, name) and getattr(source, name):
            plan.fields.append((name, getattr(source, name)))

    legacy_added = [name for name in plan.groups_added if name in LEGACY_ROLE_GROUPS]
    if (
        legacy_added
        and not UserOrganizationMembership.objects.filter(user=target).exists()
    ):
        plan.warnings.append(
            "The target has no organization memberships, so the copied "
            f"{', '.join(legacy_added)} group(s) give it that role in every "
            "organization."
        )
    if not target.is_active:
        plan.warnings.append(
            "The target account is inactive; merging does not reactivate it."
        )
    return plan


def _apply_account_merge(source, target, plan):
    target_emails = {
        (email or "").lower()
        for email in EmailAddress.objects.filter(user=target).values_list(
            "email", flat=True
        )
    }
    target_has_primary = EmailAddress.objects.filter(user=target, primary=True).exists()
    for address in EmailAddress.objects.filter(user=source):
        if (address.email or "").lower() in target_emails:
            address.delete()
            continue
        address.user = target
        if address.primary:
            address.primary = not target_has_primary
            target_has_primary = target_has_primary or address.primary
        address.save(update_fields=["user", "primary"])
        target_emails.add((address.email or "").lower())

    for through in (User.groups.through, User.user_permissions.through):
        user_fk = through._meta.get_field("user")
        related_fk = next(
            f for f in through._meta.fields if f is not user_fk and f.is_relation
        )
        for row in through.objects.filter(user_id=source.pk):
            value = getattr(row, related_fk.name)
            if not through.objects.filter(
                user_id=target.pk, **{related_fk.name: value}
            ).exists():
                through.objects.create(user_id=target.pk, **{related_fk.name: value})

    for label, name, _count in plan.references:
        model = apps.get_model(label)
        if model is UserOrganizationMembership and name == "user":
            # Identical membership sets were verified; keep the target's rows.
            model.objects.filter(user=source).delete()
            continue
        model._base_manager.filter(**{name: source}).update(**{name: target})

    if plan.fields:
        User.objects.filter(pk=target.pk).update(**dict(plan.fields))

    source.delete()


def _account_identifiers(user):
    values = {
        (email or "").strip().lower()
        for email in EmailAddress.objects.filter(user=user).values_list(
            "email", flat=True
        )
    }
    values.add((user.email or "").strip().lower())
    if "@" in user.username:
        values.add(user.username.strip().lower())
    return {value for value in values if value}


def apply_account_merge(
    source_id, target_id, *, reason="", expected_fingerprint=None, actor=None
):
    """Fold one account into another under locks; the source is deleted.

    ``expected_fingerprint`` pins the reviewed preview. The platform page always
    supplies it; the command accepts it optionally for compatibility.
    """
    reason = _clean_reason(reason) if reason else ""
    if source_id == target_id:
        raise RepairRefused("The source and target must be different accounts.")
    with transaction.atomic():
        locked = {pk: _lock_account(pk) for pk in sorted((source_id, target_id))}
        source, target = locked[source_id], locked[target_id]
        organization_membership_tuples(source, lock=True)
        organization_membership_tuples(target, lock=True)
        plan = plan_account_merge(source, target)
        if plan.refusals:
            raise RepairRefused(" ".join(plan.refusals))
        if (
            expected_fingerprint is not None
            and plan.fingerprint != expected_fingerprint
        ):
            raise RepairRefused(
                "An account changed after the preview was generated. Review the "
                "current preview and try again."
            )

        source_pk = source.pk
        identifiers = _account_identifiers(source)
        before = {
            "source_user_id": source_pk,
            "login_addresses": len(plan.emails),
            "groups_added": plan.groups_added,
            "permissions_added": plan.permissions_added,
            "references": {
                f"{label}.{name}": count for label, name, count in plan.references
            },
            "history_rows_unchanged": sum(count for *_, count in plan.history),
        }
        try:
            with transaction.atomic():
                _apply_account_merge(source, target, plan)
        except IntegrityError as exc:
            raise RepairRefused(
                "The merge conflicts with records already on the target account; "
                "nothing was changed."
            ) from exc

        target.refresh_from_db()
        notes = f"User #{source_pk} merged into user #{target.pk}."
        if reason:
            notes += f" Reason: {reason}"
        _require_audit(
            log_event(
                event=AuditEvent.RECORDS_MERGED,
                resource=target,
                actor=actor,
                before=before,
                after={"target_user_id": target.pk, "source_deleted": True},
                notes=notes,
            ),
            "merge",
        )
        for identifier in sorted(identifiers - _account_identifiers(target)):
            entry = _require_audit(
                log_event(
                    event=AuditEvent.LOGIN_ADDRESS_REPLACED,
                    resource=target,
                    actor=actor,
                    before={"login_identifier_removed": True},
                    notes=(
                        f"Login identifier of merged user #{source_pk} was not "
                        "carried to the target."
                    ),
                ),
                "merge",
            )
            LoginAddressAuditDetail.objects.create(
                audit_log=entry,
                old_address=identifier,
                new_address=MERGED_ADDRESS_MARKER.format(pk=target.pk),
            )
    return plan
