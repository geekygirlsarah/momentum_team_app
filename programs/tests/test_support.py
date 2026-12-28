from datetime import datetime, timedelta
from datetime import timezone as datetime_timezone
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.management.commands.cleanup_support_tickets import retention_cutoff
from programs.models import Adult, Student, SupportMessage, SupportTicket


@override_settings(
    ALLOWED_HOSTS=["*"],
    MOMENTUM_ROOT_DOMAIN="momentumteam.app",
    SITE_URL="https://momentumteam.app",
)
class SupportWorkflowTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.org = Organization.objects.create(
            name="Alpha", slug="alpha", subdomain="alpha"
        )
        self.other = Organization.objects.create(
            name="Beta", slug="beta", subdomain="beta"
        )
        self.requester = User.objects.create_user(
            username="requester", email="requester@example.test"
        )
        self.member = User.objects.create_user(
            username="other-member", email="member@example.test"
        )
        self.lead = User.objects.create_user(username="lead", email="lead@example.test")
        self.other_lead = User.objects.create_user(
            username="other-lead", email="other-lead@example.test"
        )
        self.admin = User.objects.create_superuser(
            username="platform", email="platform@example.test"
        )
        for user, org, role in (
            (self.requester, self.org, "Student"),
            (self.member, self.org, "Parent"),
            (self.lead, self.org, "LeadMentor"),
            (self.other_lead, self.other, "LeadMentor"),
        ):
            UserOrganizationMembership.objects.create(
                user=user, organization=org, role=role, is_active=True
            )
        self.host = "alpha.momentumteam.app"
        self.other_host = "beta.momentumteam.app"
        self.root = "momentumteam.app"

    def _login_as(
        self, user, organization=None, host=None, platform=False, client=None
    ):
        client = client or self.client
        if platform:
            scoped_login(client, user, platform=True, host=self.root)
            return
        organization = organization or self.org
        organization_settings = dict(organization.settings or {})
        organization_settings.update(
            org_account_enabled=True, org_email_domain="example.test"
        )
        organization.settings = organization_settings
        organization.save(update_fields=["settings"])
        scoped_login(
            client,
            user,
            organization=organization,
            host=host or self.host,
            login_email=user.email,
        )

    def add_requester_student_contact(self, email="requester-contact@example.test"):
        return Student.objects.create(
            organization=self.org,
            user=self.requester,
            legal_first_name="Request",
            last_name="User",
            personal_email=email,
        )

    def ticket(self, ticket_type=SupportTicket.TEAM, **kwargs):
        defaults = {
            "organization": self.org,
            "created_by": self.requester,
            "ticket_type": ticket_type,
        }
        defaults.update(kwargs)
        ticket = SupportTicket.objects.create(**defaults)
        SupportMessage.objects.create(
            ticket=ticket,
            author=self.requester,
            sender_type=SupportMessage.REQUESTER,
            body="Initial question",
        )
        return ticket

    def assert_missing(self, response):
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)

    def test_submit_team_and_portal_request_and_show_history(self):
        self._login_as(self.requester, host=self.host)
        for ticket_type in (SupportTicket.TEAM, SupportTicket.PORTAL):
            response = self.client.post(
                reverse("support_ticket_create"),
                {"ticket_type": ticket_type, "question": "How do I do this?"},
                HTTP_HOST=self.host,
            )
            ticket = SupportTicket.objects.get(ticket_type=ticket_type)
            self.assertRedirects(
                response,
                reverse("support_ticket_detail", args=[ticket.pk]),
                fetch_redirect_response=False,
            )
            self.assertEqual(ticket.organization, self.org)
            self.assertEqual(ticket.created_by, self.requester)
            self.assertEqual(ticket.messages.get().body, "How do I do this?")
        response = self.client.get(reverse("support_home"), HTTP_HOST=self.host)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["tickets"]), 2)
        self.assertContains(response, "Need help?")

    def test_portal_address_support_link_opens_help_pane(self):
        self._login_as(self.lead, host=self.host)
        response = self.client.get(
            reverse("portal_settings"), {"tab": "portal_address"}, HTTP_HOST=self.host
        )

        self.assertContains(
            response,
            f'id="portalAddressSupport" href="{reverse("support_ticket_create")}" '
            'data-bs-toggle="offcanvas" data-bs-target="#helpPane"',
        )
        self.assertContains(response, 'id="helpTicketType"')
        self.assertContains(response, 'value="portal"')
        self.assertContains(response, "js/portal_address_support.js")

    def test_submission_validation(self):
        self._login_as(self.requester, host=self.host)
        for data in (
            {"ticket_type": "team", "question": "   "},
            {"ticket_type": "wrong", "question": "Question"},
            {"ticket_type": "portal", "question": "x" * 5001},
        ):
            response = self.client.post(
                reverse("support_ticket_create"), data, HTTP_HOST=self.host
            )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["form"].errors)
        self.assertFalse(SupportTicket.objects.exists())

    def test_reply_close_and_requester_reopens(self):
        ticket = self.ticket()
        self._login_as(self.lead, host=self.host)
        team_url = reverse("support_team_ticket", args=[ticket.pk])
        response = self.client.post(
            team_url, {"message": "We can help."}, HTTP_HOST=self.host
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ticket.messages.last().sender_type, SupportMessage.SUPPORT)
        self.client.post(team_url, {"action": "close"}, HTTP_HOST=self.host)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, SupportTicket.CLOSED)
        self.assertIsNotNone(ticket.closed_at)
        response = self.client.post(
            team_url, {"message": "Too late"}, HTTP_HOST=self.host
        )
        self.assertContains(response, "closed and cannot be replied to")
        self.assertEqual(ticket.messages.count(), 2)
        self._login_as(self.requester, host=self.host)
        requester_url = reverse("support_ticket_detail", args=[ticket.pk])
        response = self.client.post(
            requester_url, {"message": "One more question"}, HTTP_HOST=self.host
        )
        self.assertEqual(response.status_code, 302)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, SupportTicket.OPEN)
        self.assertIsNone(ticket.closed_at)
        self.assertEqual(ticket.messages.last().sender_type, SupportMessage.REQUESTER)
        self.client.post(requester_url, {"action": "close"}, HTTP_HOST=self.host)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, SupportTicket.CLOSED)

    def test_support_replies_email_profile_contact_with_tenant_request_link(self):
        self.add_requester_student_contact()
        self.requester.email = "login-address@example.test"
        self.requester.save(update_fields=["email"])
        self._login_as(self.lead, host=self.host)
        team_ticket = self.ticket(SupportTicket.TEAM)
        portal_ticket = self.ticket(SupportTicket.PORTAL)
        dispatch_path = "programs.utils.notice_email.send_messages_in_background"

        with patch(dispatch_path) as dispatch:
            team_url = reverse("support_team_ticket", args=[team_ticket.pk])
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                response = self.client.post(
                    team_url,
                    {"message": "Internal diagnosis from the team"},
                    HTTP_HOST=self.host,
                )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(len(callbacks), 1)

            self._login_as(self.admin, platform=True)
            portal_url = reverse(
                "platform_admin:support_ticket", args=[portal_ticket.pk]
            )
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                response = self.client.post(
                    portal_url,
                    {"message": "Internal diagnosis from the portal team"},
                    HTTP_HOST=self.root,
                )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(len(callbacks), 1)

        self.assertEqual(dispatch.call_count, 2)
        for call, ticket in zip(dispatch.call_args_list, (team_ticket, portal_ticket)):
            email = call.args[0][0]
            self.assertEqual(email.to, ["requester-contact@example.test"])
            self.assertIn("reply", email.subject.lower())
            self.assertNotIn("Internal diagnosis", email.body)
            self.assertNotIn("Initial question", email.body)
            self.assertNotIn("Internal diagnosis", email.alternatives[0][0])
            self.assertNotIn("Initial question", email.alternatives[0][0])
            self.assertIn(
                f"https://alpha.momentumteam.app{reverse('support_ticket_detail', args=[ticket.pk])}",
                email.alternatives[0][0],
            )

    def test_requester_replies_invalid_replies_and_closures_do_not_send_email(self):
        ticket = self.ticket()
        dispatch_path = "programs.utils.notice_email.send_messages_in_background"
        with patch(dispatch_path) as dispatch:
            self._login_as(self.lead, host=self.host)
            team_url = reverse("support_team_ticket", args=[ticket.pk])
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                self.client.post(team_url, {"action": "close"}, HTTP_HOST=self.host)
            self.assertEqual(callbacks, [])

            ticket.status = SupportTicket.OPEN
            ticket.closed_at = None
            ticket.save(update_fields=["status", "closed_at"])
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                response = self.client.post(
                    team_url, {"message": "   "}, HTTP_HOST=self.host
                )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(callbacks, [])

            self._login_as(self.requester, host=self.host)
            requester_url = reverse("support_ticket_detail", args=[ticket.pk])
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                response = self.client.post(
                    requester_url,
                    {"message": "A requester follow-up"},
                    HTTP_HOST=self.host,
                )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(callbacks, [])
        dispatch.assert_not_called()

    def test_notification_skips_missing_invalid_and_foreign_profile_contacts(self):
        from programs.utils.support_email import send_support_reply_notice

        ticket = self.ticket()
        with patch("programs.utils.support_email.send_notice_email") as send_email:
            send_support_reply_notice(ticket.pk, self.org.pk)
            send_email.assert_not_called()

            invalid_profile = self.add_requester_student_contact("not-an-email")
            send_support_reply_notice(ticket.pk, self.org.pk)
            send_email.assert_not_called()

            invalid_profile.personal_email = "requester-contact@example.test"
            invalid_profile.save(update_fields=["personal_email"])
            Adult.objects.create(
                organization=self.org,
                user=self.requester,
                legal_first_name="Request",
                last_name="User",
                personal_email="adult-contact@example.test",
            )
            send_support_reply_notice(ticket.pk, self.org.pk)
            send_email.assert_not_called()

            User = get_user_model()
            foreign_requester = User.objects.create_user(
                username="foreign-profile-requester",
                email="login-address@example.test",
            )
            UserOrganizationMembership.objects.create(
                user=foreign_requester, organization=self.org, role="Student"
            )
            Student.objects.create(
                organization=self.other,
                user=foreign_requester,
                legal_first_name="Foreign",
                last_name="Profile",
                personal_email="foreign-contact@example.test",
            )
            foreign_ticket = self.ticket(created_by=foreign_requester)
            send_support_reply_notice(foreign_ticket.pk, self.org.pk)
            send_email.assert_not_called()

        self.assertEqual(invalid_profile.organization, self.org)

    def test_notification_rechecks_membership_before_sending(self):
        self.add_requester_student_contact()
        ticket = self.ticket()
        self._login_as(self.lead, host=self.host)
        dispatch_path = "programs.utils.notice_email.send_messages_in_background"
        with patch(dispatch_path) as dispatch:
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                response = self.client.post(
                    reverse("support_team_ticket", args=[ticket.pk]),
                    {"message": "Reply"},
                    HTTP_HOST=self.host,
                )
                UserOrganizationMembership.objects.filter(
                    user=self.requester, organization=self.org
                ).update(is_active=False)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(len(callbacks), 1)
        dispatch.assert_not_called()

    def test_notification_is_not_sent_when_reply_transaction_rolls_back(self):
        self.add_requester_student_contact()
        ticket = self.ticket()
        self._login_as(self.lead, host=self.host)
        dispatch_path = "programs.utils.notice_email.send_messages_in_background"
        with patch(dispatch_path) as dispatch:
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                with self.assertRaises(RuntimeError):
                    with transaction.atomic():
                        self.client.post(
                            reverse("support_team_ticket", args=[ticket.pk]),
                            {"message": "Rolled back reply"},
                            HTTP_HOST=self.host,
                        )
                        raise RuntimeError("rollback")
            self.assertEqual(callbacks, [])
        dispatch.assert_not_called()
        self.assertEqual(ticket.messages.count(), 1)

    def test_email_delivery_failure_does_not_undo_saved_reply(self):
        self.add_requester_student_contact()
        ticket = self.ticket()
        self._login_as(self.lead, host=self.host)
        with patch(
            "programs.utils.support_email.send_notice_email",
            side_effect=RuntimeError("private delivery diagnostic"),
        ):
            with self.assertLogs("programs.utils.support_email", level="ERROR") as logs:
                with self.captureOnCommitCallbacks(execute=True) as callbacks:
                    response = self.client.post(
                        reverse("support_team_ticket", args=[ticket.pk]),
                        {"message": "The saved reply"},
                        HTTP_HOST=self.host,
                    )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(len(callbacks), 1)
        self.assertEqual(ticket.messages.count(), 2)
        self.assertNotIn("private delivery diagnostic", " ".join(logs.output))
        self.assertIn("RuntimeError", " ".join(logs.output))

    def test_missing_canonical_portal_url_uses_generic_login_instructions(self):
        from programs.utils.support_email import send_support_reply_notice

        self.add_requester_student_contact()
        ticket = self.ticket()
        dispatch_path = "programs.utils.notice_email.send_messages_in_background"
        with (
            patch("programs.utils.support_email.get_organization_url", return_value=""),
            patch(dispatch_path) as dispatch,
        ):
            send_support_reply_notice(ticket.pk, self.org.pk)

        email = dispatch.call_args.args[0][0]
        self.assertIn("sign in", email.body.lower())
        self.assertNotIn("/programs/support/tickets/", email.body)
        self.assertNotIn("/programs/support/tickets/", email.alternatives[0][0])

    def test_requester_and_tenant_isolation(self):
        ticket = self.ticket()
        support_reply = SupportMessage.objects.create(
            ticket=ticket,
            sender_type=SupportMessage.SUPPORT,
            body="A private reply",
        )
        detail = reverse("support_ticket_detail", args=[ticket.pk])
        self._login_as(self.member, host=self.host)
        self.assert_missing(self.client.get(detail, HTTP_HOST=self.host))
        self.assertIsNone(support_reply.requester_read_at)
        self.assert_missing(
            self.client.post(detail, {"message": "No"}, HTTP_HOST=self.host)
        )
        self._login_as(self.other_lead, self.other, self.other_host)
        team_url = reverse("support_team_ticket", args=[ticket.pk])
        self.assert_missing(self.client.get(team_url, HTTP_HOST=self.other_host))
        self.assert_missing(
            self.client.post(team_url, {"action": "close"}, HTTP_HOST=self.other_host)
        )
        self.assert_missing(self.client.get(detail, HTTP_HOST=self.other_host))
        self.assertIsNone(support_reply.requester_read_at)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, SupportTicket.OPEN)
        self.assertEqual(ticket.messages.count(), 2)

    def test_team_queue_requires_active_local_lead_membership_even_for_superuser(self):
        ticket = self.ticket()
        queue = reverse("support_team_queue")
        self._login_as(self.member, host=self.host)
        self.assertEqual(self.client.get(queue, HTTP_HOST=self.host).status_code, 403)
        self._login_as(self.admin, platform=True)
        self.assertEqual(self.client.get(queue, HTTP_HOST=self.host).status_code, 403)
        self._login_as(self.lead, host=self.host)
        response = self.client.get(queue, HTTP_HOST=self.host)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"Request #{ticket.pk}")
        UserOrganizationMembership.objects.filter(
            user=self.lead, organization=self.org
        ).update(is_active=False)
        self.assertEqual(self.client.get(queue, HTTP_HOST=self.host).status_code, 403)

    def test_platform_queue_host_guard_and_separation(self):
        team_ticket = self.ticket()
        portal_ticket = self.ticket(SupportTicket.PORTAL)
        queue = reverse("platform_admin:support_queue")
        detail = reverse("platform_admin:support_ticket", args=[portal_ticket.pk])
        self._login_as(self.lead, host=self.host)
        self.assertEqual(self.client.get(queue, HTTP_HOST=self.root).status_code, 403)
        self._login_as(self.admin, platform=True)
        self.assertEqual(self.client.get(queue, HTTP_HOST=self.host).status_code, 403)
        response = self.client.get(queue, HTTP_HOST=self.root)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"Request #{portal_ticket.pk}")
        self.assertNotContains(response, f"Request #{team_ticket.pk}")
        self.assert_missing(
            self.client.get(
                reverse("platform_admin:support_ticket", args=[team_ticket.pk]),
                HTTP_HOST=self.root,
            )
        )
        self.assertEqual(
            self.client.post(
                detail, {"message": "Fixed!"}, HTTP_HOST=self.root
            ).status_code,
            302,
        )
        self.assertEqual(
            portal_ticket.messages.last().sender_type, SupportMessage.SUPPORT
        )
        self._login_as(self.lead, host=self.host)
        self.assert_missing(
            self.client.get(
                reverse("support_team_ticket", args=[portal_ticket.pk]),
                HTTP_HOST=self.host,
            )
        )

    def test_badges_show_only_open_items_in_authorized_queue(self):
        self.ticket()
        self.ticket(SupportTicket.PORTAL)
        self.ticket(organization=self.other)
        self.ticket(status=SupportTicket.CLOSED, closed_at=timezone.now())
        self._login_as(self.lead, host=self.host)
        response = self.client.get(reverse("support_team_queue"), HTTP_HOST=self.host)
        self.assertEqual(response.context["support_queue_count"], 1)
        self.assertEqual(response.context["support_team_queue_count"], 1)
        self.assertContains(response, 'aria-label="Help, 1 open requests"')
        self.assertRegex(
            response.content.decode(),
            r"Team support queue\s*<span[^>]*>1</span>",
        )
        self._login_as(self.admin, platform=True)
        response = self.client.get(
            reverse("platform_admin:support_queue"), HTTP_HOST=self.root
        )
        self.assertEqual(response.context["support_queue_count"], 1)
        self.assertEqual(response.context["support_portal_queue_count"], 1)
        self.assertRegex(
            response.content.decode(),
            r"Portal support queue\s*<span[^>]*>1</span>",
        )
        self._login_as(self.member, host=self.host)
        response = self.client.get(reverse("support_home"), HTTP_HOST=self.host)
        self.assertEqual(response.context["support_queue_count"], 0)
        self.assertEqual(response.context["support_my_queue_count"], 0)
        self.assertNotContains(response, "Team support queue")
        self.assertNotRegex(
            response.content.decode(), r"View my help requests\s*<span[^>]*>"
        )

    def test_my_open_request_badge_is_scoped_to_requester_and_organization(self):
        self.ticket()
        self.ticket(SupportTicket.PORTAL)
        self.ticket(created_by=self.member)
        self.ticket(organization=self.other)
        self.ticket(status=SupportTicket.CLOSED, closed_at=timezone.now())

        self._login_as(self.requester, host=self.host)
        response = self.client.get(reverse("support_home"), HTTP_HOST=self.host)

        self.assertEqual(response.context["support_my_queue_count"], 2)
        self.assertRegex(
            response.content.decode(),
            r"View my help requests\s*<span[^>]*>2</span>",
        )

    def test_closed_support_replies_notify_requester_until_each_ticket_is_viewed(self):
        team_ticket = self.ticket()
        portal_ticket = self.ticket(SupportTicket.PORTAL)
        other_requester_ticket = self.ticket(created_by=self.member)
        foreign_ticket = self.ticket(organization=self.other)

        self._login_as(self.lead, host=self.host)
        team_url = reverse("support_team_ticket", args=[team_ticket.pk])
        self.client.post(team_url, {"message": "Team reply one"}, HTTP_HOST=self.host)
        self.client.post(team_url, {"message": "Team reply two"}, HTTP_HOST=self.host)
        self.client.post(team_url, {"action": "close"}, HTTP_HOST=self.host)

        self._login_as(self.admin, platform=True)
        portal_url = reverse("platform_admin:support_ticket", args=[portal_ticket.pk])
        self.client.post(portal_url, {"message": "Portal reply"}, HTTP_HOST=self.root)
        self.client.post(portal_url, {"action": "close"}, HTTP_HOST=self.root)

        for ticket in (other_requester_ticket, foreign_ticket):
            SupportMessage.objects.create(
                ticket=ticket,
                sender_type=SupportMessage.SUPPORT,
                body="A reply the requester must not see counted",
            )

        self._login_as(self.requester, host=self.host)
        home_url = reverse("support_home")
        response = self.client.get(home_url, HTTP_HOST=self.host)
        self.assertEqual(response.context["support_unread_ticket_count"], 2)
        self.assertEqual(response.context["support_my_queue_count"], 0)
        self.assertContains(response, 'aria-label="2 requests with unread replies"')
        self.assertContains(
            response, 'aria-label="Help, 2 tickets with unread replies"'
        )
        self.assertEqual(response.content.decode().count('aria-label="New reply"'), 2)
        self.assertContains(response, f"Request #{team_ticket.pk}")
        self.assertContains(response, f"Request #{portal_ticket.pk}")
        self.assertNotContains(response, f"Request #{other_requester_ticket.pk}")
        self.assertNotContains(response, f"Request #{foreign_ticket.pk}")

        requester_url = reverse("support_ticket_detail", args=[team_ticket.pk])
        response = self.client.get(requester_url, HTTP_HOST=self.host)
        self.assertEqual(response.context["support_unread_ticket_count"], 1)
        response = self.client.get(home_url, HTTP_HOST=self.host)
        self.assertEqual(response.content.decode().count('aria-label="New reply"'), 1)
        team_replies = team_ticket.messages.filter(sender_type=SupportMessage.SUPPORT)
        self.assertEqual(team_replies.count(), 2)
        self.assertTrue(all(message.requester_read_at for message in team_replies))
        self.assertTrue(
            portal_ticket.messages.filter(
                sender_type=SupportMessage.SUPPORT,
                requester_read_at__isnull=True,
            ).exists()
        )

        self.client.post(
            requester_url,
            {"message": "Please reopen this request"},
            HTTP_HOST=self.host,
        )
        self._login_as(self.lead, host=self.host)
        self.client.post(
            team_url, {"message": "A later team reply"}, HTTP_HOST=self.host
        )
        self.client.get(team_url, HTTP_HOST=self.host)
        self.assertTrue(
            team_ticket.messages.filter(
                sender_type=SupportMessage.SUPPORT,
                requester_read_at__isnull=True,
            ).exists()
        )

        self._login_as(self.requester, host=self.host)
        response = self.client.get(home_url, HTTP_HOST=self.host)
        self.assertEqual(response.context["support_unread_ticket_count"], 2)
        self.client.get(
            reverse("support_ticket_detail", args=[portal_ticket.pk]),
            HTTP_HOST=self.host,
        )
        response = self.client.get(home_url, HTTP_HOST=self.host)
        self.assertEqual(response.context["support_unread_ticket_count"], 1)

    def test_escaped_message_and_invalid_reply(self):
        ticket = self.ticket()
        SupportMessage.objects.create(
            ticket=ticket,
            sender_type=SupportMessage.SUPPORT,
            body="<script>alert(1)</script>",
        )
        self._login_as(self.requester, host=self.host)
        url = reverse("support_ticket_detail", args=[ticket.pk])
        response = self.client.get(url, HTTP_HOST=self.host)
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertNotContains(response, "<script>alert(1)</script>")
        response = self.client.post(url, {"message": " "}, HTTP_HOST=self.host)
        self.assertContains(response, "This field is required.")
        self.assertEqual(ticket.messages.count(), 2)

    def test_inactive_members_cannot_submit_or_read(self):
        ticket = self.ticket()
        self._login_as(self.requester, host=self.host)
        UserOrganizationMembership.objects.filter(
            user=self.requester, organization=self.org
        ).update(is_active=False)
        self.assertEqual(
            self.client.post(
                reverse("support_ticket_create"),
                {"ticket_type": "team", "question": "Hi"},
                HTTP_HOST=self.host,
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(
                reverse("support_ticket_detail", args=[ticket.pk]), HTTP_HOST=self.host
            ).status_code,
            403,
        )

    def test_create_reply_and_close_require_csrf(self):
        ticket = self.ticket()
        client = Client(enforce_csrf_checks=True)
        self._login_as(self.requester, host=self.host, client=client)
        create = reverse("support_ticket_create")
        detail = reverse("support_ticket_detail", args=[ticket.pk])
        response = client.post(
            create, {"ticket_type": "team", "question": "Hi"}, HTTP_HOST=self.host
        )
        self.assertEqual(response.status_code, 403)
        for data in ({"message": "Reply"}, {"action": "close"}):
            response = client.post(detail, data, HTTP_HOST=self.host)
            self.assertEqual(response.status_code, 403)
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, SupportTicket.OPEN)
        self.assertEqual(ticket.messages.count(), 1)

    def test_closed_filter_preview_and_requester_name(self):
        open_ticket = self.ticket()
        closed_ticket = self.ticket(
            status=SupportTicket.CLOSED, closed_at=timezone.now()
        )
        self._login_as(self.lead, host=self.host)
        response = self.client.get(
            reverse("support_team_queue"), {"status": "closed"}, HTTP_HOST=self.host
        )
        self.assertContains(response, f"Request #{closed_ticket.pk}")
        self.assertContains(response, "Initial question")
        self.assertNotContains(response, f"Request #{open_ticket.pk}")
        response = self.client.get(
            reverse("support_team_ticket", args=[open_ticket.pk]), HTTP_HOST=self.host
        )
        self.assertContains(response, "Requested by: requester")


class SupportRetentionTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Retention", slug="retention")
        self.user = get_user_model().objects.create_user(username="retention")
        self.now = datetime(2026, 12, 17, 12, tzinfo=datetime_timezone.utc)
        self.cutoff = retention_cutoff(self.now)

    def make_ticket(self, status, closed_at):
        ticket = SupportTicket.objects.create(
            organization=self.org,
            created_by=self.user,
            ticket_type=SupportTicket.TEAM,
            status=status,
            closed_at=closed_at,
        )
        SupportMessage.objects.create(
            ticket=ticket, sender_type=SupportMessage.REQUESTER, body="Question"
        )
        return ticket

    def test_dry_run_and_execute_at_exact_cutoff(self):
        old = self.make_ticket(SupportTicket.CLOSED, self.cutoff - timedelta(seconds=1))
        exact = self.make_ticket(SupportTicket.CLOSED, self.cutoff)
        recent = self.make_ticket(
            SupportTicket.CLOSED, self.cutoff + timedelta(seconds=1)
        )
        open_ticket = self.make_ticket(SupportTicket.OPEN, None)
        output = StringIO()
        with patch(
            "programs.management.commands.cleanup_support_tickets.timezone.now",
            return_value=self.now,
        ):
            call_command("cleanup_support_tickets", "--dry-run", stdout=output)
            self.assertIn("2 closed support request(s)", output.getvalue())
            self.assertEqual(SupportTicket.objects.count(), 4)
            call_command("cleanup_support_tickets", "--execute", stdout=StringIO())
        self.assertFalse(
            SupportTicket.objects.filter(pk__in=[old.pk, exact.pk]).exists()
        )
        self.assertTrue(SupportTicket.objects.filter(pk=recent.pk).exists())
        self.assertTrue(SupportTicket.objects.filter(pk=open_ticket.pk).exists())
        self.assertEqual(SupportMessage.objects.count(), 2)

    def test_leap_day_cutoff(self):
        leap_day = datetime(2028, 2, 29, 12, tzinfo=datetime_timezone.utc)
        self.assertEqual(
            retention_cutoff(leap_day),
            datetime(2027, 2, 28, 12, tzinfo=datetime_timezone.utc),
        )
