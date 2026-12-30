from django.conf import settings
from django.contrib import messages
from django.core import mail
from django.core.cache import cache
from django.db import connection
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string

EMAIL_HEALTH_CACHE_KEY = "health:email_status"


def health(request):
    """Health check endpoint for Render.

    Verifies the database connection and outgoing email backend are alive:
      - 200 {"status": "ok", "db": "ok", "email": "ok"} when healthy
      - 503 {"status": "unhealthy", ...} with per-component details on failure

    Render probes this endpoint every few seconds, so the SMTP check result is
    cached for HEALTH_SMTP_CHECK_INTERVAL seconds to avoid opening a connection
    to the mail server on every single probe. Failures use a shorter cooldown
    (HEALTH_SMTP_FAILURE_COOLDOWN) so a recovery is detected promptly.
    """
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        return JsonResponse(
            {"status": "unhealthy", "db": "unavailable"},
            status=503,
        )

    email_status = cache.get(EMAIL_HEALTH_CACHE_KEY)
    if email_status is None:
        try:
            conn = mail.mailers.default
            conn.open()
            conn.close()
            email_status = "ok"
            ttl = settings.HEALTH_SMTP_CHECK_INTERVAL
        except Exception:
            email_status = "unavailable"
            ttl = settings.HEALTH_SMTP_FAILURE_COOLDOWN
        cache.set(EMAIL_HEALTH_CACHE_KEY, email_status, ttl)

    if email_status != "ok":
        return JsonResponse(
            {"status": "unhealthy", "db": "ok", "email": "unavailable"},
            status=503,
        )

    return JsonResponse({"status": "ok", "db": "ok", "email": "ok"})


def handler404(request, exception=None):
    """
    Custom 404 handler that redirects to relevant pages with a message.
    """
    if request.path.startswith("/apply/"):
        messages.error(request, "That application doesn't exist or timed out")
        return redirect("apply_start")

    messages.error(request, "That page doesn't exist")
    return redirect("home")


def handler403(request, exception=None):
    """
    Custom 403 handler that shows a friendly error page.
    """
    return render(request, "403.html", status=403)


def handler400(request, exception=None):
    """
    Custom 400 handler that shows a friendly error page.
    """
    return render(request, "400.html", status=400)


def handler500(request):
    """
    Custom 500 handler that shows a friendly error page.

    Rendered WITHOUT the request (no context processors): the 500 case often
    IS a database outage, during which request.user/session cannot be
    resolved. ``templates/500.html`` is therefore standalone and never
    extends ``base.html``.
    """
    return HttpResponse(render_to_string("500.html"), status=500)


def _active_organizations_with_portal_urls():
    from urllib.parse import urlsplit

    from organizations.models import Organization, OrganizationDomain
    from organizations.utils import (
        build_organization_routing_snapshot,
        get_organization_url,
    )

    organizations = list(
        Organization.objects.filter(is_active=True)
        .select_related("organization_settings")
        .order_by("name")
    )
    registered_domains = list(
        OrganizationDomain.objects.select_related(
            "organization__organization_settings"
        ).order_by("created_at", "pk")
    )
    routing_snapshot = build_organization_routing_snapshot(
        organizations, registered_domains
    )
    active_domains_by_organization = {}
    for domain in registered_domains:
        if domain.status == OrganizationDomain.STATUS_ACTIVE:
            active_domains_by_organization.setdefault(
                domain.organization_id, []
            ).append(domain)
    for organization in organizations:
        organization._active_portal_domains = active_domains_by_organization.get(
            organization.pk, []
        )
        organization._routing_snapshot = routing_snapshot
        organization.portal_url = get_organization_url(organization)
        organization.portal_host = urlsplit(organization.portal_url).netloc
    return organizations


def home(request):
    """Root URL view handler.

    If request is scoped to an organization (e.g. gos.momentumteam.app or custom domain),
    redirects authenticated users to their profile dashboard (or anonymous users to login).

    If request is on the root platform (momentumteam.app / www) without an organization
    context, renders the Momentum marketing home page.
    """
    if getattr(request, "organization", None) is not None:
        if request.user.is_authenticated:
            return redirect("profile_dashboard")
        if getattr(settings, "SCOPED_AUTH_ROUTES_ENABLED", False):
            return redirect("tenant_login")
        return redirect(settings.LOGIN_URL + "?next=/profile/")

    active_orgs = _active_organizations_with_portal_urls()
    return render(
        request,
        "marketing/landing.html",
        {
            "is_root_platform": True,
            "active_organizations": active_orgs,
        },
    )


def landing(request):
    """Explicit marketing landing page for Momentum."""
    active_orgs = _active_organizations_with_portal_urls()
    return render(
        request,
        "marketing/landing.html",
        {
            "is_root_platform": True,
            "active_organizations": active_orgs,
        },
    )
