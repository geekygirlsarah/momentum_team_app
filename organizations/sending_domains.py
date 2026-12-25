"""Send-time authorization of tenant From addresses."""

from email import policy
from email.parser import Parser

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from organizations.domain_utils import normalize_domain_hostname


class SenderUnavailableError(ValueError):
    """A messaging sender is no longer available."""


class UnapprovedSenderError(SenderUnavailableError):
    """The selected From address is not authorized for this organization."""


def sender_mailbox(value):
    if not isinstance(value, str) or "\n" in value or "\r" in value:
        raise UnapprovedSenderError("Invalid sender address.")
    header = Parser(policy=policy.default).parsestr("From: " + value + "\n\n")["From"]
    if (
        not header
        or header.defects
        or len(header.addresses) != 1
        or any(group.display_name is not None for group in header.groups)
    ):
        raise UnapprovedSenderError("Invalid sender address.")
    address = header.addresses[0].addr_spec
    try:
        validate_email(address)
    except ValidationError as exc:
        raise UnapprovedSenderError("Invalid sender address.") from exc
    local, domain = address.rsplit("@", 1)
    return local, domain.lower()


def is_platform_sender(from_email):
    mailbox = sender_mailbox(from_email)
    for setting_name in ("NOTIFICATION_FROM_EMAIL", "DEFAULT_FROM_EMAIL"):
        configured = getattr(settings, setting_name, None)
        if configured:
            try:
                if mailbox == sender_mailbox(configured):
                    return True
            except UnapprovedSenderError:
                continue
    return False


def require_approved_sender(organization, from_email):
    """Require an approved exact tenant domain, except for platform addresses."""
    if organization is None:
        return from_email
    _, domain = sender_mailbox(from_email)
    if is_platform_sender(from_email):
        return from_email
    try:
        hostname = normalize_domain_hostname(domain)
    except ValidationError as exc:
        raise UnapprovedSenderError("Invalid sender domain.") from exc
    from organizations.models import OrganizationEmailDomain

    organization_id = getattr(organization, "pk", organization)
    if (
        not organization_id
        or not OrganizationEmailDomain.objects.filter(
            organization_id=organization_id, hostname=hostname, status="approved"
        ).exists()
    ):
        raise UnapprovedSenderError(
            "Sender domain is not approved for this organization."
        )
    return from_email


def is_approved_sender(organization, from_email):
    """Return whether the sender is authorized; database errors still propagate."""
    try:
        require_approved_sender(organization, from_email)
    except UnapprovedSenderError:
        return False
    return True


def require_approved_message_sender(message):
    """Recheck messages carrying trusted tenant context immediately before sending."""
    organization_id = getattr(message, "_momentum_organization_id", None)
    if organization_id is not None:
        require_approved_sender(organization_id, message.from_email)
