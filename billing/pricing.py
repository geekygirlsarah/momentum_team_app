"""Turn a student count into a tier and an estimated monthly charge."""

from .models import BillingPlanVersion, OrganizationPlanAssignment


def tier_maximum(limit, grace_percent):
    """Highest count a tier covers: strictly less than the grace over its limit."""
    return max(limit, (limit * (100 + grace_percent) - 1) // 100)


def tier_ranges(version):
    """Each tier of a plan with the lowest and highest count it covers."""
    ranges, minimum = [], 0
    for tier in version.tiers.all():
        maximum = tier_maximum(tier.student_limit, version.grace_percent)
        ranges.append({"tier": tier, "minimum": minimum, "maximum": maximum})
        minimum = maximum + 1
    return ranges


def estimate(version, count):
    """``tier`` is None above the largest tier, which needs a custom price."""
    ranges = tier_ranges(version)
    for index, band in enumerate(ranges):
        if count <= band["maximum"]:
            following = ranges[index + 1 :]
            return {
                "count": count,
                "tier": band["tier"],
                "amount": band["tier"].monthly_price,
                "maximum": band["maximum"],
                "next_tier": following[0]["tier"] if following else None,
                "students_until_next": band["maximum"] + 1 - count,
            }
    return {"count": count, "tier": None, "amount": None}


def billable_count(row, version):
    """Pick the count a plan bills on from a ``monthly_count_summary`` row."""
    if version.counting_rule == BillingPlanVersion.CountingRule.ANY_ENROLLMENT:
        return row["total"]
    return row["running"]


def assignments_for(organization):
    return list(
        OrganizationPlanAssignment.objects.for_organization(organization)
        .select_related("version")
        .prefetch_related("version__tiers")
        .order_by("start_month")
    )


def assignment_in(assignments, month):
    """The assignment in effect for ``month``, or None."""
    current = None
    for assignment in assignments:
        if assignment.start_month <= month:
            current = assignment
    return current
