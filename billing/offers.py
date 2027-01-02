"""Which plan and agreement a team still has to accept, and accepting it."""

import hashlib
import json
from datetime import timedelta

from django.db import transaction

from organizations.models import Organization
from organizations.utils import get_organization_localdate

from .models import AgreementAcceptance, OrganizationDiscount
from .pricing import assignment_in, assignments_for, tier_ranges


def pending_assignment(organization, assignments=None):
    """The current or upcoming assignment whose agreement is not yet accepted."""
    if assignments is None:
        assignments = assignments_for(organization)
    month = get_organization_localdate(organization).replace(day=1)
    current = assignment_in(assignments, month)
    candidates = [current] if current else []
    candidates += [a for a in assignments if a.start_month > month]
    accepted = set(
        AgreementAcceptance.objects.for_organization(organization).values_list(
            "plan_version_id", "agreement_id"
        )
    )
    return next(
        (
            a
            for a in candidates
            if a.agreement_id and (a.version_id, a.agreement_id) not in accepted
        ),
        None,
    )


def refresh_pending_flag(organization_id):
    organization = Organization.objects.get(pk=organization_id)
    pending = pending_assignment(organization) is not None
    if pending != organization.billing_acceptance_pending:
        Organization.objects.filter(pk=organization_id).update(
            billing_acceptance_pending=pending
        )


def service_start(assignment, today):
    """The first 1st of a month on or after ``today``, no earlier than the plan."""
    first = today.replace(day=1)
    if today != first:
        first = (first + timedelta(days=32)).replace(day=1)
    return max(assignment.start_month, first)


def offered_discount(organization, start):
    """The discount running at, or next after, the start of service."""
    discounts = OrganizationDiscount.objects.for_organization(organization)
    return next((d for d in discounts if d.end_month >= start), None)


def offer_terms(assignment, discount):
    version = assignment.version
    return {
        "plan": version.name,
        "counting_rule": version.get_counting_rule_display(),
        "grace_percent": version.grace_percent,
        "tiers": [
            {
                "name": band["tier"].name,
                "minimum": band["minimum"],
                "maximum": band["maximum"],
                "monthly_price": str(band["tier"].monthly_price),
            }
            for band in tier_ranges(version)
        ],
        "discount": str(discount) if discount else "",
    }


def fingerprint(assignment):
    """Identifies the prices, discount and start date shown on the accept page."""
    organization = assignment.organization
    start = service_start(assignment, get_organization_localdate(organization))
    offer = [
        str(start),
        offer_terms(assignment, offered_discount(organization, start)),
    ]
    return hashlib.sha256(json.dumps(offer, sort_keys=True).encode()).hexdigest()


@transaction.atomic
def accept(assignment, user):
    """Record acceptance once; a repeat returns the original record."""
    organization = assignment.organization
    # Serializes concurrent submissions from two Lead Mentors.
    Organization.objects.select_for_update().get(pk=organization.pk)
    existing = (
        AgreementAcceptance.objects.for_organization(organization)
        .filter(plan_version=assignment.version, agreement=assignment.agreement)
        .first()
    )
    if existing:
        return existing, False
    start = service_start(assignment, get_organization_localdate(organization))
    acceptance = AgreementAcceptance.objects.create(
        organization=organization,
        plan_version=assignment.version,
        agreement=assignment.agreement,
        accepted_by=user,
        accepted_by_name=(user.get_full_name() or user.get_username())[:200],
        service_start=start,
        agreement_digest=assignment.agreement.digest,
        terms=offer_terms(assignment, offered_discount(organization, start)),
    )
    return acceptance, True
