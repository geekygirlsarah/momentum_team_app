"""Shared "send a notice email" helper for Announcements and Action Items."""

from __future__ import annotations

import logging
from typing import Any, Iterable

from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.html import strip_tags

from programs.utils.email_async import send_messages_in_background
from programs.utils.notifications import _mark_delivery_tracking, get_sender_connection

logger = logging.getLogger(__name__)


def send_notice_email(
    *,
    organization,
    subject: str,
    template_name: str,
    context: dict[str, Any],
    recipients: Iterable[str],
    record=None,
    initiated_by=None,
    history_category: str = "notice",
) -> int:
    """Render ``template_name`` and dispatch one message per recipient.

    Builds individual (non-BCC) messages using the organization's sender
    branding and dispatches them through the shared background email
    pipeline. When ``record`` is given and at least one address is notified,
    stamps ``record.email_sent_at`` so later actions (e.g. a withdrawal
    notice) know a notice was actually sent for it.

    Returns the number of recipient addresses the notice was sent to.
    """
    addresses = sorted({addr.strip() for addr in recipients if addr and addr.strip()})
    if not addresses:
        return 0

    from organizations.utils import (
        get_momentum_root_url,
        get_organization_email_settings,
    )

    org_cfg = get_organization_email_settings(organization)
    connection, from_email, reply_to = get_sender_connection(
        "DEFAULT", organization=organization
    )

    ctx = dict(context)
    ctx.setdefault("organization", organization)
    ctx.setdefault("org_email_settings", org_cfg)
    ctx.setdefault("subject", subject)
    momentum_root_url = get_momentum_root_url()
    ctx["momentum_about_url"] = (
        f"{momentum_root_url}/about/" if momentum_root_url else ""
    )

    html_message = render_to_string(template_name, ctx)
    try:
        from premailer import transform

        html_message = transform(html_message)
    except Exception as exc:
        logger.debug("Premailer inlining skipped (%s).", type(exc).__name__)
    plain_message = strip_tags(html_message).strip()

    messages = []
    for address in addresses:
        message = EmailMultiAlternatives(
            subject=subject,
            body=plain_message,
            from_email=from_email,
            to=[address],
            reply_to=[reply_to] if reply_to else None,
            connection=connection,
        )
        message.attach_alternative(html_message, "text/html")
        _mark_delivery_tracking(
            message,
            organization,
            history_category=history_category,
            history_initiated_by=initiated_by,
            retain_history_body=True,
        )
        messages.append(message)

    send_messages_in_background(messages, connection=connection)

    if record is not None:
        record.email_sent_at = timezone.now()
        record.save(update_fields=["email_sent_at"])

    return len(addresses)
