"""Tests for the Momentum root marketing home page and tenant routing."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from momentum.tests.scoped_auth import scoped_login
from organizations.models import (
    Organization,
    OrganizationDomain,
    OrganizationSettings,
    UserOrganizationMembership,
)
from organizations.utils import get_organization_url, update_organization_settings


@override_settings(
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    ALLOWED_HOSTS=[
        "localhost",
        ".localhost",
        "127.0.0.1",
        "testserver",
        "momentumteam.app",
        ".momentumteam.app",
        "portal.girlsofsteelrobotics.org",
        "gos.example.org",
        "robotigers.example.org",
        "unknown.example.org",
        "robotigers.attacker.example",
    ],
)
class MarketingHomePageTests(TestCase):
    def setUp(self):
        self.gos = Organization.objects.get(subdomain="gos")
        self.other_org = Organization.objects.create(
            name="RoboTigers",
            subdomain="robotigers",
            is_active=True,
        )
        User = get_user_model()
        self.user = User.objects.create_user(
            username="student_user",
            email="student@example.com",
            password="password123",  # nosec B106
        )
        self.platform_admin = User.objects.create_superuser(
            username="marketing-platform-admin", email="platform-admin@example.test"
        )
        UserOrganizationMembership.objects.create(
            user=self.user, organization=self.gos, role="Student", is_active=True
        )

    def login_on_host(self, host, organization):
        if organization is None:
            return scoped_login(
                self.client, self.platform_admin, platform=True, host=host
            )
        update_organization_settings(
            organization, dict(org_account_enabled=True, org_email_domain="example.com")
        )
        return scoped_login(
            self.client,
            self.user,
            organization=organization,
            host=host,
            login_email="student@example.com",
        )

    @override_settings(MOMENTUM_ROOT_DOMAIN="momentumteam.app")
    def test_get_organization_url_uses_only_active_registry_domains(self):
        update_organization_settings(
            self.other_org,
            {
                "custom_domain": {
                    "enabled": True,
                    "domain": "robotigers.example.org",
                }
            },
        )
        self.assertEqual(
            get_organization_url(self.other_org), "https://robotigers.momentumteam.app"
        )

        now = timezone.now()
        OrganizationDomain.objects.create(
            organization=self.other_org,
            hostname="team.example.org",
            status=OrganizationDomain.STATUS_ACTIVE,
            dns_verified_at=now,
            activated_at=now,
            activated_by=self.user,
        )
        self.assertEqual(
            get_organization_url(self.other_org), "https://team.example.org"
        )

        update_organization_settings(self.other_org, {})
        self.other_org.subdomain = "robotigers-team"
        self.other_org.save(update_fields=["subdomain"])
        OrganizationDomain.objects.filter(organization=self.other_org).update(
            status=OrganizationDomain.STATUS_DISABLED
        )
        self.assertEqual(
            get_organization_url(self.other_org),
            "https://robotigers-team.momentumteam.app",
        )

        self.other_org.subdomain = ""
        self.other_org.save(update_fields=["subdomain"])
        self.assertEqual(get_organization_url(self.other_org), "")

    def test_marketing_team_links_use_active_organization_urls(self):
        update_organization_settings(self.gos, {"custom_domain": "gos.example.org"})
        self.other_org.subdomain = "robotigers-team"
        update_organization_settings(
            self.other_org,
            {
                "custom_domain": {
                    "enabled": True,
                    "domain": "robotigers.example.org",
                }
            },
        )
        self.other_org.save(update_fields=["subdomain", "updated_at"])
        now = timezone.now()
        for org, hostname in (
            (self.gos, "gos.example.org"),
            (self.other_org, "robotigers.example.org"),
        ):
            OrganizationDomain.objects.create(
                organization=org,
                hostname=hostname,
                status=OrganizationDomain.STATUS_ACTIVE,
                dns_verified_at=now,
                activated_at=now,
                activated_by=self.user,
            )
        Organization.objects.create(
            name="Inactive Team",
            subdomain="inactive-team",
            is_active=False,
        )

        for path in ("/", reverse("landing")):
            with self.subTest(path=path):
                response = self.client.get(path, HTTP_HOST="momentumteam.app")
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'href="https://gos.example.org"')
                self.assertContains(response, 'href="https://robotigers.example.org"')
                self.assertContains(response, "gos.example.org")
                self.assertContains(response, "robotigers.example.org")
                self.assertContains(
                    response, 'data-team-domain="robotigers.example.org"'
                )
                self.assertNotContains(response, "Inactive Team")

    def test_custom_domain_host_resolves_to_its_organization(self):
        update_organization_settings(
            self.other_org,
            {
                "custom_domain": {
                    "enabled": True,
                    "domain": "robotigers.example.org",
                }
            },
        )

        response = self.client.get("/", HTTP_HOST="robotigers.example.org")

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("tenant_login")))
        self.assertEqual(response.wsgi_request.organization, self.other_org)

    def test_organization_header_cannot_override_the_request_host(self):
        response = self.client.get(
            reverse("tenant_login"),
            HTTP_HOST="gos.momentumteam.app",
            HTTP_X_ORG_SLUG="robotigers",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.organization, self.gos)

    def test_unrelated_host_cannot_resolve_by_its_first_label(self):
        response = self.client.get(
            reverse("tenant_login"), HTTP_HOST="robotigers.attacker.example"
        )

        self.assertEqual(response.status_code, 404)
        self.assertIsNone(response.wsgi_request.organization)

    def test_reserved_subdomain_label_cannot_resolve_to_an_organization(self):
        Organization.objects.create(name="Admin Team", subdomain="admin")

        response = self.client.get(
            reverse("tenant_login"), HTTP_HOST="admin.momentumteam.app"
        )

        self.assertEqual(response.status_code, 404)
        self.assertIsNone(response.wsgi_request.organization)

    def test_unknown_and_inactive_tenant_hosts_do_not_use_session_or_default_org(self):
        session = self.client.session
        session["active_organization_id"] = self.other_org.pk
        session.save()
        Organization.objects.create(
            name="Inactive Team",
            subdomain="inactive-team",
            is_active=False,
        )

        for host in (
            "unknown.momentumteam.app",
            "unknown.example.org",
            "inactive-team.momentumteam.app",
        ):
            with self.subTest(host=host):
                cache.delete(f"org_resolve:host:{host}")
                response = self.client.get(reverse("tenant_login"), HTTP_HOST=host)
                self.assertEqual(response.status_code, 404)
                self.assertIsNone(response.wsgi_request.organization)

    def test_cached_unknown_host_does_not_use_session_or_default_org(self):
        session = self.client.session
        session["active_organization_id"] = self.other_org.pk
        session.save()
        cache.set("org_resolve:host:unknown.example.org", False, timeout=300)

        response = self.client.get(
            reverse("tenant_login"), HTTP_HOST="unknown.example.org"
        )

        self.assertEqual(response.status_code, 404)
        self.assertIsNone(response.wsgi_request.organization)

    def test_cached_host_mapping_is_revalidated_against_organization_settings(self):
        update_organization_settings(
            self.other_org,
            {
                "custom_domain": {
                    "enabled": True,
                    "domain": "robotigers.example.org",
                }
            },
        )
        cache.set(
            "org_resolve:host:robotigers.example.org", self.other_org.pk, timeout=300
        )
        OrganizationSettings.objects.filter(organization=self.other_org).update(data={})

        response = self.client.get(
            reverse("tenant_login"), HTTP_HOST="robotigers.example.org"
        )

        self.assertEqual(response.status_code, 404)
        self.assertIsNone(response.wsgi_request.organization)

    @override_settings(ALLOWED_HOSTS=["momentumteam.app"])
    def test_django_rejects_host_outside_allowed_hosts(self):
        response = self.client.get("/", HTTP_HOST="untrusted.example.net")

        self.assertEqual(response.status_code, 400)

    def test_root_domain_anonymous_gets_marketing_page(self):
        """Anonymous request to root domain momentumteam.app renders marketing landing page."""
        response = self.client.get("/", HTTP_HOST="momentumteam.app")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "marketing/landing.html")
        self.assertContains(response, "Empower Your Robotics Team with")
        self.assertContains(response, "Momentum")
        self.assertContains(response, "Girls of Steel")
        self.assertContains(response, "RoboTigers")
        self.assertContains(response, "robotigers.momentumteam.app")
        # Coming soon and pilot preview messaging
        self.assertContains(response, "Coming Soon")
        self.assertContains(response, "Pilot Preview")
        self.assertContains(response, "Momentum is Currently in Pilot Access")
        # High contrast Explore Features button
        self.assertContains(response, "btn btn-light btn-lg px-4 fw-bold text-dark")
        # Scalable team search input and scrollable container
        self.assertContains(response, 'id="teamSearchInput"')
        self.assertContains(response, 'id="teamListContainer"')
        self.assertContains(response, "team-list-scroll")
        # Taglines and marketing copy from marketing.md
        self.assertContains(response, "From first application to final robot run")
        self.assertContains(
            response, "From Spreadsheets to a Real Team Operating System"
        )
        self.assertContains(response, "Build Season is Chaotic Enough")
        self.assertContains(response, "Attendance Hours are Real Data, Not Vibes")
        self.assertContains(response, "Orders & Procurement Deserve a System")
        self.assertContains(response, "Public Application Wizard")
        self.assertContains(response, "Kiosk Attendance & Hours Dashboard")
        self.assertContains(response, "Frequently Asked Questions")
        # Ensure pricing and tiers are not included
        self.assertNotContains(response, "$25")
        self.assertNotContains(response, "$45")
        self.assertNotContains(response, "Founding Tier")
        self.assertNotContains(response, "/month")

    def test_www_root_domain_gets_marketing_page(self):
        """Request to www.momentumteam.app renders marketing landing page."""
        response = self.client.get("/", HTTP_HOST="www.momentumteam.app")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "marketing/landing.html")

    def test_localhost_root_domain_gets_marketing_page(self):
        """Request to root dev host localhost:8000 renders marketing landing page."""
        response = self.client.get("/", HTTP_HOST="localhost:8000")
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "marketing/landing.html")

    def test_localhost_subdomain_anonymous_redirects_to_login(self):
        """Anonymous request to gos.localhost:8000 redirects to login."""
        response = self.client.get("/", HTTP_HOST="gos.localhost:8000")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("tenant_login")))

    def test_explicit_landing_url_renders_marketing_landing_page(self):
        response = self.client.get(reverse("landing"), HTTP_HOST="momentumteam.app")

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "marketing/landing.html")

    def test_about_page_describes_momentum_and_its_creator(self):
        response = self.client.get(reverse("about"), HTTP_HOST="momentumteam.app")

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "marketing/about.html")
        self.assertContains(response, "A side project for robotics teams")
        self.assertContains(response, "administrative burden")
        self.assertContains(response, "students and parents")
        self.assertContains(response, "Sarah Withee")
        self.assertContains(response, "software engineer")
        self.assertContains(response, "lead mentor for Girls of Steel Robotics")
        self.assertContains(
            response, "not affiliated with, sponsored by, or endorsed by FIRST"
        )
        self.assertContains(response, 'href="/about/" aria-current="page">About</a>')

    def test_onboarding_page_shares_a_practical_preparation_checklist(self):
        response = self.client.get(
            reverse("marketing_onboarding"), HTTP_HOST="momentumteam.app"
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "marketing/onboarding.html")
        for checklist_section in (
            "Get your team ready for Momentum",
            "Organization details",
            "Programs and season",
            "People and roles",
            "Existing records",
            "Workflows and policies",
            "Do not email student, family, health, financial, or identity information",
        ):
            self.assertContains(response, checklist_section)
        self.assertContains(response, "mailto:hello@momentumteam.app")
        self.assertContains(response, f'href="{reverse("marketing_onboarding")}"')

    def test_gos_subdomain_anonymous_redirects_to_login(self):
        """Anonymous request to gos.momentumteam.app redirects to login."""
        response = self.client.get("/", HTTP_HOST="gos.momentumteam.app")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("tenant_login")))

    def test_gos_subdomain_authenticated_redirects_to_dashboard(self):
        """Authenticated request to gos.momentumteam.app root redirects to profile dashboard."""
        self.login_on_host("gos.momentumteam.app", self.gos)
        response = self.client.get("/", HTTP_HOST="gos.momentumteam.app")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("profile_dashboard"))

    def test_gos_legacy_cname_redirects_to_login_for_anonymous(self):
        """A registered custom hostname acts as its owner's tenant site."""
        OrganizationDomain.objects.create(
            organization=self.gos,
            hostname="portal.girlsofsteelrobotics.org",
            status=OrganizationDomain.STATUS_ACTIVE,
            dns_verified_at=timezone.now(),
            activated_at=timezone.now(),
            activated_by=self.platform_admin,
        )
        response = self.client.get("/", HTTP_HOST="portal.girlsofsteelrobotics.org")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("tenant_login")))

    def test_navbar_and_footer_branding_on_root_platform(self):
        """On root platform without organization, branding uses Momentum titles."""
        response = self.client.get("/", HTTP_HOST="momentumteam.app")
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Momentum | Operations Platform for FIRST® Robotics Teams"
        )
        self.assertContains(
            response, "The operations platform for FIRST&reg; robotics teams."
        )

    def test_navbar_and_footer_branding_on_tenant_subdomain(self):
        """On tenant subdomain, branding uses organization name."""
        self.login_on_host("gos.momentumteam.app", self.gos)
        response = self.client.get(
            reverse("profile_dashboard"), HTTP_HOST="gos.momentumteam.app"
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"{self.gos.name} Portal")

    def test_marketing_pages_are_public_on_root_and_tenant_hosts(self):
        for authenticated in (False, True):
            for host, organization in (
                ("momentumteam.app", None),
                ("gos.momentumteam.app", self.gos),
            ):
                if authenticated:
                    self.login_on_host(host, organization)
                else:
                    self.client.logout()
                for url_name in (
                    "marketing_features",
                    "marketing_pricing",
                    "marketing_onboarding",
                    "about",
                    "privacy_policy",
                    "terms_of_service",
                ):
                    with self.subTest(
                        authenticated=authenticated, host=host, url_name=url_name
                    ):
                        path = (
                            "/terms/"
                            if url_name == "terms_of_service"
                            else reverse(url_name)
                        )
                        response = self.client.get(path, HTTP_HOST=host)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(
                            response.wsgi_request.organization, organization
                        )

    def test_platform_policies_and_footer_are_team_independent(self):
        for authenticated in (False, True):
            for host in ("momentumteam.app", "gos.momentumteam.app"):
                if authenticated:
                    organization = self.gos if host.startswith("gos.") else None
                    self.login_on_host(host, organization)
                else:
                    self.client.logout()
                with self.subTest(authenticated=authenticated, host=host):
                    privacy = self.client.get("/privacy/", HTTP_HOST=host)
                    terms = self.client.get("/terms/", HTTP_HOST=host)

                    self.assertEqual(privacy.status_code, 200)
                    self.assertEqual(terms.status_code, 200)
                    self.assertContains(privacy, "Momentum Privacy Policy")
                    self.assertContains(privacy, "COPPA")
                    self.assertContains(
                        privacy, "An organization decides what information to collect"
                    )
                    self.assertContains(
                        privacy, "Momentum uses information to operate accounts"
                    )
                    self.assertContains(
                        privacy, "Outgoing email history is retained for 30 days"
                    )
                    self.assertContains(privacy, "hello@momentumteam.app")
                    self.assertContains(terms, "Momentum Terms of Service")
                    self.assertContains(terms, "hello@momentumteam.app")

                    for response in (privacy, terms):
                        footer = response.content.decode().split("<footer", 1)[1]
                        self.assertIn(f'href="{reverse("privacy_policy")}"', footer)
                        self.assertIn('href="/terms/"', footer)
                        self.assertNotIn(reverse("non_discrimination_policy"), footer)
                        article = (
                            response.content.decode()
                            .split("<article", 1)[1]
                            .split("</article>", 1)[0]
                        )
                        self.assertNotIn("Girls of Steel", article)
                        self.assertNotIn("girlsofsteelrobotics.org", article)
                        self.assertNotIn("Transact Campus", article)

    def test_policy_footer_links_open_new_tabs_only_on_organization_hosts(self):
        now = timezone.now()
        OrganizationDomain.objects.create(
            organization=self.gos,
            hostname="gos.example.org",
            status=OrganizationDomain.STATUS_ACTIVE,
            dns_verified_at=now,
            activated_at=now,
            activated_by=self.user,
        )

        for authenticated in (False, True):
            for host, organization in (
                ("momentumteam.app", None),
                ("gos.momentumteam.app", self.gos),
                ("gos.example.org", self.gos),
            ):
                if authenticated:
                    self.login_on_host(host, organization)
                else:
                    self.client.logout()
                with self.subTest(authenticated=authenticated, host=host):
                    response = self.client.get("/features/", HTTP_HOST=host)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.wsgi_request.organization, organization)

                    footer = response.content.decode().split("<footer", 1)[1]
                    for url_name, label in (
                        ("privacy_policy", "Privacy Policy"),
                        ("terms_of_service", "Terms of Service"),
                    ):
                        href = reverse(url_name)
                        link = next(
                            line.strip()
                            for line in footer.splitlines()
                            if f'href="{href}"' in line
                        )
                        if organization:
                            self.assertIn('target="_blank"', link)
                            self.assertIn('rel="noopener"', link)
                            self.assertIn(
                                f'aria-label="{label} (opens in a new tab)"', link
                            )
                        else:
                            self.assertNotIn('target="_blank"', link)
                            self.assertNotIn("aria-label=", link)

    @override_settings(SITE_URL="https://momentumteam.app")
    def test_organization_footer_uses_shared_name_and_links_to_momentum(self):
        self.gos.name = "Updated Team"
        self.gos.set_setting("portal_title", "Retired Portal Title")
        self.gos.set_setting("footer_tagline", "Legacy footer tagline")
        self.gos.save(update_fields=["name", "updated_at"])

        response = self.client.get("/features/", HTTP_HOST="gos.momentumteam.app")

        self.assertEqual(response.status_code, 200)
        footer = response.content.decode().split("<footer", 1)[1]
        self.assertIn("Updated Team Portal", footer)
        self.assertNotIn("Retired Portal Title", footer)
        self.assertIn('href="https://momentumteam.app"', footer)
        self.assertIn('target="_blank"', footer)
        self.assertIn('rel="noopener"', footer)
        self.assertIn(">Powered by Momentum</a>", footer)
        self.assertNotIn("Legacy footer tagline", footer)

    @override_settings(
        MOMENTUM_ROOT_DOMAIN="localhost",
        SITE_URL="http://gos.localhost:8000",
    )
    def test_organization_footer_links_to_root_domain_from_local_subdomain(self):
        response = self.client.get("/features/", HTTP_HOST="gos.localhost:8000")

        self.assertEqual(response.status_code, 200)
        footer = response.content.decode().split("<footer", 1)[1]
        self.assertIn('href="http://localhost:8000"', footer)
        self.assertNotIn('href="http://gos.localhost:8000"', footer)

    def test_organization_footer_uses_root_domain_without_site_url(self):
        with patch("organizations.utils.get_site_base_url", return_value=""):
            response = self.client.get("/features/", HTTP_HOST="gos.momentumteam.app")

        self.assertEqual(response.status_code, 200)
        footer = response.content.decode().split("<footer", 1)[1]
        self.assertIn('href="http://momentumteam.app"', footer)

    def test_policy_pages_are_not_served_on_unknown_hosts(self):
        for authenticated in (False, True):
            if authenticated:
                self.client.force_login(self.user)
            else:
                self.client.logout()

            for path in ("/privacy/", "/terms/"):
                with self.subTest(authenticated=authenticated, path=path):
                    response = self.client.get(
                        path, HTTP_HOST="unknown.momentumteam.app"
                    )
                    self.assertEqual(response.status_code, 404)

    def test_marketing_home_links_to_feature_pricing_and_getting_started_pages(self):
        response = self.client.get("/", HTTP_HOST="momentumteam.app")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{reverse("marketing_features")}"')
        self.assertContains(response, f'href="{reverse("marketing_pricing")}"')
        self.assertContains(response, f'href="{reverse("marketing_onboarding")}"')

    def test_public_pages_use_momentum_contact_email(self):
        public_pages = (
            ("momentumteam.app", "landing"),
            ("momentumteam.app", "marketing_features"),
            ("momentumteam.app", "marketing_pricing"),
            ("momentumteam.app", "marketing_onboarding"),
            ("gos.momentumteam.app", "marketing_features"),
            ("gos.momentumteam.app", "marketing_pricing"),
            ("gos.momentumteam.app", "marketing_onboarding"),
            ("gos.momentumteam.app", "privacy_policy"),
        )

        for host, url_name in public_pages:
            with self.subTest(host=host, url_name=url_name):
                response = self.client.get(reverse(url_name), HTTP_HOST=host)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "mailto:hello@momentumteam.app")
                self.assertContains(response, "hello@momentumteam.app")
                self.assertNotContains(response, "leads@girlsofsteelrobotics.org")
                self.assertNotContains(
                    response, "slidingscale@girlsofsteelrobotics.org"
                )

    def test_marketing_navigation_is_only_available_to_anonymous_platform_visitors(
        self,
    ):
        now = timezone.now()
        OrganizationDomain.objects.create(
            organization=self.gos,
            hostname="gos.example.org",
            status=OrganizationDomain.STATUS_ACTIVE,
            dns_verified_at=now,
            activated_at=now,
            activated_by=self.user,
        )
        routes = (
            ("momentumteam.app", "landing", True),
            ("momentumteam.app", "marketing_features", True),
            ("momentumteam.app", "marketing_pricing", True),
            ("momentumteam.app", "marketing_onboarding", True),
            ("momentumteam.app", "about", True),
            ("www.momentumteam.app", "marketing_features", True),
            ("gos.momentumteam.app", "marketing_features", False),
            ("gos.momentumteam.app", "marketing_pricing", False),
            ("gos.momentumteam.app", "marketing_onboarding", False),
            ("gos.example.org", "marketing_features", False),
            ("gos.example.org", "marketing_pricing", False),
            ("gos.example.org", "marketing_onboarding", False),
        )

        for authenticated in (False, True):
            for host, url_name, show_marketing_links in routes:
                organization = (
                    None
                    if host in ("momentumteam.app", "www.momentumteam.app")
                    else self.gos
                )
                if authenticated:
                    self.login_on_host(host, organization)
                else:
                    self.client.logout()
                with self.subTest(authenticated=authenticated, host=host, url=url_name):
                    response = self.client.get(reverse(url_name), HTTP_HOST=host)
                    navbar = (
                        response.content.decode()
                        .split("<nav", 1)[1]
                        .split("</nav>", 1)[0]
                    )

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.wsgi_request.organization, organization)
                    self.assertIn(
                        'data-bs-target="#mainNavbar" aria-controls="mainNavbar"',
                        navbar,
                    )
                    for nav_name, label in (
                        ("marketing_features", "Features"),
                        ("marketing_pricing", "Pricing"),
                        ("about", "About"),
                        ("marketing_onboarding", "Getting Started"),
                    ):
                        active = url_name == nav_name
                        link_class = "nav-link active" if active else "nav-link"
                        aria_current = ' aria-current="page"' if active else ""
                        link = (
                            f'<a class="{link_class}" href="{reverse(nav_name)}"'
                            f"{aria_current}>{label}</a>"
                        )
                        if show_marketing_links and not authenticated:
                            self.assertIn(link, navbar)
                        else:
                            self.assertNotIn(f">{label}</a>", navbar)

                    if authenticated:
                        logout_url = (
                            reverse("platform_admin:logout")
                            if organization is None
                            else reverse("tenant_logout")
                        )
                        self.assertIn(f'action="{logout_url}"', navbar)
                        self.assertIn(">My Profile</a>", navbar)
                        self.assertNotIn('href="/login/"', navbar)
                        self.assertNotIn('href="/platform-admin/login/"', navbar)
                        self.assertNotIn("Apply to the Program", navbar)
                    elif host == "momentumteam.app":
                        self.assertIn('href="/platform-admin/login/"', navbar)
                        self.assertIn("Team Log In", navbar)
                        self.assertNotIn("Apply to the Program", navbar)
                    elif organization:
                        self.assertIn('href="/login/"', navbar)
                        self.assertIn("Apply to the Program", navbar)
                        self.assertIn(">Log In</a>", navbar)

            if authenticated:
                for host in ("gos.momentumteam.app", "gos.example.org"):
                    self.login_on_host(host, self.gos)
                    with self.subTest(authenticated=True, host=host, url="dashboard"):
                        response = self.client.get(
                            reverse("profile_dashboard"), HTTP_HOST=host
                        )
                        navbar = (
                            response.content.decode()
                            .split("<nav", 1)[1]
                            .split("</nav>", 1)[0]
                        )
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.wsgi_request.organization, self.gos)
                        self.assertNotIn(">Features</a>", navbar)
                        self.assertNotIn(">Pricing</a>", navbar)
                        self.assertNotIn(">About</a>", navbar)
                        self.assertNotIn(">Getting Started</a>", navbar)

    def test_feature_page_groups_supported_workflows_and_qualifies_limits(self):
        response = self.client.get(
            reverse("marketing_features"), HTTP_HOST="momentumteam.app"
        )

        self.assertEqual(response.status_code, 200)
        for category in (
            "Run your program",
            "Keep everyone connected",
            "Make activities happen",
            "Support families and recognize students",
        ):
            self.assertContains(response, category)
        self.assertContains(response, "does not process payments")
        self.assertContains(response, "Calendar subscriptions are read-only")
        self.assertContains(response, "mailto:hello@momentumteam.app")

    def test_pricing_page_discloses_proposed_tiers_boundaries_and_counting(self):
        response = self.client.get(
            reverse("marketing_pricing"), HTTP_HOST="momentumteam.app"
        )

        self.assertEqual(response.status_code, 200)
        for pricing_detail in (
            "Proposed pricing",
            "$30",
            "$50",
            "$80",
            "Up to 32 students",
            "33–82 students",
            "83–164 students",
            "165+ students",
            "distinct student",
            "active enrollment on any day",
            "Applicants without an active enrollment are not included",
            "Subscription billing is not implemented",
        ):
            self.assertContains(response, pricing_detail)

        rendered = response.content.decode()
        for plan_row in (
            r'<th scope="row">Small</th>\s*<td>Up to 30 students</td>\s*'
            r"<td>\$30/month</td>\s*<td>Up to 32 students</td>",
            r'<th scope="row">Medium</th>\s*<td>31–75 students</td>\s*'
            r"<td>\$50/month</td>\s*<td>33–82 students</td>",
            r'<th scope="row">Large</th>\s*<td>76–150 students</td>\s*'
            r"<td>\$80/month</td>\s*<td>83–164 students</td>",
        ):
            self.assertRegex(rendered, plan_row)
