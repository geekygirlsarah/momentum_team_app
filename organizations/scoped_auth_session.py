"""Host and account binding for scoped sessions, gated by the cutover flag."""

import json
import logging
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.core.exceptions import PermissionDenied
from django.db.models import Exists, OuterRef
from django.http import HttpResponseForbidden
from django.urls import Resolver404, resolve, reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.html import format_html

from organizations.account_lookup import _eligible_login_accounts
from organizations.login_email_policy import organization_login_email_allowed
from organizations.login_identity import reserved_identity_collisions

logger = logging.getLogger(__name__)
SESSION_BINDING_KEY = "scoped_account_binding"
SAFE_UNBOUND_URL_NAMES = {
    "tenant_login",
    "tenant_login_legacy",
    "tenant_logout",
    "platform_admin:login",
    "platform_admin:logout",
    "organizations:support_impersonation_handoff",
    "organizations:support_impersonation_redeem",
    "organizations:support_impersonation_resume",
    "organizations:support_impersonation_confirm",
    "platform_admin:impersonate_stop",
}


def _scope(request):
    organization = getattr(request, "organization", None)
    if organization is not None and organization.pk is not None:
        return request.get_host().lower(), organization.pk, False
    if organization is None and getattr(request, "_is_platform_domain", False):
        return request.get_host().lower(), None, True
    return None


def _session_user_matches(request, *, require_key):
    user = request.user
    return (
        user.is_authenticated
        and user.pk is not None
        and (not require_key or bool(request.session.session_key))
        and request.session.get(SESSION_KEY) == str(user.pk)
    )


def _eligible_ownership(user, organization_id, platform):
    return (
        _eligible_login_accounts(organization_id=organization_id, platform=platform)
        .filter(pk=user.pk)
        .filter(account_ownership__login_email_verified_at__isnull=False)
        .filter(
            ~Exists(
                reserved_identity_collisions(
                    organization_id=organization_id,
                    email_key=OuterRef("account_ownership__login_email_key"),
                )
            )
        )
        .values_list(
            "account_ownership__pk",
            "account_ownership__login_email",
            "account_ownership__login_email_key",
        )
        .first()
    )


def _eligible_tenant_session(user, organization_id):
    from organizations.models import UserOrganizationMembership

    memberships = UserOrganizationMembership.objects.filter(
        user_id=user.pk,
        organization_id=organization_id,
        is_active=True,
        user__is_active=True,
        user__is_superuser=False,
        user__account_ownership__organization_id=organization_id,
        user__account_ownership__organization__is_active=True,
        user__account_ownership__login_email_verified_at__isnull=False,
    ).filter(
        ~Exists(
            reserved_identity_collisions(
                organization_id=organization_id,
                email_key=OuterRef("user__account_ownership__login_email_key"),
            )
        )
    )
    rows = list(
        memberships.values_list(
            "role",
            "user__account_ownership__pk",
            "user__account_ownership__login_email",
            "user__account_ownership__login_email_key",
            "user__adult_profile__pk",
            "user__adult_profile__organization_id",
            "user__adult_profile__is_incomplete_application_profile",
            "user__adult_profile__preferred_first_name",
            "user__adult_profile__legal_first_name",
            "user__adult_profile__photo",
        )
    )
    if not rows:
        return None
    owner = tuple(rows[0][1:4])
    roles = tuple({row[0] for row in rows})
    adult_profile = next(
        (
            {
                "pk": row[4],
                "organization_id": row[5],
                "is_incomplete_application_profile": row[6],
                "preferred_first_name": row[7],
                "legal_first_name": row[8],
                "photo": row[9],
            }
            for row in rows
            if row[4] is not None and row[5] == organization_id and not row[6]
        ),
        None,
    )
    return owner, roles, adult_profile


def _identity_digest(owner):
    identity = json.dumps(owner, ensure_ascii=True, separators=(",", ":"))
    return salted_hmac(
        "organizations.scoped_auth_session.identity", identity, algorithm="sha256"
    ).hexdigest()


def bind_authenticated_session(request, *, expected_identity=None):
    """Bind after a trusted authentication or audited support handoff succeeds."""
    request.session.pop(SESSION_BINDING_KEY, None)
    scope = _scope(request)
    if scope is None or not _session_user_matches(request, require_key=False):
        raise PermissionDenied("Cannot bind this authenticated session.")
    host, organization_id, platform = scope
    owner = _eligible_ownership(request.user, organization_id, platform)
    if owner is None:
        raise PermissionDenied("Account is not eligible for this host.")
    if not platform and not organization_login_email_allowed(
        request.user, request.organization, owner[1]
    ):
        raise PermissionDenied(
            "Account does not comply with the organization login policy."
        )
    if expected_identity is not None and owner != expected_identity:
        raise PermissionDenied("Login identity changed during authentication.")
    request.session[SESSION_BINDING_KEY] = {
        "host": host,
        "organization_id": organization_id,
        "ownership_id": owner[0],
        "identity_digest": _identity_digest(owner),
        "user_id": str(request.user.pk),
    }


class ScopedSessionGuardMiddleware:
    """Reject unbound or no-longer-eligible authenticated sessions when enabled."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        if (
            (settings.STATIC_URL and path.startswith(settings.STATIC_URL))
            or (settings.MEDIA_URL and path.startswith(settings.MEDIA_URL))
            or path in ("/health", "/health/")
        ):
            return self.get_response(request)
        if not getattr(settings, "SCOPED_AUTH_ROUTES_ENABLED", False):
            return self.get_response(request)
        try:
            view_name = resolve(request.path_info).view_name
        except Resolver404:
            view_name = None
        if view_name in SAFE_UNBOUND_URL_NAMES:
            return self.get_response(request)
        if not request.user.is_authenticated:
            return self.get_response(request)
        scope = _scope(request)
        binding = request.session.get(SESSION_BINDING_KEY)
        if (
            scope is not None
            and _session_user_matches(request, require_key=True)
            and isinstance(binding, dict)
        ):
            host, organization_id, platform = scope
            if (
                binding.get("host") == host
                and binding.get("organization_id") == organization_id
                and binding.get("user_id") == str(request.user.pk)
            ):
                if platform:
                    owner = _eligible_ownership(request.user, organization_id, platform)
                    roles = ()
                    adult_profile = None
                else:
                    eligible = _eligible_tenant_session(request.user, organization_id)
                    owner, roles, adult_profile = (
                        eligible if eligible is not None else (None, (), None)
                    )
                digest = binding.get("identity_digest")
                if (
                    owner is not None
                    and binding.get("ownership_id") == owner[0]
                    and isinstance(digest, str)
                    and constant_time_compare(digest, _identity_digest(owner))
                ):
                    if not platform:
                        request.user._request_permission_cache = {
                            "membership_rows": tuple(
                                (organization_id, role, True) for role in roles
                            ),
                            "role_permissions": {},
                            "navbar_adult_profile": adult_profile,
                            "navbar_adult_profile_loaded": True,
                            "navbar_adult_profile_organization_id": organization_id,
                        }
                    return self.get_response(request)
        logger.warning("Denied an unbound or ineligible authenticated session.")
        if scope is not None and request.method in {"GET", "HEAD"}:
            login_name = "platform_admin:login" if scope[2] else "tenant_login"
            target = (
                reverse(login_name) + "?" + urlencode({"next": request.get_full_path()})
            )
            return HttpResponseForbidden(
                format_html('Sign out and <a href="{}">sign in again</a>.', target)
            )
        return HttpResponseForbidden("Forbidden")
