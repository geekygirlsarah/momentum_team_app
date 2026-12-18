from django.conf import settings
from django.db import models

from organizations.models import OrganizationManager


class SupportTicket(models.Model):
    TEAM = "team"
    PORTAL = "portal"
    TYPE_CHOICES = [
        (TEAM, "Team support"),
        (PORTAL, "Portal issue or suggestion"),
    ]

    OPEN = "open"
    CLOSED = "closed"
    STATUS_CHOICES = [
        (OPEN, "Open"),
        (CLOSED, "Closed"),
    ]

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="support_tickets",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="support_tickets",
    )
    ticket_type = models.CharField(max_length=10, choices=TYPE_CHOICES)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=OPEN)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    objects = OrganizationManager()

    class Meta:
        ordering = ["-updated_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(status="open", closed_at__isnull=True)
                    | models.Q(status="closed", closed_at__isnull=False)
                ),
                name="support_ticket_status_closed_at",
            )
        ]
        indexes = [
            models.Index(
                fields=["organization", "ticket_type", "status", "updated_at"],
                name="support_tkt_org_type_status",
            ),
            models.Index(
                fields=["created_by", "organization", "created_at"],
                name="support_tkt_requester_org",
            ),
        ]


class SupportMessage(models.Model):
    REQUESTER = "requester"
    SUPPORT = "support"
    SENDER_CHOICES = [
        (REQUESTER, "Requester"),
        (SUPPORT, "Support team"),
    ]

    ticket = models.ForeignKey(
        SupportTicket,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="support_messages",
    )
    sender_type = models.CharField(max_length=10, choices=SENDER_CHOICES)
    body = models.TextField(max_length=5000)
    created_at = models.DateTimeField(auto_now_add=True)
    requester_read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
