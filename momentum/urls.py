"""
URL configuration for Momentum project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.urls import include, path, re_path
from django.views.generic import TemplateView

from momentum import views as portal_views
from momentum.media import serve_public_media
from organizations.login_email_recovery_views import TenantLoginEmailRecoveryView
from organizations.tenant_auth_views import TenantLoginView, TenantLogoutView
from programs.views.email_issues import tosend_webhook_view
from programs.views.mentor_agreement import (
    MentorAgreementSubmissionDownloadView,
    mentor_agreement_view,
    mentor_data_access_policy_view,
)

handler404 = "momentum.views.handler404"
handler403 = "momentum.views.handler403"
handler400 = "momentum.views.handler400"
handler500 = "momentum.views.handler500"

legacy_account_urls = path("accounts/", include("allauth.urls"))

urlpatterns = [
    # Health endpoint is public; also serve it without a trailing slash since
    # infrastructure probes (e.g. Render) may not follow redirects.
    path("health", portal_views.health, name="health"),
    path("health/", portal_views.health, name="health"),
    path("admin/", admin.site.urls),
    path("audit/", include("audit.urls")),
    path("platform-admin/", include("organizations.platform_urls")),
    legacy_account_urls,
    path("login/", TenantLoginView.as_view(), name="tenant_login"),
    path(
        "tenant-login/",
        TenantLoginView.as_view(),
        name="tenant_login_legacy",
    ),
    path("tenant-logout/", TenantLogoutView.as_view(), name="tenant_logout"),
    path(
        "login-email-recovery/",
        TenantLoginEmailRecoveryView.as_view(),
        name="tenant_login_email_recovery",
    ),
    path("organizations/", include("organizations.urls")),
    path("programs/", include("programs.urls")),
    path("api/v1/", include("api.urls")),
    path("api/webhooks/tosend/", tosend_webhook_view, name="api_tosend_webhook"),
    path("profile/", include("portal.urls")),
    path("mentor-agreement/", mentor_agreement_view, name="mentor_agreement"),
    path(
        "mentor-agreement/data-access-policy/",
        mentor_data_access_policy_view,
        name="mentor_data_access_policy",
    ),
    path(
        "mentor-agreement/submissions/<int:pk>/",
        MentorAgreementSubmissionDownloadView.as_view(),
        name="mentor_agreement_submission_download",
    ),
    # Public application flow (new wizard lives in the `applications` app)
    path("apply/", include("applications.urls")),
    # Public kiosk attendance sign-in pages (no login required)
    path("kiosk/", include("attendance.kiosk_urls")),
    # Public digital sign-out pages (no login required)
    path("signout/", include("attendance.signout_urls")),
    path("attendance/", include("attendance.urls")),
    path("badges/", include("badges.urls")),
    path("programs/<int:program_id>/outreach/", include("outreach.urls")),
    path("programs/<int:program_id>/orders/", include("orders.urls")),
    path("programs/<int:program_id>/travel/", include("travel.urls")),
    path("calendar/", include("calendar_feeds.urls")),
    path("billing/", include("billing.urls")),
    # Public guest permission forms (no login required)
    path("guest/", include("guest_forms.urls")),
    path(
        "privacy/",
        TemplateView.as_view(template_name="privacy.html"),
        name="privacy_policy",
    ),
    path(
        "terms/",
        TemplateView.as_view(template_name="terms.html"),
        name="terms_of_service",
    ),
    path(
        "non-discrimination/",
        TemplateView.as_view(template_name="non_discrimination.html"),
        name="non_discrimination_policy",
    ),
    path(
        "features/",
        TemplateView.as_view(template_name="marketing/features.html"),
        name="marketing_features",
    ),
    path(
        "pricing/",
        TemplateView.as_view(template_name="marketing/pricing.html"),
        name="marketing_pricing",
    ),
    path(
        "getting-started/",
        TemplateView.as_view(template_name="marketing/onboarding.html"),
        name="marketing_onboarding",
    ),
    path("landing/", portal_views.landing, name="landing"),
    path(
        "about/",
        TemplateView.as_view(template_name="marketing/about.html"),
        name="about",
    ),
    # Root URL (Marketing landing page for root platform; redirect to dashboard/login for tenant sites)
    path(
        "",
        portal_views.home,
        name="home",
    ),
]

urlpatterns += [re_path(r"^media/(?P<path>.*)$", serve_public_media)]
