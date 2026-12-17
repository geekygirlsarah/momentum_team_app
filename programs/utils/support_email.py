"""Email notices for private support conversations."""

import logging

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.urls import reverse

from organizations.models import UserOrganizationMembership
from organizations.utils import get_organization_url
from programs.models import SupportTicket
from programs.utils.contact_email import (
    profile_contact_email,
    unambiguous_local_profile,
)
from programs.utils.notice_email import send_notice_email

logger = logging.getLogger(__name__)


def _log_skipped(ticket_id, organization_id, reason):
    logger.warning(
        "Support reply email skipped | ticket_id=%s organization_id=%s reason=%s",
        ticket_id,
        organization_id,
        reason,
    )


def send_support_reply_notice(ticket_id, organization_id):
    """Send a generic reply notice to the requester's local profile contact."""
    try:
        ticket = (
            SupportTicket.objects.for_organization(organization_id)
            .filter(pk=ticket_id, created_by__isnull=False)
            .select_related("created_by", "organization")
            .first()
        )
        if ticket is None:
            _log_skipped(ticket_id, organization_id, "TICKET_NOT_FOUND")
            return

        requester = ticket.created_by
        if not requester.is_active:
            _log_skipped(ticket_id, organization_id, "INACTIVE_REQUESTER")
            return
        if (
            not UserOrganizationMembership.objects.for_organization(ticket.organization)
            .filter(
                user_id=requester.pk,
                organization_id=ticket.organization_id,
                is_active=True,
            )
            .exists()
        ):
            _log_skipped(ticket_id, organization_id, "NO_ACTIVE_LOCAL_MEMBERSHIP")
            return

        profile = unambiguous_local_profile(requester, ticket.organization)
        if profile is None:
            _log_skipped(ticket_id, organization_id, "NO_UNAMBIGUOUS_LOCAL_PROFILE")
            return
        address = profile_contact_email(profile)
        if not address:
            _log_skipped(ticket_id, organization_id, "NO_PROFILE_CONTACT")
            return
        try:
            validate_email(address)
        except ValidationError:
            _log_skipped(ticket_id, organization_id, "INVALID_PROFILE_CONTACT")
            return

        portal_url = get_organization_url(ticket.organization)
        cta_url = (
            f"{portal_url.rstrip('/')}{reverse('support_ticket_detail', args=[ticket.pk])}"
            if portal_url
            else ""
        )
        send_notice_email(
            organization=ticket.organization,
            subject="A reply to your support request",
            template_name="programs/emails/support_reply_notice.html",
            context={"cta_url": cta_url, "cta_label": "View help request"},
            recipients=[address],
            history_category="support_reply",
        )
    except Exception as exc:
        logger.error(
            "Support reply email failed | ticket_id=%s organization_id=%s error=%s",
            ticket_id,
            organization_id,
            type(exc).__name__,
        )
