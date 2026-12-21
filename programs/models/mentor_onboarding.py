from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from organizations.models import OrganizationManager, OrganizationQuerySet


class MentorOnboardingStep(models.Model):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="mentor_onboarding_steps",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    is_required = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=0)
    mentor_can_complete = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["display_order", "title", "pk"]

    def clean(self):
        super().clean()
        if not self.title.strip():
            raise ValidationError({"title": "A step title is required."})

    def __str__(self):
        return self.title


class MentorOnboardingStepCompletion(models.Model):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="mentor_onboarding_step_completions",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    adult = models.ForeignKey(
        "programs.Adult",
        on_delete=models.CASCADE,
        related_name="onboarding_step_completions",
    )
    step = models.ForeignKey(
        MentorOnboardingStep,
        on_delete=models.PROTECT,
        related_name="completions",
    )
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mentor_onboarding_completions",
    )
    completed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["completed_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["adult", "step"], name="mentor_onboarding_adult_step_uniq"
            )
        ]

    def clean(self):
        super().clean()
        if self.organization_id is None:
            return
        if self.adult_id and self.adult.organization_id != self.organization_id:
            raise ValidationError("The mentor must belong to this organization.")
        if self.step_id and self.step.organization_id != self.organization_id:
            raise ValidationError(
                "The onboarding step must belong to this organization."
            )

    def __str__(self):
        return f"{self.adult}: {self.step}"


class MentorOnboardingApprovalConfirmation(models.Model):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="mentor_onboarding_approval_confirmations",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    adult = models.OneToOneField(
        "programs.Adult",
        on_delete=models.CASCADE,
        related_name="onboarding_approval_confirmation",
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mentor_onboarding_approval_confirmations",
    )
    confirmed_at = models.DateTimeField(default=timezone.now)

    def clean(self):
        super().clean()
        if (
            self.organization_id is not None
            and self.adult_id
            and self.adult.organization_id != self.organization_id
        ):
            raise ValidationError("The mentor must belong to this organization.")

    def __str__(self):
        return f"Application approval confirmed for {self.adult}"
