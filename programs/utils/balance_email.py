"""Branding and sender defaults for tenant-safe balance statements."""

from django.conf import settings
from django.urls import reverse

from organizations.models import OrganizationSettings
from organizations.utils import get_organization_email_settings


def get_balance_email_settings(organization):
    if organization is None:
        raise ValueError("An organization is required for balance emails.")

    config = get_organization_email_settings(
        organization, raise_database_errors=True
    ).copy()
    settings_data = (
        OrganizationSettings.objects.filter(organization=organization)
        .values_list("data", flat=True)
        .first()
        or {}
    )
    email_settings = (
        settings_data.get("email_settings", {})
        if isinstance(settings_data, dict)
        else {}
    )
    if not isinstance(email_settings, dict):
        email_settings = {}

    config["organization_name"] = email_settings.get("organization_name") or "Momentum"
    config["sender_display_name"] = (
        email_settings.get("sender_display_name")
        or email_settings.get("organization_name")
        or "Momentum"
    )
    config["primary_color"] = email_settings.get("primary_color") or "#1e293b"
    config["secondary_color"] = email_settings.get("secondary_color") or "#f8f9fa"
    config["header_text_color"] = email_settings.get("header_text_color") or "#ffffff"
    for field in ("address_line1", "address_line2", "contact_name", "footer_text"):
        config[field] = email_settings.get(field) or ""
    config["contact_email"] = (
        email_settings.get("contact_email")
        or email_settings.get("reply_to_email")
        or ""
    )
    config["portal_url"] = str(config.get("portal_url") or "")
    config["parent_payments_url"] = (
        f"{config['portal_url'].rstrip('/')}{reverse('parent_payments')}"
        if config["portal_url"]
        else ""
    )
    return config


def get_balance_email_from_address(config):
    address = config.get("notification_from_email") or settings.DEFAULT_FROM_EMAIL
    name = config.get("sender_display_name")
    if name and "<" not in address:
        return f'"{name}" <{address}>'
    return address
