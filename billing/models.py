import hashlib
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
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


class BillingAgreement(models.Model):
    """Terms a team accepts. The wording of a published version never changes."""

    title = models.CharField(max_length=150)
    body = models.TextField()
    status = models.CharField(
        max_length=10,
        choices=BillingPlanVersion.Status.choices,
        default=BillingPlanVersion.Status.DRAFT,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.title

    @property
    def is_draft(self):
        return self.status == BillingPlanVersion.Status.DRAFT

    @property
    def digest(self):
        return hashlib.sha256(f"{self.title}\n{self.body}".encode()).hexdigest()

    def _stored(self):
        return BillingAgreement.objects.filter(pk=self.pk).first()

    def save(self, *args, **kwargs):
        stored = self._stored() if self.pk else None
        if stored and not stored.is_draft and stored.digest != self.digest:
            raise ValidationError("Published agreements cannot be reworded.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        stored = self._stored()
        if stored and not stored.is_draft:
            raise ValidationError("Published agreements cannot be deleted.")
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
    agreement = models.ForeignKey(
        BillingAgreement,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="assignments",
    )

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


class AgreementAcceptance(models.Model):
    """Evidence that a Lead Mentor accepted a plan and agreement. Never edited."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="billing_acceptances",
    )
    plan_version = models.ForeignKey(
        BillingPlanVersion, on_delete=models.PROTECT, related_name="acceptances"
    )
    agreement = models.ForeignKey(
        BillingAgreement, on_delete=models.PROTECT, related_name="acceptances"
    )
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="billing_acceptances",
    )
    accepted_by_name = models.CharField(max_length=200)
    accepted_at = models.DateTimeField(default=timezone.now)
    service_start = models.DateField()
    agreement_digest = models.CharField(max_length=64)
    terms = models.JSONField(help_text="The prices and discount shown when accepted.")

    objects = OrganizationManager()

    class Meta:
        ordering = ["-accepted_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "plan_version", "agreement"],
                name="billing_unique_acceptance",
            )
        ]

    def __str__(self):
        return f"{self.plan_version} accepted {self.accepted_at:%Y-%m-%d}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValidationError("Acceptances cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Acceptances cannot be deleted.")


class OrganizationDiscount(models.Model):
    """Money off an organization's monthly charge for a run of months."""

    class Kind(models.TextChoices):
        PERCENT = "percent", "Percent off"
        FIXED = "fixed", "Dollars off"

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="billing_discounts",
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    value = models.DecimalField(
        max_digits=8, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    start_month = models.DateField()
    months = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    created_at = models.DateTimeField(auto_now_add=True)

    objects = OrganizationManager()

    class Meta:
        ordering = ["start_month"]

    def __str__(self):
        return f"{self.label} from {self.start_month:%Y-%m} for {self.months} month(s)"

    @property
    def label(self):
        if self.kind == self.Kind.PERCENT:
            return f"{self.value.normalize():f}% off"
        return f"${self.value} off"

    @property
    def end_month(self):
        """The last month the discount applies to."""
        index = self.start_month.month - 1 + self.months - 1
        return date(self.start_month.year + index // 12, index % 12 + 1, 1)

    def applies_to(self, month):
        return self.start_month <= month <= self.end_month

    def amount_off(self, base):
        if self.kind == self.Kind.PERCENT:
            off = (base * self.value / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
        else:
            off = self.value
        return min(off, base)


class BillingStatement(models.Model):
    """A team's frozen monthly summary. Nothing is payable yet.

    Drafts can be recalculated; released statements never change.
    """

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        RELEASED = "released", "Released"

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="billing_statements",
    )
    month = models.DateField()
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.DRAFT
    )
    plan_version = models.ForeignKey(
        BillingPlanVersion, on_delete=models.PROTECT, related_name="statements"
    )
    organization_name = models.CharField(max_length=200)
    plan_name = models.CharField(max_length=100)
    tier_name = models.CharField(max_length=50, blank=True)
    student_count = models.PositiveIntegerField()
    base_amount = models.DecimalField(max_digits=8, decimal_places=2, null=True)
    discount_label = models.CharField(max_length=50, blank=True)
    discount_amount = models.DecimalField(
        max_digits=8, decimal_places=2, default=Decimal("0")
    )
    total_amount = models.DecimalField(max_digits=8, decimal_places=2, null=True)
    time_zone = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    released_at = models.DateTimeField(null=True, blank=True)

    objects = OrganizationManager()

    class Meta:
        ordering = ["-month", "organization_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "month"],
                name="billing_unique_statement_month",
            )
        ]

    def __str__(self):
        return f"{self.organization_name} {self.month:%Y-%m}"

    @property
    def is_released(self):
        return self.status == self.Status.RELEASED

    def _require_unreleased(self):
        if BillingStatement.objects.filter(
            pk=self.pk, status=self.Status.RELEASED
        ).exists():
            raise ValidationError("Released statements cannot be changed.")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            self._require_unreleased()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        self._require_unreleased()
        return super().delete(*args, **kwargs)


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
