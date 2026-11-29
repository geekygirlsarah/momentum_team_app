from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from organizations.models import OrganizationManager, OrganizationQuerySet


class ActionItem(models.Model):
    """An organization-scoped to-do item targeted at a role, optionally
    scoped to a single Team or Group, with per-recipient completion tracking.
    """

    ROLE_CHOICES = [
        ("student", "Students"),
        ("parent", "Parents"),
        ("mentor", "Mentors"),
        ("lead_mentor", "Lead mentors"),
        ("alumni", "Alumni"),
    ]

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="action_items",
        help_text="Organization that owns this action item (multi-tenant).",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_action_items",
    )
    title = models.CharField(max_length=255)
    description = models.TextField()
    description_is_html = models.BooleanField(default=True)
    target_role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    target_team = models.ForeignKey(
        "Team",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="action_items",
    )
    target_group = models.ForeignKey(
        "Group",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="action_items",
    )
    due_date = models.DateField(null=True, blank=True)
    email_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~(
                    models.Q(target_team__isnull=False)
                    & models.Q(target_group__isnull=False)
                ),
                name="action_item_team_or_group_not_both",
            ),
            models.CheckConstraint(
                condition=models.Q(target_team__isnull=True)
                | models.Q(target_role__in=["student", "parent"]),
                name="action_item_team_requires_student_or_parent_role",
            ),
            models.CheckConstraint(
                condition=models.Q(target_group__isnull=True)
                | models.Q(target_role__in=["student", "parent"]),
                name="action_item_group_requires_student_or_parent_role",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "target_role"],
                name="prog_action_item_org_role_idx",
            )
        ]

    def clean(self):
        super().clean()
        if (
            self.target_team_id is not None
            and self.organization_id is not None
            and self.target_team.organization_id != self.organization_id
        ):
            raise ValidationError(
                "The target team must belong to the same organization."
            )
        if (
            self.target_group_id is not None
            and self.organization_id is not None
            and self.target_group.organization_id != self.organization_id
        ):
            raise ValidationError(
                "The target group must belong to the same organization."
            )

    def __str__(self):
        return self.title


class ActionItemCompletion(models.Model):
    """A per-recipient completion record for an ActionItem.

    Exactly one of ``student`` (for student/parent-targeted items) or
    ``user`` (for mentor/lead_mentor/alumni-targeted items) is set.
    """

    action_item = models.ForeignKey(
        ActionItem,
        on_delete=models.CASCADE,
        related_name="completions",
    )
    student = models.ForeignKey(
        "Student",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="action_item_completions",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="action_item_completions",
    )
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    completed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-completed_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(student__isnull=False, user__isnull=True)
                    | models.Q(student__isnull=True, user__isnull=False)
                ),
                name="action_item_completion_exactly_one_recipient",
            ),
            models.UniqueConstraint(
                fields=["action_item", "student"],
                condition=models.Q(student__isnull=False),
                name="unique_action_item_student_completion",
            ),
            models.UniqueConstraint(
                fields=["action_item", "user"],
                condition=models.Q(user__isnull=False),
                name="unique_action_item_user_completion",
            ),
        ]
        indexes = [models.Index(fields=["action_item", "student"])]

    def clean(self):
        super().clean()
        if (
            self.student_id is not None
            and self.action_item_id is not None
            and self.student.organization_id != self.action_item.organization_id
        ):
            raise ValidationError(
                "The completing student must belong to the same organization as the action item."
            )

    def __str__(self):
        recipient = self.student or self.user
        return f"{recipient} - {self.action_item.title}"
