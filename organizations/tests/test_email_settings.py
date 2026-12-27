import json
from copy import deepcopy
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core import mail
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import (
    Organization,
    OrganizationDomain,
    OrganizationEmailDomain,
    OrganizationSettings,
    UserOrganizationMembership,
)
from organizations.utils import (
    get_organization_email_settings,
    get_sender_accounts,
    update_organization_email_settings,
)
from programs.forms import ProgramEmailBalancesForm, ProgramEmailForm
from programs.models import Adult, Program
from programs.utils.notifications import (
    SenderUnavailableError,
    get_sender_connection,
    send_otp_email,
)


class OrganizationEmailSettingsUtilsTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Test Robotics", slug="test-org")
        self.org_settings = OrganizationSettings.objects.create(organization=self.org)

    def test_get_organization_email_settings_defaults(self):
        with override_settings(
            DEFAULT_FROM_NAME="Platform Default",
            DEFAULT_REPLY_TO_EMAIL="platform-reply@example.com",
            NOTIFICATION_FROM_EMAIL="notifications@platform.example.com",
        ):
            email_cfg = get_organization_email_settings(self.org)
            self.assertEqual(email_cfg["sender_display_name"], "Test Robotics")
            self.assertEqual(email_cfg["reply_to_email"], "platform-reply@example.com")
            self.assertEqual(
                email_cfg["notification_from_email"],
                "notifications@platform.example.com",
            )
            self.assertEqual(email_cfg["sender_accounts"], [])

    @override_settings(NOTIFICATION_FROM_EMAIL="notifications@example.test")
    def test_portal_titles_are_used_for_each_organizations_outgoing_email(self):
        self.org.settings["portal_title"] = "First Portal"
        self.org.save(update_fields=["settings"])
        other = Organization.objects.create(
            name="Other Robotics",
            slug="other-robotics",
            settings={"portal_title": "Second Portal"},
        )

        send_otp_email("first@example.test", "123456", organization=self.org)
        send_otp_email("second@example.test", "123456", organization=other)

        self.assertEqual(
            mail.outbox[0].from_email, '"First Portal" <notifications@example.test>'
        )
        self.assertEqual(
            mail.outbox[1].from_email, '"Second Portal" <notifications@example.test>'
        )
        self.assertEqual(
            get_sender_connection("DEFAULT", organization=self.org)[1],
            '"First Portal" <notifications@example.test>',
        )

    def test_explicit_sender_display_name_takes_precedence_over_portal_title(self):
        self.org.settings["portal_title"] = "Team Portal"
        self.org_settings.data = {
            "email_settings": {"sender_display_name": "Team Leads"}
        }
        self.org_settings.save()

        self.assertEqual(
            get_organization_email_settings(self.org)["sender_display_name"],
            "Team Leads",
        )

    def test_get_organization_email_settings_customized(self):
        self.org_settings.data = {
            "email_settings": {
                "sender_display_name": "Team 1234",
                "reply_to_email": "leads@team1234.org",
                "notification_from_email": "notifications@team1234.org",
                "sender_accounts": [
                    {
                        "key": "leads",
                        "display_name": "Team 1234 Leads",
                        "email": "leads@team1234.org",
                        "reply_to": "leads@team1234.org",
                    }
                ],
                "custom_domain": {
                    "enabled": True,
                    "domain": "team1234.org",
                    "from_email": "notifications@team1234.org",
                },
            }
        }
        self.org_settings.save()

        email_cfg = get_organization_email_settings(self.org)
        self.assertEqual(email_cfg["sender_display_name"], "Team 1234")
        self.assertEqual(email_cfg["reply_to_email"], "leads@team1234.org")
        self.assertEqual(
            email_cfg["notification_from_email"], "notifications@team1234.org"
        )
        self.assertEqual(len(email_cfg["sender_accounts"]), 1)
        self.assertEqual(email_cfg["sender_accounts"][0]["key"], "leads")
        self.assertTrue(email_cfg["custom_domain"]["enabled"])

    def test_get_sender_accounts_fallback_to_settings(self):
        with override_settings(
            EMAIL_SENDER_ACCOUNTS=[
                {
                    "key": "global_leads",
                    "display_name": "Global Leads",
                    "email": "global@example.com",
                    "reply_to": "global@example.com",
                }
            ]
        ):
            # No custom accounts on org -> falls back to settings.EMAIL_SENDER_ACCOUNTS
            accounts = get_sender_accounts(self.org)
            self.assertEqual(len(accounts), 1)
            self.assertEqual(accounts[0]["key"], "global_leads")

    def test_get_sender_accounts_uses_org_accounts_when_configured(self):
        self.org_settings.data = {
            "email_settings": {
                "sender_accounts": [
                    {
                        "key": "custom_acc",
                        "display_name": "Custom Identity",
                        "email": "custom@example.com",
                        "reply_to": "custom@example.com",
                    }
                ]
            }
        }
        self.org_settings.save()

        accounts = get_sender_accounts(self.org)
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0]["key"], "custom_acc")

    def test_get_sender_connection_with_org_accounts(self):
        OrganizationEmailDomain.objects.create(
            organization=self.org,
            hostname="orgbrand.com",
            status="approved",
            approved_at=timezone.now(),
            approved_by=User.objects.create_superuser(
                username="sender-operator", email="operator@example.test"
            ),
        )
        self.org_settings.data = {
            "email_settings": {
                "sender_display_name": "Org Brand",
                "reply_to_email": "org-default-reply@example.com",
                "notification_from_email": "notifications@orgbrand.com",
                "sender_accounts": [
                    {
                        "key": "mentors",
                        "display_name": "Org Mentors",
                        "email": "mentors@orgbrand.com",
                        "reply_to": "mentors-reply@orgbrand.com",
                    }
                ],
            }
        }
        self.org_settings.save()

        # Selected custom account
        conn, from_email, reply_to = get_sender_connection(
            "mentors", organization=self.org
        )
        self.assertEqual(from_email, '"Org Mentors" <mentors@orgbrand.com>')
        self.assertEqual(reply_to, "mentors-reply@orgbrand.com")

        # Default connection
        conn, from_email, reply_to = get_sender_connection(
            "DEFAULT", organization=self.org
        )
        self.assertEqual(from_email, '"Org Brand" <notifications@orgbrand.com>')
        self.assertEqual(reply_to, "org-default-reply@example.com")

    @override_settings(
        EMAIL_SENDER_ACCOUNTS=[{"key": "other", "email": "global@example.test"}]
    )
    def test_messaging_sender_lookup_rejects_unavailable_or_foreign_accounts(self):
        OrganizationEmailDomain.objects.create(
            organization=self.org,
            hostname="example.test",
            status="approved",
            approved_at=timezone.now(),
            approved_by=User.objects.create_superuser(
                username="sender-operator", email="operator@example.test"
            ),
        )
        other_org = Organization.objects.create(name="Other", slug="other-sender")
        OrganizationSettings.objects.create(
            organization=other_org,
            data={
                "email_settings": {
                    "sender_accounts": [
                        {"key": "foreign", "email": "foreign@example.test"}
                    ]
                }
            },
        )
        self.org_settings.data = {
            "email_settings": {
                "sender_accounts": [{"key": "team", "email": "team@example.test"}]
            }
        }
        self.org_settings.save()
        _, from_email, _ = get_sender_connection(
            "team", organization=self.org, for_messaging=True
        )
        self.assertIn("team@example.test", from_email)
        for selected in ("other", "foreign", "DEFAULT", "", "MOMENTUM"):
            with self.subTest(selected=selected):
                with self.assertRaises(SenderUnavailableError):
                    get_sender_connection(
                        selected, organization=self.org, for_messaging=True
                    )

        self.org_settings.data = {"email_settings": {}}
        self.org_settings.save()
        with self.assertRaises(SenderUnavailableError):
            get_sender_connection("other", organization=self.org, for_messaging=True)
        _, from_email, _ = get_sender_connection(
            "DEFAULT", organization=self.org, for_messaging=True
        )
        self.assertNotIn("global@example.test", from_email)

    def test_messaging_sender_lookup_fails_on_settings_database_error(self):
        with patch(
            "organizations.utils.OrganizationSettings.objects.filter",
            side_effect=DatabaseError("settings unavailable"),
        ):
            with self.assertRaises(DatabaseError):
                get_sender_connection(
                    "DEFAULT", organization=self.org, for_messaging=True
                )

    def test_messaging_sender_lookup_requires_valid_organization_settings(self):
        with self.assertRaises(SenderUnavailableError):
            get_sender_connection("DEFAULT", for_messaging=True)
        self.org_settings.data = {"email_settings": {"sender_accounts": {}}}
        self.org_settings.save()
        with self.assertRaises(SenderUnavailableError):
            get_sender_connection("DEFAULT", organization=self.org, for_messaging=True)


class PortalEmailSettingsViewTests(TestCase):
    def setUp(self):
        self.password = "password123"  # nosec B105 B106
        self.lead_user = User.objects.create_user(
            username="lead_user", password=self.password
        )
        self.lead_group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.lead_user.groups.add(self.lead_group)

        self.mentor_user = User.objects.create_user(
            username="regular_mentor", password=self.password
        )
        self.mentor_group, _ = Group.objects.get_or_create(name="Mentor")
        self.mentor_user.groups.add(self.mentor_group)
        Adult.objects.create(
            user=self.mentor_user,
            legal_first_name="Regular",
            last_name="Mentor",
            is_mentor=True,
        )

        self.org, _ = Organization.objects.get_or_create(
            slug="gos", defaults={"name": "Girls of Steel"}
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.lead_user,
            organization=self.org,
            role="LeadMentor",
            defaults={"is_active": True},
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.mentor_user,
            organization=self.org,
            role="Mentor",
            defaults={"is_active": True},
        )
        self.org_settings, _ = OrganizationSettings.objects.get_or_create(
            organization=self.org
        )
        org_settings = dict(self.org.settings or {})
        org_settings.update(
            org_account_enabled=True,
            org_email_domain="example.com",
        )
        self.org.settings = org_settings
        self.org.save(update_fields=["settings"])
        now = timezone.now()
        OrganizationDomain.objects.update_or_create(
            organization=self.org,
            hostname="girlsofsteelrobotics.org",
            defaults={
                "status": OrganizationDomain.STATUS_ACTIVE,
                "dns_verified_at": now,
                "activated_at": now,
                "activated_by": self.lead_user,
            },
        )
        OrganizationEmailDomain.objects.create(
            organization=self.org,
            hostname="girlsofsteelrobotics.org",
            status="approved",
            approved_at=now,
            approved_by=User.objects.create_superuser(
                username="sender-operator", email="operator@example.test"
            ),
        )
        self.url = reverse("portal_email_settings")

    def login_as_member(self, user, organization=None, host="testserver"):
        organization = organization or self.org
        org_settings = dict(organization.settings or {})
        org_settings.update(
            org_account_enabled=True,
            org_email_domain="example.com",
        )
        organization.settings = org_settings
        organization.save(update_fields=["settings"])
        return scoped_login(
            self.client,
            user,
            organization=organization,
            host=host,
            login_email=f"{user.username}@example.com",
        )

    def test_non_lead_mentor_denied(self):
        self.login_as_member(self.mentor_user)
        resp = self.client.post(
            self.url,
            {
                "action": "update_email_settings",
                "sender_display_name": "Hacked",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse("home"))

    def test_non_lead_cannot_update_separate_email_forms(self):
        original_data = deepcopy(self.org_settings.data)
        self.login_as_member(self.mentor_user)
        for data in (
            {
                "action": "update_general_email_settings",
                "sender_display_name": "Hacked",
                "reply_to_email": "hacked@example.test",
            },
            {
                "action": "update_notification_sender",
                "notification_from_email": "hacked@girlsofsteelrobotics.org",
            },
        ):
            with self.subTest(action=data["action"]):
                response = self.client.post(self.url, data)
                self.assertRedirects(
                    response, reverse("home"), fetch_redirect_response=False
                )
        self.org_settings.refresh_from_db()
        self.assertEqual(self.org_settings.data, original_data)

    def test_lead_mentor_updates_general_email_settings(self):
        self.login_as_member(self.lead_user)
        resp = self.client.post(
            self.url,
            {
                "action": "update_email_settings",
                "sender_display_name": "New Team Name",
                "reply_to_email": "new-leads@example.com",
                "notification_from_email": "notifications@girlsofsteelrobotics.org",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("tab=email", resp.url)

        self.org_settings.refresh_from_db()
        email_cfg = self.org_settings.data.get("email_settings", {})
        self.assertEqual(email_cfg["sender_display_name"], "New Team Name")
        self.assertEqual(email_cfg["reply_to_email"], "new-leads@example.com")
        self.assertEqual(
            email_cfg["notification_from_email"],
            "notifications@girlsofsteelrobotics.org",
        )
        self.assertNotIn("custom_domain", email_cfg)

    def test_general_email_form_preserves_unapproved_notification_sender(self):
        self.org_settings.data = {
            "email_settings": {"notification_from_email": "old@unapproved.example"}
        }
        self.org_settings.save()
        self.login_as_member(self.lead_user)
        self.client.post(
            self.url,
            {
                "action": "update_general_email_settings",
                "sender_display_name": "Team Name",
                "reply_to_email": "replies@example.test",
            },
        )
        self.org_settings.refresh_from_db()
        email_cfg = self.org_settings.data["email_settings"]
        self.assertEqual(email_cfg["sender_display_name"], "Team Name")
        self.assertEqual(email_cfg["reply_to_email"], "replies@example.test")
        self.assertEqual(email_cfg["notification_from_email"], "old@unapproved.example")

    def test_notification_sender_form_preserves_general_settings_and_validates(self):
        self.org_settings.data = {
            "email_settings": {
                "sender_display_name": "Team Name",
                "reply_to_email": "replies@example.test",
            }
        }
        self.org_settings.save()
        self.login_as_member(self.lead_user)
        for address, expected in (
            (
                "notifications@girlsofsteelrobotics.org",
                "notifications@girlsofsteelrobotics.org",
            ),
            ("sender@unapproved.example", "notifications@girlsofsteelrobotics.org"),
            ("", ""),
        ):
            with self.subTest(address=address):
                self.client.post(
                    self.url,
                    {
                        "action": "update_notification_sender",
                        "notification_from_email": address,
                    },
                )
                self.org_settings.refresh_from_db()
                email_cfg = self.org_settings.data["email_settings"]
                self.assertEqual(email_cfg["notification_from_email"], expected)
                self.assertEqual(email_cfg["sender_display_name"], "Team Name")
                self.assertEqual(email_cfg["reply_to_email"], "replies@example.test")

    def test_email_page_groups_general_and_notification_settings(self):
        self.login_as_member(self.lead_user)
        response = self.client.get(reverse("portal_settings"), {"tab": "email"})
        content = response.content.decode()
        general = content.index('name="action" value="update_general_email_settings"')
        domain = content.index('name="hostname" id="email_sending_domain"')
        identities = content.index("Sender Identities &amp; Reply-To Addresses")
        notification = content.index('name="action" value="update_notification_sender"')
        self.assertLess(general, domain)
        self.assertLess(domain, identities)
        self.assertLess(identities, notification)
        self.assertIn('name="sender_display_name"', content[general:domain])
        self.assertIn('name="reply_to_email"', content[general:domain])
        self.assertIn('name="notification_from_email"', content[notification:])

    def test_sender_identity_explanation_and_add_button_are_near_list(self):
        self.login_as_member(self.lead_user)
        response = self.client.get(reverse("portal_settings"), {"tab": "email"})
        self.assertContains(
            response, "It does not change the address used for automated notifications."
        )
        self.assertContains(response, "Choose when composing")
        self.assertContains(
            response,
            "If you haven't added any identities, composed messages use the notification sender above.",
        )
        content = response.content.decode()
        preferences = content.index('name="action" value="update_sender_preferences"')
        heading = content.index(">Sender identities</h6>")
        button = content.index('data-bs-target="#addSenderAccountCollapse"')
        add_form = content.index('id="addSenderAccountCollapse"')
        table = content.index("<!-- Identities Table -->")
        self.assertLess(preferences, heading)
        self.assertLess(heading, button)
        self.assertLess(button, add_form)
        self.assertLess(add_form, table)
        self.assertContains(response, "No sender identities added.")

    @override_settings(NOTIFICATION_FROM_EMAIL="notifications@momentum.example")
    def test_sender_override_field_shows_stored_value_and_effective_sender(self):
        self.org_settings.data = {"email_settings": {}}
        self.org_settings.save()
        self.login_as_member(self.lead_user)

        response = self.client.get(reverse("portal_settings"), {"tab": "email"})

        self.assertContains(
            response, 'id="email_notification_from_email" class="form-control" value=""'
        )
        self.assertContains(
            response, "Saved or default address: notifications@momentum.example"
        )

        self.org_settings.data = {
            "email_settings": {"notification_from_email": "team@example.test"}
        }
        self.org_settings.save()
        response = self.client.get(reverse("portal_settings"), {"tab": "email"})
        self.assertContains(
            response,
            'id="email_notification_from_email" class="form-control" value="team@example.test"',
        )
        self.assertContains(response, "Saved or default address: team@example.test")
        self.assertContains(response, "This saved address is not approved for sending")

    @override_settings(NOTIFICATION_FROM_EMAIL="notifications@momentum.example")
    def test_explicit_momentum_notification_sender_needs_no_tenant_domain(self):
        self.login_as_member(self.lead_user)
        self.client.post(
            self.url,
            {
                "action": "update_email_settings",
                "sender_display_name": "Team",
                "reply_to_email": "team@example.test",
                "notification_from_email": "notifications@momentum.example",
            },
        )
        self.org_settings.refresh_from_db()
        self.assertEqual(
            self.org_settings.data["email_settings"]["notification_from_email"],
            "notifications@momentum.example",
        )

    @override_settings(NOTIFICATION_FROM_EMAIL="notifications@momentum.example")
    def test_platform_sender_exception_is_exact_for_local_part(self):
        self.login_as_member(self.lead_user)
        response = self.client.post(
            self.url,
            {
                "action": "update_email_settings",
                "sender_display_name": "Team",
                "reply_to_email": "team@example.test",
                "notification_from_email": "NOTIFICATIONS@momentum.example",
            },
            follow=True,
        )
        self.assertContains(response, "sending domain approved")
        self.org_settings.refresh_from_db()
        self.assertFalse(
            self.org_settings.data.get("email_settings", {}).get(
                "notification_from_email"
            )
        )

    @override_settings(NOTIFICATION_FROM_EMAIL="initial@momentum.example")
    def test_other_email_settings_do_not_pin_default_sender(self):
        self.login_as_member(self.lead_user)
        actions = (
            {"action": "update_branding", "organization_name": "Test Team"},
            {
                "action": "add_sender_account",
                "key": "team",
                "display_name": "Team",
                "email": "team@girlsofsteelrobotics.org",
            },
        )
        for data in actions:
            with self.subTest(action=data["action"]):
                self.org_settings.data = {"email_settings": {}}
                self.org_settings.save()
                response = self.client.post(self.url, data)
                self.assertEqual(response.status_code, 302)
                self.org_settings.refresh_from_db()
                self.assertFalse(
                    self.org_settings.data["email_settings"].get(
                        "notification_from_email"
                    )
                )
                with override_settings(
                    NOTIFICATION_FROM_EMAIL="later@momentum.example"
                ):
                    self.assertEqual(
                        get_organization_email_settings(self.org)[
                            "notification_from_email"
                        ],
                        "later@momentum.example",
                    )

    @override_settings(NOTIFICATION_FROM_EMAIL="initial@momentum.example")
    def test_explicit_sender_override_survives_other_settings_changes(self):
        OrganizationEmailDomain.objects.create(
            organization=self.org,
            hostname="example.test",
            status="approved",
            approved_at=timezone.now(),
            approved_by=User.objects.get(username="sender-operator"),
        )
        self.org_settings.data = {
            "email_settings": {"notification_from_email": "team@example.test"}
        }
        self.org_settings.save()
        self.login_as_member(self.lead_user)
        response = self.client.post(
            self.url,
            {
                "action": "add_sender_account",
                "key": "team",
                "display_name": "Team",
                "email": "team@example.test",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.org_settings.refresh_from_db()
        self.assertEqual(
            self.org_settings.data["email_settings"]["sender_accounts"][0]["email"],
            "team@example.test",
        )
        self.assertEqual(
            self.org_settings.data["email_settings"]["notification_from_email"],
            "team@example.test",
        )
        with override_settings(NOTIFICATION_FROM_EMAIL="later@momentum.example"):
            self.assertEqual(
                get_organization_email_settings(self.org)["notification_from_email"],
                "team@example.test",
            )

    @override_settings(NOTIFICATION_FROM_EMAIL="initial@momentum.example")
    def test_clearing_sender_override_is_organization_scoped(self):
        other = Organization.objects.create(
            name="Other Team", slug="sender-other", subdomain="sender-other"
        )
        other_settings = OrganizationSettings.objects.create(
            organization=other,
            data={"email_settings": {"notification_from_email": "other@example.test"}},
        )
        self.org_settings.data = {
            "email_settings": {"notification_from_email": "gos@example.test"}
        }
        self.org_settings.save()
        UserOrganizationMembership.objects.create(
            user=self.lead_user, organization=other, role="LeadMentor", is_active=True
        )
        self.login_as_member(self.lead_user, other, "sender-other.localhost")
        host = "sender-other.localhost"

        response = self.client.get(
            reverse("portal_settings"), {"tab": "email"}, HTTP_HOST=host
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["notification_from_override"], "other@example.test"
        )

        response = self.client.post(
            self.url,
            {
                "action": "update_email_settings",
                "sender_display_name": "Other Team",
                "reply_to_email": "reply@example.test",
                "notification_from_email": "",
            },
            HTTP_HOST=host,
        )
        self.assertEqual(response.status_code, 302)
        other_settings.refresh_from_db()
        self.org_settings.refresh_from_db()
        self.assertEqual(
            other_settings.data["email_settings"]["notification_from_email"], ""
        )
        self.assertEqual(
            self.org_settings.data["email_settings"]["notification_from_email"],
            "gos@example.test",
        )
        with override_settings(NOTIFICATION_FROM_EMAIL="later@momentum.example"):
            self.assertEqual(
                get_organization_email_settings(other)["notification_from_email"],
                "later@momentum.example",
            )

    def test_separate_email_forms_update_only_current_organization(self):
        other = Organization.objects.create(
            name="Other Team", slug="other-email-forms", subdomain="other-email-forms"
        )
        other_settings = OrganizationSettings.objects.create(
            organization=other,
            data={"email_settings": {"notification_from_email": "old@other.example"}},
        )
        self.org_settings.data = {
            "email_settings": {
                "sender_display_name": "Original",
                "notification_from_email": "original@example.test",
            }
        }
        self.org_settings.save()
        UserOrganizationMembership.objects.create(
            user=self.lead_user, organization=other, role="LeadMentor", is_active=True
        )
        self.login_as_member(self.lead_user, other, "other-email-forms.localhost")
        host = "other-email-forms.localhost"
        for data in (
            {
                "action": "update_general_email_settings",
                "sender_display_name": "Other Team",
                "reply_to_email": "other@example.test",
            },
            {"action": "update_notification_sender", "notification_from_email": ""},
        ):
            self.client.post(self.url, data, HTTP_HOST=host)
        other_settings.refresh_from_db()
        self.org_settings.refresh_from_db()
        self.assertEqual(
            other_settings.data["email_settings"]["sender_display_name"], "Other Team"
        )
        self.assertEqual(
            other_settings.data["email_settings"]["notification_from_email"], ""
        )
        self.assertEqual(
            self.org_settings.data["email_settings"]["sender_display_name"], "Original"
        )
        self.assertEqual(
            self.org_settings.data["email_settings"]["notification_from_email"],
            "original@example.test",
        )

    def test_lead_mentor_crud_sender_accounts(self):
        self.login_as_member(self.lead_user)

        # 1. Add sender account
        resp = self.client.post(
            self.url,
            {
                "action": "add_sender_account",
                "key": "outreach",
                "display_name": "GoS Outreach",
                "email": "outreach@girlsofsteelrobotics.org",
                "reply_to": "outreach-team@girlsofsteelrobotics.org",
            },
        )
        self.assertEqual(resp.status_code, 302)

        self.org_settings.refresh_from_db()
        accounts = self.org_settings.data.get("email_settings", {}).get(
            "sender_accounts", []
        )
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0]["key"], "outreach")
        self.assertEqual(accounts[0]["display_name"], "GoS Outreach")

        # 2. Add duplicate key rejected
        resp = self.client.post(
            self.url,
            {
                "action": "add_sender_account",
                "key": "outreach",
                "display_name": "Duplicate Outreach",
                "email": "outreach2@girlsofsteelrobotics.org",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.org_settings.refresh_from_db()
        accounts = self.org_settings.data.get("email_settings", {}).get(
            "sender_accounts", []
        )
        self.assertEqual(len(accounts), 1)

        # 3. Update sender account
        resp = self.client.post(
            self.url,
            {
                "action": "update_sender_account",
                "key": "outreach",
                "display_name": "GoS Outreach Team",
                "email": "outreach-updated@girlsofsteelrobotics.org",
                "reply_to": "outreach-reply@girlsofsteelrobotics.org",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.org_settings.refresh_from_db()
        accounts = self.org_settings.data.get("email_settings", {}).get(
            "sender_accounts", []
        )
        self.assertEqual(accounts[0]["display_name"], "GoS Outreach Team")
        self.assertEqual(
            accounts[0]["email"], "outreach-updated@girlsofsteelrobotics.org"
        )

        # 4. Delete sender account
        resp = self.client.post(
            self.url,
            {
                "action": "delete_sender_account",
                "key": "outreach",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.org_settings.refresh_from_db()
        accounts = self.org_settings.data.get("email_settings", {}).get(
            "sender_accounts", []
        )
        self.assertEqual(len(accounts), 0)

    def test_portal_settings_page_renders_email_tab(self):
        self.login_as_member(self.lead_user)
        resp = self.client.get(reverse("portal_settings") + "?tab=email")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Email Settings")
        self.assertContains(resp, "Sender Identities")
        self.assertContains(resp, "Reply-To")
        # Check for user-friendly explanation of default sending and configurable settings
        self.assertContains(
            resp,
            "By default, messages will be sent from the system's email address, but you can update that with the settings below.",
        )
        self.assertContains(resp, "Sending from your team's email address")
        self.assertContains(resp, "You can use the Momentum sender")
        self.assertContains(resp, "does not contact support")
        self.assertContains(resp, "Contact Momentum support")
        self.assertContains(resp, "does not check the email provider's current status")
        self.assertNotContains(resp, 'name="custom_domain_enabled"')
        self.assertNotContains(resp, "Email Service Active")
        self.assertNotContains(resp, "DNS verification records")
        # Ensure technical jargon and references to toSend or SMTP are removed from the settings UI
        content = resp.content.decode("utf-8")
        self.assertNotIn("toSend", content)
        self.assertNotIn("SMTP", content)
        self.assertNotIn("SPF/DKIM/DMARC", content)

    def test_forms_use_organization_sender_accounts(self):
        from applications.views.review import ApplicationEmailForm

        self.org_settings.data = {
            "email_settings": {
                "default_sender_account": "finance",
                "sender_accounts": [
                    {
                        "key": "finance",
                        "display_name": "GoS Finance",
                        "email": "finance@girlsofsteelrobotics.org",
                        "reply_to": "finance-reply@girlsofsteelrobotics.org",
                    }
                ],
            }
        }
        self.org_settings.save()

        program = Program.objects.create(name="FRC 2026", active=True)

        prog_form = ProgramEmailForm(program=program, organization=self.org)
        self.assertIn(
            "finance", [c[0] for c in prog_form.fields["from_account"].choices]
        )
        self.assertNotIn("DEFAULT", dict(prog_form.fields["from_account"].choices))
        self.assertEqual(prog_form.fields["from_account"].initial, "finance")

        balances_form = ProgramEmailBalancesForm(program=program, organization=self.org)
        self.assertIn(
            "finance", [c[0] for c in balances_form.fields["from_account"].choices]
        )
        self.assertNotIn("DEFAULT", dict(balances_form.fields["from_account"].choices))
        self.assertEqual(balances_form.fields["from_account"].initial, "finance")

        app_form = ApplicationEmailForm(organization=self.org)
        self.assertIn(
            "finance", [c[0] for c in app_form.fields["from_account"].choices]
        )
        self.assertNotIn("DEFAULT", dict(app_form.fields["from_account"].choices))
        self.assertEqual(app_form.fields["from_account"].initial, "finance")

    @override_settings(
        NOTIFICATION_FROM_EMAIL="momentum@example.test",
        DEFAULT_FROM_EMAIL="other@example.test",
    )
    def test_sender_preferences_and_momentum_identity(self):
        from applications.views.review import ApplicationEmailForm

        self.login_as_member(self.lead_user)
        self.org_settings.data = {
            "email_settings": {
                "notification_from_email": "org@example.test",
                "sender_accounts": [{"key": "team", "email": "team@example.test"}],
            }
        }
        self.org_settings.save()
        response = self.client.post(
            self.url,
            {
                "action": "update_sender_preferences",
                "default_sender_account": "MOMENTUM",
                "allow_momentum_sender": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.org_settings.refresh_from_db()
        config = self.org_settings.data["email_settings"]
        self.assertTrue(config["allow_momentum_sender"])
        self.assertEqual(config["default_sender_account"], "MOMENTUM")
        page = self.client.get(reverse("portal_settings"), {"tab": "email"})
        self.assertContains(page, 'value="MOMENTUM" selected')
        self.assertContains(page, "Allow Momentum sender (momentum@example.test)")

        for form in (
            ProgramEmailForm(organization=self.org),
            ProgramEmailBalancesForm(organization=self.org),
            ApplicationEmailForm(organization=self.org),
        ):
            field = form.fields["from_account"]
            self.assertEqual(field.initial, "MOMENTUM")
            self.assertIn("momentum@example.test", dict(field.choices)["MOMENTUM"])
            self.assertNotIn("DEFAULT", dict(field.choices))

        _, from_email, _ = get_sender_connection("MOMENTUM", organization=self.org)
        self.assertIn("momentum@example.test", from_email)
        self.assertNotIn("org@example.test", from_email)

    def test_sender_preferences_reject_unknown_or_disabled_default(self):
        self.login_as_member(self.lead_user)
        self.org_settings.data = {
            "email_settings": {
                "sender_accounts": [{"key": "team", "email": "team@example.test"}]
            }
        }
        self.org_settings.save()
        for sender in ("other-organization", "MOMENTUM"):
            with self.subTest(sender=sender):
                response = self.client.post(
                    self.url,
                    {
                        "action": "update_sender_preferences",
                        "default_sender_account": sender,
                    },
                    follow=True,
                )
                self.assertContains(response, "Choose an available sender identity")
                self.org_settings.refresh_from_db()
                self.assertNotIn(
                    "default_sender_account", self.org_settings.data["email_settings"]
                )

    def test_removing_default_identity_requires_a_new_selection(self):
        self.login_as_member(self.lead_user)
        self.org_settings.data = {
            "email_settings": {
                "default_sender_account": "team",
                "sender_accounts": [
                    {"key": "team", "email": "team@example.test"},
                    {"key": "other", "email": "other@example.test"},
                ],
            }
        }
        self.org_settings.save()
        self.client.post(self.url, {"action": "delete_sender_account", "key": "team"})
        self.org_settings.refresh_from_db()
        self.assertEqual(
            self.org_settings.data["email_settings"]["default_sender_account"], ""
        )
        field = ProgramEmailForm(organization=self.org).fields["from_account"]
        self.assertEqual(field.initial, "")
        self.assertIn("other", dict(field.choices))

    def test_disabling_momentum_cannot_leave_it_as_default(self):
        self.login_as_member(self.lead_user)
        self.org_settings.data = {
            "email_settings": {
                "allow_momentum_sender": True,
                "default_sender_account": "MOMENTUM",
                "sender_accounts": [{"key": "team", "email": "team@example.test"}],
            }
        }
        self.org_settings.save()
        response = self.client.post(
            self.url,
            {"action": "update_sender_preferences", "default_sender_account": "team"},
        )
        self.assertEqual(response.status_code, 302)
        self.org_settings.refresh_from_db()
        config = self.org_settings.data["email_settings"]
        self.assertFalse(config["allow_momentum_sender"])
        self.assertEqual(config["default_sender_account"], "team")
        self.assertNotIn(
            "MOMENTUM",
            dict(
                ProgramEmailForm(organization=self.org).fields["from_account"].choices
            ),
        )

    def test_sender_preferences_are_scoped_to_request_organization(self):
        other = Organization.objects.create(
            name="Other Team", slug="sender-pref-other", subdomain="sender-pref-other"
        )
        UserOrganizationMembership.objects.create(
            user=self.lead_user, organization=other, role="LeadMentor", is_active=True
        )
        other_settings = OrganizationSettings.objects.create(
            organization=other,
            data={
                "email_settings": {
                    "sender_accounts": [{"key": "other", "email": "other@example.test"}]
                }
            },
        )
        self.org_settings.data = {
            "email_settings": {
                "sender_accounts": [{"key": "team", "email": "team@example.test"}]
            }
        }
        self.org_settings.save()
        self.login_as_member(self.lead_user, other, "sender-pref-other.localhost")
        self.client.post(
            self.url,
            {
                "action": "update_sender_preferences",
                "default_sender_account": "other",
                "allow_momentum_sender": "on",
            },
            HTTP_HOST="sender-pref-other.localhost",
        )
        other_settings.refresh_from_db()
        self.org_settings.refresh_from_db()
        self.assertEqual(
            other_settings.data["email_settings"]["default_sender_account"], "other"
        )
        self.assertTrue(other_settings.data["email_settings"]["allow_momentum_sender"])
        self.assertNotIn(
            "default_sender_account", self.org_settings.data["email_settings"]
        )
        self.assertNotIn(
            "allow_momentum_sender", self.org_settings.data["email_settings"]
        )

    def test_non_lead_cannot_update_sender_preferences(self):
        self.login_as_member(self.mentor_user)
        response = self.client.post(
            self.url,
            {
                "action": "update_sender_preferences",
                "allow_momentum_sender": "on",
            },
        )
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        self.org_settings.refresh_from_db()
        self.assertFalse(
            self.org_settings.data.get("email_settings", {}).get(
                "allow_momentum_sender"
            )
        )

    def test_add_sender_account_missing_fields_rejected(self):
        self.login_as_member(self.lead_user)
        resp = self.client.post(
            self.url,
            {
                "action": "add_sender_account",
                "key": "",
                "email": "",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.org_settings.refresh_from_db()
        accounts = self.org_settings.data.get("email_settings", {}).get(
            "sender_accounts", []
        )
        self.assertEqual(len(accounts), 0)
