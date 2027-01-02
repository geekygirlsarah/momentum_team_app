from django.db import models
from django.utils import timezone

from organizations.models import OrganizationManager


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
