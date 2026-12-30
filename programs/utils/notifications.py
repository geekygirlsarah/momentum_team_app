"""Notification/email sending utilities."""

from __future__ import annotations

import html
import logging
import re
import secrets
import string

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, mailers

from organizations.sending_domains import (
    SenderUnavailableError,
    require_approved_sender,
)

logger = logging.getLogger(__name__)


def get_local_lead_mentor_notification_emails(organization):
    """Return distinct local profile contacts for active local Lead Mentors."""
    from organizations.models import UserOrganizationMembership

    from . import contact_email

    if organization is None:
        return []
    organization_id = getattr(organization, "pk", organization)
    memberships = (
        UserOrganizationMembership.objects.for_organization(organization_id)
        .filter(
            organization_id=organization_id,
            role="LeadMentor",
            is_active=True,
            user__is_active=True,
        )
        .order_by("user_id")
        .select_related("user__adult_profile")
    )
    addresses = []
    seen = set()
    for membership in memberships:
        address, problem = contact_email.assess_lead_mentor_contact(membership)
        if problem == "NO_LOCAL_PROFILE":
            logger.warning(
                "Lead Mentor notification skipped: user %s in organization %s has no local complete adult profile.",
                membership.user_id,
                organization_id,
            )
            continue
        if problem == "NO_CONTACT":
            logger.warning(
                "Lead Mentor notification skipped: adult profile %s in organization %s has no contact email.",
                membership.user.adult_profile.pk,
                organization_id,
            )
            continue
        if problem == "INVALID_CONTACT":
            logger.warning(
                "Lead Mentor notification skipped: adult profile %s in organization %s has an invalid contact email.",
                membership.user.adult_profile.pk,
                organization_id,
            )
            continue
        normalized = address.casefold()
        if normalized in seen:
            continue
        seen.add(normalized)
        addresses.append(address)
    return addresses


def _mark_delivery_tracking(
    message,
    organization,
    enabled=True,
    *,
    history_category=None,
    history_initiated_by=None,
    retain_history_body=False,
):
    message._momentum_delivery_tracking = bool(enabled and organization is not None)
    if organization is not None:
        message._momentum_organization_id = getattr(organization, "pk", organization)
    if history_category:
        from programs.utils.email_history import mark_email_history

        mark_email_history(
            message,
            organization,
            category=history_category,
            initiated_by=history_initiated_by,
            retain_body=retain_history_body,
            enabled=enabled,
        )


def generate_otp(length=6):
    return "".join(secrets.choice(string.digits) for _ in range(length))


def send_otp_email(email, otp, organization=None, *, expires_in=None):
    from django.template.loader import render_to_string

    from organizations.utils import get_organization_email_settings

    org_cfg = get_organization_email_settings(
        organization, raise_database_errors=organization is not None
    )
    from_email = (
        org_cfg.get("notification_from_email")
        or getattr(settings, "NOTIFICATION_FROM_EMAIL", None)
        or settings.DEFAULT_FROM_EMAIL
    )
    name = org_cfg.get("sender_display_name") or getattr(
        settings, "DEFAULT_FROM_NAME", None
    )
    if name and "<" not in from_email:
        from_email = f'"{name}" <{from_email}>'
    require_approved_sender(organization, from_email)

    reply_to = org_cfg.get("reply_to_email") or getattr(
        settings, "DEFAULT_REPLY_TO_EMAIL", None
    )
    reply_to_list = [reply_to] if reply_to else None

    context = {
        "code": otp,
        "application": None,
        "subject": None,
        "org_email_settings": org_cfg,
        "organization": organization,
        "expires_in": expires_in,
    }
    subject = render_to_string("account/email/login_code_subject.txt", context).strip()
    subject = "".join(subject.splitlines())
    text_message = render_to_string("account/email/login_code_message.txt", context)
    html_message = render_to_string("account/email/login_code_message.html", context)

    msg = EmailMultiAlternatives(
        subject=subject,
        body=text_message,
        from_email=from_email,
        to=[email],
        reply_to=reply_to_list,
    )
    msg.attach_alternative(html_message, "text/html")
    _mark_delivery_tracking(
        msg,
        organization,
        history_category="otp",
        retain_history_body=False,
    )
    from programs.utils.email_history import send_messages_with_history

    return send_messages_with_history([msg])


def get_messaging_sender_choices(org_cfg):
    """Return tenant-owned sender choices and the configured initial choice."""
    accounts = org_cfg.get("sender_accounts") or []
    choices = []
    if accounts:
        choices.append(("", "Select a sender identity"))
        for account in accounts:
            email = account.get("email") or ""
            display = account.get("display_name") or email or "Sender"
            value = account.get("key") or email
            label = f"{display} <{email}>" if email else display
            reply_to = account.get("reply_to") or email
            if reply_to and reply_to != email:
                label += f" (replies to {reply_to})"
            choices.append((value, label))
        if org_cfg.get("allow_momentum_sender"):
            email = getattr(settings, "NOTIFICATION_FROM_EMAIL", None) or getattr(
                settings, "DEFAULT_FROM_EMAIL", ""
            )
            reply_to = org_cfg.get("reply_to_email") or email
            label = f"Momentum sender ({email})"
            if reply_to and reply_to != email:
                label += f" (replies to {reply_to})"
            choices.append(("MOMENTUM", label))
        initial = org_cfg.get("default_sender_account") or ""
        if initial not in dict(choices):
            initial = ""
    else:
        email = (
            org_cfg.get("notification_from_email")
            or getattr(settings, "NOTIFICATION_FROM_EMAIL", None)
            or getattr(settings, "DEFAULT_FROM_EMAIL", "")
        )
        name = org_cfg.get("sender_display_name") or getattr(
            settings, "DEFAULT_FROM_NAME", None
        )
        sender = (
            f"{name} <{email}>" if name and email else email or name or "unavailable"
        )
        label = f"Default sender ({sender})"
        reply_to = org_cfg.get("reply_to_email")
        if reply_to and reply_to != email:
            label += f" (replies to {reply_to})"
        choices = [("DEFAULT", label)]
        initial = "DEFAULT"
    return choices, initial


def get_sender_connection(from_account, organization=None, *, for_messaging=False):
    """Return an ``(email_backend, from_email, reply_to)`` tuple for the messaging UI.

    ``DEFAULT`` selects the organization fallback. ``MOMENTUM`` selects the
    deployment sender when the organization enables it. Other values match a
    configured sender account by key or email. Messaging selections are
    checked against current organization settings and never fall back.
    """
    from organizations.utils import get_organization_email_settings

    if for_messaging and organization is None:
        raise SenderUnavailableError("An organization is required for messaging.")
    org_cfg = get_organization_email_settings(
        organization,
        raise_database_errors=organization is not None,
    )
    if for_messaging:
        accounts = org_cfg.get("sender_accounts")
        if accounts is None:
            accounts = []
        if not isinstance(accounts, list) or not all(
            isinstance(account, dict) for account in accounts
        ):
            raise SenderUnavailableError("Sender identities are invalid.")
        if from_account in (None, "", "DEFAULT") and accounts:
            raise SenderUnavailableError("The default sender is no longer available.")
    else:
        accounts = org_cfg.get("sender_accounts") or (
            getattr(settings, "EMAIL_SENDER_ACCOUNTS", []) or []
        )

    acc = None
    if accounts and from_account and from_account not in ("DEFAULT", "MOMENTUM"):
        for a in accounts:
            if (a.get("key") or a.get("email")) == from_account:
                acc = a
                break

    if (
        for_messaging
        and from_account not in (None, "", "DEFAULT", "MOMENTUM")
        and acc is None
    ):
        raise SenderUnavailableError("The selected sender is no longer available.")

    if from_account == "MOMENTUM":
        if not org_cfg.get("sender_accounts") or not org_cfg.get(
            "allow_momentum_sender"
        ):
            raise SenderUnavailableError(
                "Momentum sender is not enabled for this organization."
            )
        alias = "default"
        raw_email = (
            getattr(settings, "NOTIFICATION_FROM_EMAIL", None)
            or settings.DEFAULT_FROM_EMAIL
        )
        name = org_cfg.get("sender_display_name") or getattr(
            settings, "DEFAULT_FROM_NAME", None
        )
        from_email = (
            f'"{name}" <{raw_email}>' if name and "<" not in raw_email else raw_email
        )
        reply_to = org_cfg.get("reply_to_email") or raw_email
    elif acc:
        alias = f"sender_{acc.get('key') or acc.get('email')}"
        raw_email = (
            acc.get("email")
            or org_cfg.get("notification_from_email")
            or settings.DEFAULT_FROM_EMAIL
        )
        display_name = acc.get("display_name")
        from_email = f'"{display_name}" <{raw_email}>' if display_name else raw_email
        reply_to = (
            acc.get("reply_to")
            or raw_email
            or org_cfg.get("reply_to_email")
            or getattr(settings, "DEFAULT_REPLY_TO_EMAIL", None)
        )
    else:
        alias = "default"
        raw_email = (
            org_cfg.get("notification_from_email")
            or getattr(settings, "NOTIFICATION_FROM_EMAIL", None)
            or settings.DEFAULT_FROM_EMAIL
            or "no-reply@example.com"
        )
        name = org_cfg.get("sender_display_name") or getattr(
            settings, "DEFAULT_FROM_NAME", None
        )
        from_email = (
            f'"{name}" <{raw_email}>' if (name and "<" not in raw_email) else raw_email
        )
        reply_to = (
            org_cfg.get("reply_to_email")
            or getattr(settings, "DEFAULT_REPLY_TO_EMAIL", None)
            or raw_email
        )
    require_approved_sender(organization, from_email)
    try:
        backend_conn = mailers[alias]
    except Exception:
        backend_conn = mailers["default"]
    return backend_conn, from_email, reply_to


def send_templated_notification(
    subject,
    template_name,
    context,
    recipient_list,
    from_email=None,
    reply_to=None,
    organization=None,
    attachments=None,
    track_delivery=True,
    history_category="notification",
    initiated_by=None,
    retain_history_body=False,
    return_delivery_count=False,
):
    """
    Renders an HTML template and sends it as an email with a plain-text fallback
    generated from the HTML content and proper Reply-To headers.
    """
    from django.template.loader import render_to_string
    from django.utils.html import strip_tags

    from organizations.utils import get_organization_email_settings

    org_cfg = get_organization_email_settings(
        organization, raise_database_errors=organization is not None
    )

    if from_email is None:
        from_email = (
            org_cfg.get("notification_from_email")
            or getattr(settings, "NOTIFICATION_FROM_EMAIL", None)
            or settings.DEFAULT_FROM_EMAIL
        )
        name = org_cfg.get("sender_display_name") or getattr(
            settings, "DEFAULT_FROM_NAME", None
        )
        if name and "<" not in from_email:
            from_email = f'"{name}" <{from_email}>'

    require_approved_sender(organization, from_email)

    if reply_to is None:
        default_reply_to = org_cfg.get("reply_to_email") or getattr(
            settings, "DEFAULT_REPLY_TO_EMAIL", None
        )
        reply_to_list = [default_reply_to] if default_reply_to else None
    elif isinstance(reply_to, str):
        reply_to_list = [reply_to]
    else:
        reply_to_list = list(reply_to)

    ctx = dict(context) if context else {}
    if "org_email_settings" not in ctx:
        ctx["org_email_settings"] = org_cfg
    if "organization" not in ctx:
        ctx["organization"] = organization

    html_message = render_to_string(template_name, ctx)
    try:
        from premailer import transform

        html_message = transform(html_message)
    except Exception as exc:
        logger.debug("Premailer inlining skipped (%s).", type(exc).__name__)

    # Generate a reasonable plain text version from the HTML by stripping tags and unescaping
    plain_message = html.unescape(strip_tags(html_message)).strip()
    # Normalize excessive whitespace/newlines
    plain_message = re.sub(r"\n\s*\n", "\n\n", plain_message)

    messages = []
    for recipient in recipient_list:
        msg = EmailMultiAlternatives(
            subject=subject,
            body=plain_message,
            from_email=from_email,
            to=[recipient],
            reply_to=reply_to_list,
        )
        msg.attach_alternative(html_message, "text/html")
        _mark_delivery_tracking(
            msg,
            organization,
            enabled=track_delivery,
            history_category=history_category,
            history_initiated_by=initiated_by,
            retain_history_body=retain_history_body,
        )
        if attachments:
            for attachment in attachments:
                if isinstance(attachment, tuple):
                    msg.attach(*attachment)
                else:
                    msg.attach(attachment)
        messages.append(msg)

    from programs.utils.email_history import send_messages_with_history

    sent_count = send_messages_with_history(messages)
    if return_delivery_count:
        return sent_count
