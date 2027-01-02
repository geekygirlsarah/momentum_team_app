from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from organizations.models import OrganizationManager


class BillingPlanVersion(models.Model):
    """One set of prices. Only drafts can be edited; copy one to change prices."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        ARCHIVED = "archived", "Archived"

    class CountingRule(models.TextChoices):
        RUNNING_PROGRAM = (
            "running_program",
            "Students in a running program who have not graduated",
        )
        ANY_ENROLLMENT = "any_enrollment", "Students with any active enrollment"

    name = models.CharField(max_length=100, unique=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.DRAFT
    )
    counting_rule = models.CharField(
        max_length=20,
        choices=CountingRule.choices,
        default=CountingRule.RUNNING_PROGRAM,
    )
    grace_percent = models.PositiveSmallIntegerField(
        default=10,
        help_text="A tier still applies while the count is less than this "
        "percentage over its student limit.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    @property
    def is_draft(self):
        return self.status == self.Status.DRAFT


class BillingTier(models.Model):
    version = models.ForeignKey(
        BillingPlanVersion, on_delete=models.CASCADE, related_name="tiers"
    )
    name = models.CharField(max_length=50)
    student_limit = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    monthly_price = models.DecimalField(
        max_digits=8, decimal_places=2, validators=[MinValueValidator(0)]
    )

    class Meta:
        ordering = ["student_limit"]
        constraints = [
            models.UniqueConstraint(
                fields=["version", "student_limit"], name="billing_unique_tier_limit"
            )
        ]

    def __str__(self):
        return f"{self.name} (up to {self.student_limit})"

    def _require_draft(self):
        if not self.version.is_draft:
            raise ValidationError("Published prices cannot be changed.")

    def save(self, *args, **kwargs):
        self._require_draft()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        self._require_draft()
        return super().delete(*args, **kwargs)


class OrganizationPlanAssignment(models.Model):
    """The prices an organization is on from ``start_month`` until the next one."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="billing_plan_assignments",
    )
    version = models.ForeignKey(
        BillingPlanVersion, on_delete=models.PROTECT, related_name="assignments"
    )
    start_month = models.DateField()

    objects = OrganizationManager()

    class Meta:
        ordering = ["start_month"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "start_month"],
                name="billing_unique_assignment_month",
            )
        ]

    def __str__(self):
        return f"{self.version} from {self.start_month:%Y-%m}"


class StudentMonthCount(models.Model):
    """One student counted for an organization in one calendar month.

    Rows are a historical record: they are not removed when the enrollment or
    student is. ``student_id`` is deliberately not a foreign key, and no names
    or other personal details are stored.
    """

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="student_month_counts",
    )
    month = models.DateField(
        help_text="First day of the month in the organization's time zone."
    )
    student_id = models.PositiveBigIntegerField()
    first_counted_at = models.DateTimeField(default=timezone.now)
    in_running_program = models.BooleanField(
        default=False,
        help_text="The student was also not graduated and in a running program.",
    )

    objects = OrganizationManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "month", "student_id"],
                name="billing_unique_student_month",
            )
        ]

    def __str__(self):
        return f"Student {self.student_id} in {self.month:%Y-%m}"
