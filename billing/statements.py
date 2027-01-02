"""Build and release monthly statements."""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from organizations.models import Organization
from organizations.utils import get_organization_timezone

from .models import (
    BillingStatement,
    OrganizationPlanAssignment,
    StudentMonthCount,
)
from .pricing import (
    assignment_in,
    assignments_for,
    billable_count,
    discount_for,
    estimate,
)
from .services import current_month


@transaction.atomic
def close_month(month):
    """Create or recalculate draft statements for a completed month.

    Released statements are left alone, as are teams where the month is still
    running or that had no plan. Returns the drafts written.
    """
    ids = OrganizationPlanAssignment.objects.filter(start_month__lte=month).values(
        "organization_id"
    )
    drafts = []
    for organization in Organization.objects.filter(pk__in=ids).order_by("name"):
        if month >= current_month(organization):
            continue
        statement = (
            BillingStatement.objects.for_organization(organization)
            .filter(month=month)
            .first()
        )
        if statement and statement.is_released:
            continue
        assignment = assignment_in(assignments_for(organization), month)
        if assignment is None:
            continue
        version = assignment.version
        rows = StudentMonthCount.objects.for_organization(organization).filter(
            month=month
        )
        count = billable_count(
            {
                "total": rows.count(),
                "running": rows.filter(in_running_program=True).count(),
            },
            version,
        )
        result = estimate(version, count)
        statement = statement or BillingStatement(
            organization=organization, month=month
        )
        statement.plan_version = version
        statement.organization_name = organization.name
        statement.plan_name = version.name
        statement.tier_name = result["tier"].name if result["tier"] else ""
        statement.student_count = count
        statement.time_zone = str(get_organization_timezone(organization))
        _set_amounts(statement, result["amount"])
        statement.save()
        drafts.append(statement)
    return drafts


def _set_amounts(statement, base):
    discount = discount_for(statement.organization, statement.month)
    off = discount.amount_off(base) if discount and base is not None else Decimal("0")
    statement.base_amount = base
    statement.discount_label = discount.label if discount and off else ""
    statement.discount_amount = off
    statement.total_amount = None if base is None else base - off


@transaction.atomic
def release(statement, custom_amount=None):
    """Freeze a draft. Counts above the largest tier need ``custom_amount``."""
    statement = BillingStatement.objects.select_for_update().get(pk=statement.pk)
    if statement.is_released:
        raise ValidationError("That statement is already released.")
    if statement.base_amount is None:
        if custom_amount is None:
            raise ValidationError("Enter the agreed custom price to release this.")
        _set_amounts(statement, custom_amount)
    statement.status = BillingStatement.Status.RELEASED
    statement.released_at = timezone.now()
    statement.save()
    return statement
