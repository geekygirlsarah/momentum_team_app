"""Helpers for creating host-bound authenticated test clients."""

from django.conf import settings
from django.test import RequestFactory
from django.utils import timezone

from GoSAdminPortal.middleware import OrganizationMiddleware
from organizations.login_identity import normalize_login_email
from organizations.models import AccountOwnership, UserOrganizationMembership
from organizations.scoped_auth_session import bind_authenticated_session
from organizations.utils import get_default_organization


def _client_host(*, organization, platform, host):
    if host:
        return host
    root_domain = settings.MOMENTUM_ROOT_DOMAIN
    if platform:
        return root_domain
    if organization is None:
        return "testserver"
    default_organization = get_default_organization()
    if default_organization and organization.pk == default_organization.pk:
        return "testserver"
    if organization.subdomain:
        return f"{organization.subdomain}.{root_domain}"
    raise ValueError("Pass host for organizations without a configured subdomain.")


def scoped_login(
    client,
    user,
    *,
    organization=None,
    platform=False,
    host=None,
    login_email=None,
):
    """Log in and bind a test client using the production scoped-auth rules."""
    if platform and organization is not None:
        raise ValueError("Platform login cannot be scoped to an organization.")

    configured_host = client.defaults.get("HTTP_HOST")
    if (
        not platform
        and host is None
        and configured_host
        and configured_host != "testserver"
    ):
        host = configured_host
    if not platform and organization is None and host is None:
        memberships = list(
            UserOrganizationMembership.objects.filter(user=user, is_active=True)
            .select_related("organization")
            .order_by("pk")[:2]
        )
        if len(memberships) == 1:
            organization = memberships[0].organization

    host = _client_host(organization=organization, platform=platform, host=host)
    client.defaults["HTTP_HOST"] = host
    client.force_login(user)

    request = RequestFactory().get("/", HTTP_HOST=host)
    request.user = user
    request.session = client.session
    OrganizationMiddleware(lambda current_request: None)(request)

    resolved_organization = request.organization
    if platform:
        ownership_organization = None
    else:
        ownership_organization = resolved_organization
        if organization is not None and resolved_organization != organization:
            raise ValueError("The host does not resolve to the requested organization.")

    try:
        ownership = user.account_ownership
    except AccountOwnership.DoesNotExist:
        ownership = None

    if ownership and ownership.organization_id != getattr(
        ownership_organization, "pk", None
    ):
        raise ValueError("Existing account ownership does not match the login scope.")

    if login_email is None and ownership and ownership.login_email:
        login_email = ownership.login_email
    if login_email is None:
        login_email = user.email or f"test-user-{user.pk}@example.test"

    email_key = normalize_login_email(login_email)
    if ownership is None:
        ownership = AccountOwnership.objects.create(
            user=user,
            organization=ownership_organization,
            login_email=login_email,
            login_email_key=email_key,
            login_email_verified_at=timezone.now(),
        )
    else:
        updated_fields = []
        if ownership.login_email != login_email:
            ownership.login_email = login_email
            updated_fields.append("login_email")
        if ownership.login_email_key != email_key:
            ownership.login_email_key = email_key
            updated_fields.append("login_email_key")
        if ownership.login_email_verified_at is None:
            ownership.login_email_verified_at = timezone.now()
            updated_fields.append("login_email_verified_at")
        if updated_fields:
            ownership.save(update_fields=updated_fields)

    bind_authenticated_session(request)
    request.session.save()
    return ownership


class ScopedAuthTestMixin:
    """Give TestCase classes a concise, host-bound login method."""

    def login_as(
        self,
        user,
        *,
        organization=None,
        platform=False,
        host=None,
        login_email=None,
    ):
        if organization is None and not platform:
            organization = getattr(self, "organization", None) or getattr(
                self, "org", None
            )
        return scoped_login(
            self.client,
            user,
            organization=organization,
            platform=platform,
            host=host,
            login_email=login_email,
        )
