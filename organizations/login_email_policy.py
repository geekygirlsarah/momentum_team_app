"""Tenant login-address policy enforced when assigning or changing login emails."""

import logging

from organizations.account_lookup import _eligible_login_accounts
from organizations.login_identity import normalize_login_email
from organizations.models import UserOrganizationMembership

logger = logging.getLogger(__name__)

ROLE_SETTINGS = {
    "LeadMentor": "force_mentor_org_email",
    "Mentor": "force_mentor_org_email",
    "Parent": "force_parent_org_email",
    "Student": "force_student_org_email",
    "Alumni": "force_alumni_org_email",
    "Staff": None,
}


def organization_login_email_allowed_for_roles(organization, roles, email):
    """Evaluate the tenant's login-address policy for an explicit local role set."""
    if organization is None or organization.pk is None:
        raise ValueError("A saved organization is required.")
    normalized = normalize_login_email(email)
    roles = set(roles)
    if not roles:
        return False
    if roles.difference(ROLE_SETTINGS):
        logger.warning("Unknown local membership role; login policy denied.")
        return False
    role_requires_org_email = any(
        key and organization.get_setting(key, False)
        for key in (ROLE_SETTINGS[role] for role in roles)
    )
    return not role_requires_org_email or organization.is_org_email(normalized)


ROLE_LABELS = {
    "LeadMentor": "Lead Mentors",
    "Mentor": "Mentors",
    "Parent": "Parents",
    "Student": "Students",
    "Alumni": "Alumni",
    "Staff": "Staff",
}


def roles_requiring_org_email(organization, roles):
    """Return the given roles whose organization setting requires an org email."""
    return sorted(
        role
        for role in set(roles)
        if ROLE_SETTINGS.get(role) and organization.get_setting(ROLE_SETTINGS[role])
    )


def organization_email_domains(organization):
    """Return the configured org email domains, or [] if org accounts are off."""
    if not organization.get_setting("org_account_enabled", False):
        return []
    domain_setting = organization.get_setting("org_email_domain", "") or ""
    return [
        domain.strip().lower().lstrip("@")
        for domain in domain_setting.replace(";", ",").split(",")
        if domain.strip()
    ]


def login_email_policy_error_message(organization, roles, email):
    """Explain why ``email`` fails the role policy, or return None if allowed.

    The decision always comes from ``organization_login_email_allowed_for_roles``;
    this only describes it. The address itself is never included.
    """
    if organization_login_email_allowed_for_roles(organization, roles, email):
        return None
    roles = set(roles)
    if not roles:
        return (
            f"This account has no role in {organization.name}, so no login "
            "address can be accepted. Add the person's membership first."
        )
    unknown = sorted(roles.difference(ROLE_SETTINGS))
    if unknown:
        return (
            f"This account has an unrecognized role in {organization.name} "
            f"({', '.join(unknown)}), so no login address is accepted. Correct "
            "the role on its membership."
        )
    strict = roles_requiring_org_email(organization, roles)
    who = " and ".join(ROLE_LABELS.get(role, role) for role in strict)
    domains = organization_email_domains(organization)
    if not domains:
        return (
            f"{organization.name} requires {who} to sign in with an organization "
            "email, but organization email accounts are not set up (they are "
            "turned off or have no email domain), so no address is accepted. "
            "Set up organization email accounts, or turn off the requirement."
        )
    allowed = " or ".join(f"@{domain}" for domain in domains)
    return (
        f"{organization.name} requires {who} to sign in with an organization "
        f"email ({allowed}), and this address is not one. Use the person's "
        f"{allowed} address. If they do not have one, remove that role from "
        "their membership or turn off the requirement in the organization's "
        "settings."
    )


def user_roles_allow_login_email(user, organization, email):
    """Evaluate local role policy, not address ownership or verification.

    The caller must separately select and verify a scoped login identity, and
    recheck this policy at challenge consumption and session establishment.
    """
    if organization is None or organization.pk is None:
        raise ValueError("A saved organization is required.")
    normalized = normalize_login_email(email)
    if user is None or user.pk is None:
        return False
    account = (
        _eligible_login_accounts(organization_id=organization.pk, platform=False)
        .select_related("account_ownership__organization")
        .filter(pk=user.pk)
        .first()
    )
    if account is None:
        return False
    organization = account.account_ownership.organization
    roles = UserOrganizationMembership.objects.filter(
        user_id=account.pk, organization_id=organization.pk, is_active=True
    ).values_list("role", flat=True)
    return organization_login_email_allowed_for_roles(organization, roles, normalized)
