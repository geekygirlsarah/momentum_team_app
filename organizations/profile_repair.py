"""Preview-then-confirm profile repairs for platform administrators.

These wrap the existing ``find_duplicate_parents``,
``find_disassociated_parents``, and ``backfill_profile_memberships`` logic so
one finding can be reviewed and fixed at a time. Every applied repair rechecks
its preview under row locks, requires a reason, and writes an audit entry that
carries the operator; the change rolls back if that entry fails.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction

from audit.events import AuditEvent
from audit.service import log_event
from organizations.account_repair import RepairRefused, _clean_reason, _require_audit
from organizations.models import AccountOwnership, UserOrganizationMembership
from programs.management.commands.find_disassociated_parents import (
    _ISSUE_STATUSES,
    DISASSOCIATED,
    analyze_application,
    converted_applications,
    link_disassociated_parent,
)
from programs.management.commands.find_duplicate_parents import (
    _group_has_multiple_logins,
    _load_relationships,
    _name_key,
    _pick_keep,
    find_duplicate_groups,
)
from programs.models import Adult, Student

STALE_PREVIEW = (
    "The records changed after the preview was generated. Review the current "
    "preview and try again."
)


def _fingerprint(state):
    payload = json.dumps(state, sort_keys=True, default=str).encode()
    return hashlib.sha256(payload).hexdigest()


# --------------------------------------------------------- duplicate parents
def duplicate_parent_report():
    """Duplicate parent groups, each with its suggested surviving record."""
    parents = list(
        Adult.objects.filter(is_parent=True)
        .order_by("pk")
        .select_related("organization", "user")
        .prefetch_related("students")
    )
    strong, review = find_duplicate_groups(parents)
    relations = _load_relationships(parents)
    for group in strong + review:
        keep = _pick_keep(group["adults"])
        group["keep"] = keep
        group["organization"] = keep.organization
        group["multiple_logins"] = _group_has_multiple_logins(group)
        group["rows"] = [
            {
                "adult": adult,
                "is_keep": adult.pk == keep.pk,
                "relations": relations.get(adult.pk, []),
            }
            for adult in group["adults"]
        ]
    return {"strong": strong, "review": review}


@dataclass
class ParentMergePlan:
    keep: object
    source: object
    refusals: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    keep_relations: list = field(default_factory=list)
    source_relations: list = field(default_factory=list)

    @property
    def allowed(self):
        return not self.refusals


def plan_parent_merge(keep, source):
    """Preview merging ``source`` into ``keep``; ``source`` is then deleted."""
    plan = ParentMergePlan(keep=keep, source=source)
    if keep.pk == source.pk:
        plan.refusals.append("Choose two different records.")
        return plan
    if keep.organization_id is None or keep.organization_id != source.organization_id:
        plan.refusals.append("Both records must belong to the same organization.")
    if keep.user_id and source.user_id:
        plan.refusals.append(
            "Both records have login accounts, so they may be two people. Merge "
            "or retire one account first."
        )
    relations = _load_relationships([keep, source])
    plan.keep_relations = relations.get(keep.pk, [])
    plan.source_relations = relations.get(source.pk, [])
    if _name_key(keep) != _name_key(source):
        plan.warnings.append("The names differ; confirm this is the same person.")
    if source.is_mentor or keep.is_mentor:
        plan.warnings.append(
            "A record is a mentor; mentor agreements, clearances, and signups "
            "move to the kept record."
        )
    return plan


def apply_parent_merge(
    keep_id, source_id, *, keep_revision, source_revision, reason, actor
):
    """Merge one duplicate parent into another after rechecking the preview."""
    from programs.utils.merges import perform_parent_merge

    reason = _clean_reason(reason)
    with transaction.atomic():
        adults = {
            adult.pk: adult
            for adult in Adult._base_manager.select_for_update().filter(
                pk__in=[keep_id, source_id]
            )
        }
        keep, source = adults.get(keep_id), adults.get(source_id)
        if keep is None or source is None:
            raise RepairRefused("One of the records no longer exists.")
        if (keep.profile_revision, source.profile_revision) != (
            keep_revision,
            source_revision,
        ):
            raise RepairRefused(STALE_PREVIEW)
        plan = plan_parent_merge(keep, source)
        if plan.refusals:
            raise RepairRefused(" ".join(plan.refusals))
        try:
            meta = perform_parent_merge(keep, source)
        except ValidationError as exc:
            raise RepairRefused(
                "These records have inconsistent organization data and cannot be "
                "merged."
            ) from exc
        keep = Adult._base_manager.select_related("organization").get(pk=keep_id)
        _require_audit(
            log_event(
                event=AuditEvent.RECORDS_MERGED,
                resource=keep,
                actor=actor,
                organization=keep.organization,
                notes=(
                    f'Parent "{meta["source_name"]}" (pk={meta["source_pk"]}) '
                    f'merged into "{meta["keep_name"]}" (pk={meta["keep_pk"]}) by '
                    "platform repair. Student relationships were transferred. "
                    f"Reason: {reason}"
                ),
            ),
            "merge",
        )
    return meta


# ----------------------------------------------------- disassociated parents
def disassociated_parent_report():
    """Converted applications whose expected parents are not linked correctly."""
    report = []
    for application in converted_applications():
        rows = analyze_application(application)
        if any(row[1] in _ISSUE_STATUSES for row in rows):
            report.append(
                {
                    "application": application,
                    "rows": [
                        {
                            "slot": slot,
                            "status": status,
                            "adult": adult,
                            "desc": desc,
                            "detail": detail,
                            "relinkable": status == DISASSOCIATED and adult is not None,
                        }
                        for slot, status, adult, desc, _step, detail in rows
                    ],
                }
            )
    return report


@dataclass
class ParentRelinkPlan:
    application: object
    slot: str
    adult: object
    row: dict | None = None
    refusals: list = field(default_factory=list)

    @property
    def allowed(self):
        return not self.refusals


def plan_parent_relink(application, slot, adult):
    plan = ParentRelinkPlan(application=application, slot=slot, adult=adult)
    for row_slot, status, match, desc, step, detail in analyze_application(application):
        if row_slot == slot:
            plan.row = {
                "status": status,
                "desc": desc,
                "detail": detail,
                "relationship": (step or {}).get("relationship_to_student") or "parent",
                "specific": (step or {}).get("specific_relationship") or "",
            }
            if status != DISASSOCIATED or match is None or match.pk != adult.pk:
                plan.refusals.append(
                    "This parent is no longer an unlinked match for this "
                    "application; only unlinked matches can be re-linked here."
                )
            break
    else:
        plan.refusals.append("The application has no such parent slot.")
    return plan


def apply_parent_relink(application_id, slot, adult_id, *, reason, actor):
    """Link one disassociated parent; the command's locked recheck decides."""
    reason = _clean_reason(reason)
    with transaction.atomic():
        result = link_disassociated_parent(application_id, slot, adult_id)
        if result is None:
            raise RepairRefused(
                "The application, student, or parent changed or is inconsistent; "
                "nothing was linked."
            )
        application, student, adult, _relationship, relationship_label = result
        _require_audit(
            log_event(
                event=AuditEvent.GUARDIAN_ADDED,
                resource=student,
                actor=actor,
                organization=application.organization,
                after={"guardian": str(adult), "relationship": relationship_label},
                notes=(
                    "Parent re-linked to student by platform repair from "
                    f"application {application.application_id} "
                    f"(Adult pk={adult.pk}). Reason: {reason}"
                ),
            ),
            "link",
        )
    return result


# ------------------------------------------------------- membership backfill
def _membership_specs(profile_type, profile):
    """``(role, should_be_active, create_if_missing)`` from the profile sync."""
    from programs.signals import profile_membership_targets

    return profile_membership_targets(profile)


@dataclass
class MembershipGap:
    profile_type: str
    profile: object
    changes: list
    # Not part of the fingerprint: shown to the operator only.
    ends_lead_mentor_fallback: bool = False

    @property
    def key(self):
        return f"{self.profile_type}-{self.profile.pk}"

    @property
    def state(self):
        return [self.key, self.profile.user_id, self.profile.organization_id] + [
            list(change) for change in self.changes
        ]

    @property
    def fingerprint(self):
        return _fingerprint([self.state])


def membership_gaps(profile_filter=None):
    """Profiles whose memberships do not match their role flags.

    Changes are ``create`` (missing), ``deactivate`` (the profile no longer
    grants the role), or ``activate`` (the profile grants the role but the
    membership is inactive; never offered for an inactive account).
    """
    profiles = []
    for profile_type, model in (("adult", Adult), ("student", Student)):
        queryset = model.objects.filter(user__isnull=False).select_related(
            "organization", "user"
        )
        if profile_filter and profile_filter[0] == profile_type:
            queryset = queryset.filter(pk=profile_filter[1])
        elif profile_filter:
            continue
        profiles.extend((profile_type, profile) for profile in queryset.order_by("pk"))
    existing = {
        (user_id, organization_id, role): is_active
        for user_id, organization_id, role, is_active in (
            UserOrganizationMembership.objects.filter(
                user_id__in={profile.user_id for _, profile in profiles}
            ).values_list("user_id", "organization_id", "role", "is_active")
        )
    }
    user_ids = {profile.user_id for _, profile in profiles}
    lead_fallback = set(
        get_user_model()
        .objects.filter(pk__in=user_ids, groups__name="LeadMentor")
        .exclude(pk__in={user_id for user_id, *_ in existing})
        .values_list("pk", flat=True)
    )
    gaps = []
    for profile_type, profile in profiles:
        changes = []
        for role, is_active, create in _membership_specs(profile_type, profile):
            current = existing.get((profile.user_id, profile.organization_id, role))
            if current is None:
                if create:
                    changes.append(("create", role, is_active))
            elif current and not is_active:
                changes.append(("deactivate", role, False))
            elif is_active and not current and profile.user.is_active:
                changes.append(("activate", role, True))
        if changes:
            gaps.append(
                MembershipGap(
                    profile_type,
                    profile,
                    changes,
                    ends_lead_mentor_fallback=profile.user_id in lead_fallback,
                )
            )
    return gaps


def membership_gaps_fingerprint(gaps):
    return _fingerprint([gap.state for gap in gaps])


def _membership_snapshot(user_id, organization_id):
    return sorted(
        [role, is_active]
        for role, is_active in UserOrganizationMembership.objects.filter(
            user_id=user_id, organization_id=organization_id
        ).values_list("role", "is_active")
    )


def apply_membership_backfill(*, expected_fingerprint, reason, actor, profile=None):
    """Apply the previewed membership changes (all, or one ``(type, pk)``)."""
    from programs.signals import sync_adult_memberships, sync_student_memberships

    reason = _clean_reason(reason)
    with transaction.atomic():
        preview = membership_gaps(profile)
        for profile_type, model in (("adult", Adult), ("student", Student)):
            list(
                model._base_manager.select_for_update().filter(
                    pk__in=[
                        g.profile.pk for g in preview if g.profile_type == profile_type
                    ]
                )
            )
        list(
            UserOrganizationMembership.objects.select_for_update().filter(
                user_id__in={g.profile.user_id for g in preview}
            )
        )
        gaps = membership_gaps(profile)
        if not gaps or membership_gaps_fingerprint(gaps) != expected_fingerprint:
            raise RepairRefused(STALE_PREVIEW)
        for gap in gaps:
            target = gap.profile
            before = _membership_snapshot(target.user_id, target.organization_id)
            granted = {role for action, role, _ in gap.changes if action == "activate"}
            revoked = {
                role for action, role, _ in gap.changes if action == "deactivate"
            }
            if gap.profile_type == "adult":
                sync_adult_memberships(
                    target, granted_roles=granted, revoked_roles=revoked, audit=False
                )
            else:
                sync_student_memberships(
                    target, granted_roles=granted, revoked_roles=revoked, audit=False
                )
            _require_audit(
                log_event(
                    event=AuditEvent.ROLE_CHANGED,
                    resource=target.user,
                    actor=actor,
                    organization=target.organization,
                    before={"memberships": before},
                    after={
                        "memberships": _membership_snapshot(
                            target.user_id, target.organization_id
                        )
                    },
                    notes=(
                        "Organization memberships synced from "
                        f"{gap.profile_type.title()} #{target.pk} by platform "
                        f"repair. Reason: {reason}"
                    ),
                ),
                "membership sync",
            )
    return gaps


# ------------------------------------------------------ unbacked memberships
# Roles that profile flags imply. LeadMentor and Staff memberships are granted
# directly and are not expected to have a backing profile.
PROFILE_ROLES = ("Student", "Mentor", "Parent", "Alumni")


def _backing_profiles(user_ids):
    """``(user id, organization id, role)`` triples explained by a profile.

    Incomplete application profiles count, so a pending applicant is never
    reported.
    """
    backed = set()
    for user_id, organization_id in Student._base_manager.filter(
        user_id__in=user_ids
    ).values_list("user_id", "organization_id"):
        backed.add((user_id, organization_id, "Student"))
    for user_id, organization_id, mentor, parent, alumni in Adult._base_manager.filter(
        user_id__in=user_ids
    ).values_list("user_id", "organization_id", "is_mentor", "is_parent", "is_alumni"):
        for role, flag in (("Mentor", mentor), ("Parent", parent), ("Alumni", alumni)):
            if flag:
                backed.add((user_id, organization_id, role))
    return backed


def _user_profiles(user_ids):
    profiles = {}
    for profile_type, model in (("adult", Adult), ("student", Student)):
        for user_id, pk, organization in model._base_manager.filter(
            user_id__in=user_ids
        ).values_list("user_id", "pk", "organization__name"):
            profiles.setdefault(user_id, []).append((profile_type, pk, organization))
    return profiles


def unbacked_memberships():
    """Active profile-role memberships with no matching profile behind them."""
    memberships = list(
        UserOrganizationMembership.objects.filter(
            is_active=True, role__in=PROFILE_ROLES
        )
        .select_related("user", "organization")
        .order_by("organization__name", "user_id", "role")
    )
    user_ids = {membership.user_id for membership in memberships}
    backed = _backing_profiles(user_ids)
    unbacked = [
        membership
        for membership in memberships
        if (membership.user_id, membership.organization_id, membership.role)
        not in backed
    ]
    profiles = _user_profiles({membership.user_id for membership in unbacked})
    return [
        {"membership": membership, "profiles": profiles.get(membership.user_id, [])}
        for membership in unbacked
    ]


@dataclass
class MembershipDeactivationPlan:
    membership: object
    profiles: list = field(default_factory=list)
    refusals: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def allowed(self):
        return not self.refusals


def plan_membership_deactivation(membership):
    user_id, organization_id = membership.user_id, membership.organization_id
    plan = MembershipDeactivationPlan(
        membership=membership, profiles=_user_profiles({user_id}).get(user_id, [])
    )
    if membership.role not in PROFILE_ROLES:
        plan.refusals.append(
            "Only Student, Mentor, Parent, and Alumni memberships can be "
            "deactivated here; manage other roles on the organization page."
        )
    if not membership.is_active:
        plan.refusals.append("The membership is already inactive.")
    if (user_id, organization_id, membership.role) in _backing_profiles({user_id}):
        plan.refusals.append(
            "A profile in this organization now explains this membership."
        )
    others = (
        UserOrganizationMembership.objects.filter(
            user_id=user_id, organization_id=organization_id, is_active=True
        )
        .exclude(pk=membership.pk)
        .exists()
    )
    if not others:
        plan.warnings.append(
            "This is the account's only active membership in the organization; "
            "it will no longer be able to use that organization."
        )
    if AccountOwnership.objects.filter(
        user_id=user_id, organization_id=organization_id
    ).exists():
        plan.warnings.append("The account is owned by this organization.")
    return plan


def apply_membership_deactivation(membership_id, *, reason, actor):
    """Deactivate one unbacked membership; the locked recheck decides."""
    reason = _clean_reason(reason)
    with transaction.atomic():
        membership = (
            UserOrganizationMembership.objects.select_for_update()
            .select_related("user", "organization")
            .filter(pk=membership_id)
            .first()
        )
        if membership is None:
            raise RepairRefused("The membership no longer exists.")
        list(Adult._base_manager.select_for_update().filter(user_id=membership.user_id))
        list(
            Student._base_manager.select_for_update().filter(user_id=membership.user_id)
        )
        plan = plan_membership_deactivation(membership)
        if plan.refusals:
            raise RepairRefused(" ".join(plan.refusals))
        membership.is_active = False
        membership.save(update_fields=["is_active", "updated_at"])
        _require_audit(
            log_event(
                event=AuditEvent.ROLE_CHANGED,
                resource=membership.user,
                actor=actor,
                organization=membership.organization,
                before={"membership": [membership.pk, membership.role, True]},
                after={"membership": [membership.pk, membership.role, False]},
                notes=(
                    f"{membership.role} membership deactivated by platform repair "
                    f"because no profile in the organization explains it. "
                    f"Reason: {reason}"
                ),
            ),
            "membership deactivation",
        )
    return plan
