import datetime

from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core import mail
from django.test import RequestFactory, TestCase
from django.urls import reverse

from GoSAdminPortal.tests.scoped_auth import scoped_login
from organizations.models import Organization, UserOrganizationMembership
from programs.action_item_utils import visible_action_items_for_user
from programs.models import (
    ActionItem,
    ActionItemCompletion,
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Group,
    Program,
    Student,
    Team,
)
from programs.views.action_items import (
    ActionItemCompleteView,
    ActionItemCreateView,
    ActionItemDeleteView,
    ActionItemUncompleteView,
    ActionItemUpdateView,
)
from programs.views.notifications import NotificationListView


def _scoped_login(client, user, organization):
    if not user.email:
        user.email = f"{user.username}@example.com"
        user.save(update_fields=["email"])
    organization_settings = dict(organization.settings or {})
    organization_settings.update(
        org_account_enabled=True, org_email_domain="example.com"
    )
    organization.settings = organization_settings
    organization.save(update_fields=["settings"])
    scoped_login(
        client,
        user,
        organization=organization,
        host=f"{organization.slug}.localhost",
        login_email=user.email,
    )


class ActionItemViewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.organization = Organization.objects.create(
            name="Robotics One", slug="robotics-one"
        )
        self.other_organization = Organization.objects.create(
            name="Robotics Two", slug="robotics-two"
        )
        self.lead = User.objects.create_user(username="lead", email="lead@example.com")
        self.mentor = User.objects.create_user(
            username="mentor", email="mentor@example.com"
        )
        self.student = User.objects.create_user(username="student")
        self.parent = User.objects.create_user(username="parent")
        self.alumni = User.objects.create_user(username="alumni")
        self.other_lead = User.objects.create_user(username="other-lead")
        UserOrganizationMembership.objects.create(
            user=self.lead, organization=self.organization, role="LeadMentor"
        )
        UserOrganizationMembership.objects.create(
            user=self.mentor, organization=self.organization, role="Mentor"
        )
        UserOrganizationMembership.objects.create(
            user=self.student, organization=self.organization, role="Student"
        )
        UserOrganizationMembership.objects.create(
            user=self.parent, organization=self.organization, role="Parent"
        )
        UserOrganizationMembership.objects.create(
            user=self.alumni, organization=self.organization, role="Alumni"
        )
        UserOrganizationMembership.objects.create(
            user=self.other_lead,
            organization=self.other_organization,
            role="LeadMentor",
        )
        self.mentor_profile = Adult.objects.create(
            organization=self.organization,
            user=self.mentor,
            legal_first_name="Mentor",
            last_name="Example",
            personal_email="mentor-contact@example.com",
        )
        self.program = Program.objects.create(
            organization=self.organization, name="Season"
        )
        self.team = Team.objects.create(
            organization=self.organization, team_type="FRC", number=1
        )
        self.group = Group.objects.create(
            organization=self.organization, name="Outreach", program=self.program
        )
        mail.outbox = []

    def make_request(self, path, user, organization, data=None, method="get"):
        factory = RequestFactory()
        request = getattr(factory, method)(path, data or {})
        request.user = user
        request.organization = organization
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    def valid_post_data(self, **overrides):
        data = {
            "title": "Register for FIRST",
            "description": "Please register your FIRST account.",
            "target_role": "student",
            "target_team": "",
            "target_group": "",
            "due_date": "",
            "send_email": "",
        }
        data.update(overrides)
        return data

    def make_action_item(self, **kwargs):
        defaults = {
            "organization": self.organization,
            "title": "Register for FIRST",
            "description": "Please register your FIRST account.",
            "target_role": "student",
        }
        defaults.update(kwargs)
        return ActionItem.objects.create(**defaults)

    def test_inbox_action_item_navigation_respects_roles(self):
        for user, can_create, can_manage in (
            (self.student, True, False),
            (self.mentor, True, True),
            (self.lead, True, True),
            (self.parent, False, False),
            (self.alumni, False, False),
        ):
            with self.subTest(user=user.username):
                _scoped_login(self.client, user, self.organization)
                response = self.client.get(
                    reverse("notification_list"),
                    HTTP_HOST=f"{self.organization.slug}.localhost",
                )
                self.assertEqual(response.status_code, 200)
                for url, expected in (
                    (reverse("action_item_create"), can_create),
                    (reverse("action_item_management"), can_manage),
                ):
                    if expected:
                        self.assertContains(response, f'href="{url}"')
                    else:
                        self.assertNotContains(response, f'href="{url}"')

    def test_inbox_action_item_renders_sanitized_rich_description(self):
        self.make_action_item(
            target_role="mentor",
            description=(
                "<p><strong>Register now</strong></p>"
                '<p><em>Before Friday</em> <img src=x onerror="run()"></p>'
                "<script>run()</script>"
            ),
            description_is_html=True,
        )
        _scoped_login(self.client, self.mentor, self.organization)

        response = self.client.get(
            reverse("notification_list"),
            HTTP_HOST=f"{self.organization.slug}.localhost",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<strong>Register now</strong>", html=True)
        self.assertContains(response, "<em>Before Friday</em>", html=True)
        self.assertNotContains(response, "<script>run()</script>")
        self.assertNotContains(response, "onerror")

    # -- Create --------------------------------------------------------

    def test_student_mentor_and_lead_mentor_can_create(self):
        for user in (self.student, self.mentor, self.lead):
            with self.subTest(user=user.username):
                request = self.make_request(
                    "/programs/action-items/new/",
                    user,
                    self.organization,
                    self.valid_post_data(title=f"Task for {user.username}"),
                    method="post",
                )
                response = ActionItemCreateView.as_view()(request)
                self.assertEqual(response.status_code, 302)
                self.assertTrue(
                    ActionItem.objects.filter(
                        title=f"Task for {user.username}"
                    ).exists()
                )

    def test_parent_and_alumni_cannot_create(self):
        for user in (self.parent, self.alumni):
            with self.subTest(user=user.username):
                request = self.make_request(
                    "/programs/action-items/new/",
                    user,
                    self.organization,
                    self.valid_post_data(),
                    method="post",
                )
                response = ActionItemCreateView.as_view()(request)
                self.assertEqual(response.status_code, 302)
        self.assertFalse(ActionItem.objects.exists())

    def test_create_without_organization_is_not_found(self):
        request = self.make_request(
            "/programs/action-items/new/",
            self.lead,
            None,
            self.valid_post_data(),
            method="post",
        )
        from django.http import Http404

        with self.assertRaises(Http404):
            ActionItemCreateView.as_view()(request)
        self.assertFalse(ActionItem.objects.exists())

    def test_create_sends_email_only_when_checked(self):
        request = self.make_request(
            "/programs/action-items/new/",
            self.lead,
            self.organization,
            self.valid_post_data(target_role="mentor", send_email="on"),
            method="post",
        )
        response = ActionItemCreateView.as_view()(request)

        self.assertEqual(response.status_code, 302)
        action_item = ActionItem.objects.get()
        self.assertIsNotNone(action_item.email_sent_at)
        self.assertEqual(
            [message.to for message in mail.outbox], [["mentor-contact@example.com"]]
        )

    def test_create_without_contact_does_not_send_or_stamp_notice(self):
        self.mentor_profile.personal_email = ""
        self.mentor_profile.org_email = ""
        self.mentor_profile.save()
        request = self.make_request(
            "/programs/action-items/new/",
            self.lead,
            self.organization,
            self.valid_post_data(target_role="mentor", send_email="on"),
            method="post",
        )
        with self.assertLogs("programs.action_item_utils", level="WARNING"):
            response = ActionItemCreateView.as_view()(request)
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(ActionItem.objects.get().email_sent_at)
        self.assertEqual(len(mail.outbox), 0)

    def test_create_does_not_send_email_when_unchecked(self):
        request = self.make_request(
            "/programs/action-items/new/",
            self.lead,
            self.organization,
            self.valid_post_data(),
            method="post",
        )
        response = ActionItemCreateView.as_view()(request)

        self.assertEqual(response.status_code, 302)
        action_item = ActionItem.objects.get()
        self.assertIsNone(action_item.email_sent_at)
        self.assertEqual(len(mail.outbox), 0)

    def test_create_scopes_team_and_group_to_request_organization(self):
        foreign_program = Program.objects.create(
            organization=self.other_organization, name="Other Season"
        )
        foreign_team = Team.objects.create(
            organization=self.other_organization, team_type="FRC", number=5
        )
        request = self.make_request(
            "/programs/action-items/new/",
            self.lead,
            self.organization,
            self.valid_post_data(
                target_role="student", target_team=str(foreign_team.pk)
            ),
            method="post",
        )
        response = ActionItemCreateView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(ActionItem.objects.exists())
        self.assertIsNotNone(foreign_program)

    def test_create_rejects_team_and_group_together(self):
        request = self.make_request(
            "/programs/action-items/new/",
            self.lead,
            self.organization,
            self.valid_post_data(
                target_team=str(self.team.pk), target_group=str(self.group.pk)
            ),
            method="post",
        )
        response = ActionItemCreateView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(ActionItem.objects.exists())

    def test_create_rejects_team_for_mentor_role(self):
        request = self.make_request(
            "/programs/action-items/new/",
            self.lead,
            self.organization,
            self.valid_post_data(target_role="mentor", target_team=str(self.team.pk)),
            method="post",
        )
        response = ActionItemCreateView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(ActionItem.objects.exists())

    # -- Update ----------------------------------------------------------

    def test_only_lead_mentor_can_edit(self):
        action_item = self.make_action_item()
        for user in (self.student, self.mentor, self.parent, self.alumni):
            with self.subTest(user=user.username):
                request = self.make_request(
                    f"/programs/action-items/{action_item.pk}/edit/",
                    user,
                    self.organization,
                    self.valid_post_data(title="Changed title"),
                    method="post",
                )
                response = ActionItemUpdateView.as_view()(request, pk=action_item.pk)
                self.assertEqual(response.status_code, 302)
        action_item.refresh_from_db()
        self.assertEqual(action_item.title, "Register for FIRST")

    def test_lead_mentor_can_edit(self):
        action_item = self.make_action_item()
        request = self.make_request(
            f"/programs/action-items/{action_item.pk}/edit/",
            self.lead,
            self.organization,
            self.valid_post_data(title="Updated title"),
            method="post",
        )
        response = ActionItemUpdateView.as_view()(request, pk=action_item.pk)

        self.assertEqual(response.status_code, 302)
        action_item.refresh_from_db()
        self.assertEqual(action_item.title, "Updated title")

    def test_cross_organization_lead_mentor_cannot_edit(self):
        action_item = self.make_action_item()
        request = self.make_request(
            f"/programs/action-items/{action_item.pk}/edit/",
            self.other_lead,
            self.other_organization,
            self.valid_post_data(title="Hacked title"),
            method="post",
        )

        from django.http import Http404

        with self.assertRaises(Http404):
            ActionItemUpdateView.as_view()(request, pk=action_item.pk)
        action_item.refresh_from_db()
        self.assertEqual(action_item.title, "Register for FIRST")

    def test_update_sends_email_only_when_checked(self):
        action_item = self.make_action_item(target_role="mentor")
        request = self.make_request(
            f"/programs/action-items/{action_item.pk}/edit/",
            self.lead,
            self.organization,
            self.valid_post_data(target_role="mentor", send_email="on"),
            method="post",
        )
        ActionItemUpdateView.as_view()(request, pk=action_item.pk)

        action_item.refresh_from_db()
        self.assertIsNotNone(action_item.email_sent_at)
        self.assertEqual(
            [message.to for message in mail.outbox], [["mentor-contact@example.com"]]
        )

    def test_update_does_not_send_email_when_unchecked(self):
        action_item = self.make_action_item()
        request = self.make_request(
            f"/programs/action-items/{action_item.pk}/edit/",
            self.lead,
            self.organization,
            self.valid_post_data(),
            method="post",
        )
        ActionItemUpdateView.as_view()(request, pk=action_item.pk)

        action_item.refresh_from_db()
        self.assertIsNone(action_item.email_sent_at)
        self.assertEqual(len(mail.outbox), 0)

    # -- Delete ------------------------------------------------------------

    def test_only_lead_mentor_can_delete(self):
        for user in (self.student, self.mentor, self.parent, self.alumni):
            with self.subTest(user=user.username):
                action_item = self.make_action_item()
                request = self.make_request(
                    f"/programs/action-items/{action_item.pk}/delete/",
                    user,
                    self.organization,
                    method="post",
                )
                response = ActionItemDeleteView.as_view()(request, pk=action_item.pk)
                self.assertEqual(response.status_code, 302)
                self.assertTrue(ActionItem.objects.filter(pk=action_item.pk).exists())

    def test_lead_mentor_can_delete(self):
        action_item = self.make_action_item()
        request = self.make_request(
            f"/programs/action-items/{action_item.pk}/delete/",
            self.lead,
            self.organization,
            method="post",
        )
        response = ActionItemDeleteView.as_view()(request, pk=action_item.pk)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ActionItem.objects.filter(pk=action_item.pk).exists())

    def test_cross_organization_lead_mentor_cannot_delete(self):
        action_item = self.make_action_item()
        request = self.make_request(
            f"/programs/action-items/{action_item.pk}/delete/",
            self.other_lead,
            self.other_organization,
            method="post",
        )

        from django.http import Http404

        with self.assertRaises(Http404):
            ActionItemDeleteView.as_view()(request, pk=action_item.pk)
        self.assertTrue(ActionItem.objects.filter(pk=action_item.pk).exists())

    def test_delete_sends_withdrawal_email_only_when_a_notice_was_already_sent(self):
        action_item = self.make_action_item()
        request = self.make_request(
            f"/programs/action-items/{action_item.pk}/delete/",
            self.lead,
            self.organization,
            method="post",
        )
        response = ActionItemDeleteView.as_view()(request, pk=action_item.pk)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ActionItem.objects.filter(pk=action_item.pk).exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_delete_sends_withdrawal_email_when_a_notice_was_already_sent(self):
        action_item = self.make_action_item(target_role="mentor")
        from programs.action_item_utils import action_item_email_recipients
        from programs.utils.notice_email import send_notice_email

        send_notice_email(
            organization=self.organization,
            subject=action_item.title,
            template_name="programs/emails/action_item_notice.html",
            context={"title": action_item.title, "body_content": "<p>Hi</p>"},
            recipients=action_item_email_recipients(action_item),
            record=action_item,
        )
        mail.outbox = []
        action_item.refresh_from_db()
        self.assertIsNotNone(action_item.email_sent_at)

        request = self.make_request(
            f"/programs/action-items/{action_item.pk}/delete/",
            self.lead,
            self.organization,
            method="post",
        )
        response = ActionItemDeleteView.as_view()(request, pk=action_item.pk)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ActionItem.objects.filter(pk=action_item.pk).exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["mentor-contact@example.com"])
        self.assertEqual(
            mail.outbox[0].subject,
            action_item.title,
        )

    def test_withdrawal_uses_current_contact_and_never_login_email(self):
        from programs.views.action_items import send_action_item_notice

        action_item = self.make_action_item(target_role="mentor")
        send_action_item_notice(action_item, record=action_item)
        self.assertIsNotNone(action_item.email_sent_at)
        mail.outbox = []
        self.mentor_profile.personal_email = ""
        self.mentor_profile.org_email = ""
        self.mentor_profile.save()
        request = self.make_request(
            f"/programs/action-items/{action_item.pk}/delete/",
            self.lead,
            self.organization,
            method="post",
        )
        with self.assertLogs("programs.action_item_utils", level="WARNING"):
            response = ActionItemDeleteView.as_view()(request, pk=action_item.pk)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(ActionItem.objects.filter(pk=action_item.pk).exists())
        self.assertEqual(len(mail.outbox), 0)

    # -- Templates -------------------------------------------------------

    def test_create_form_renders_role_and_team_group_fields(self):
        _scoped_login(self.client, self.lead, self.organization)
        self.organization.subdomain = self.organization.slug
        self.organization.save(update_fields=["subdomain"])

        response = self.client.get(
            reverse("action_item_create"),
            HTTP_HOST=f"{self.organization.slug}.localhost",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "New action item")
        self.assertContains(response, 'data-email-editor-mode="action-item"')

    def test_delete_confirmation_page_renders(self):
        action_item = self.make_action_item()
        _scoped_login(self.client, self.lead, self.organization)
        self.organization.subdomain = self.organization.slug
        self.organization.save(update_fields=["subdomain"])

        response = self.client.get(
            reverse("action_item_delete", kwargs={"pk": action_item.pk}),
            HTTP_HOST=f"{self.organization.slug}.localhost",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Delete action item?")
        self.assertContains(response, action_item.title)

    # -- URLs ----------------------------------------------------------

    def test_action_item_routes_are_reversible(self):
        self.assertEqual(reverse("action_item_create"), "/programs/action-items/new/")
        self.assertEqual(
            reverse("action_item_edit", kwargs={"pk": 1}),
            "/programs/action-items/1/edit/",
        )
        self.assertEqual(
            reverse("action_item_delete", kwargs={"pk": 1}),
            "/programs/action-items/1/delete/",
        )
        self.assertEqual(
            reverse("action_item_complete", kwargs={"pk": 1}),
            "/programs/action-items/1/complete/",
        )
        self.assertEqual(
            reverse("action_item_uncomplete", kwargs={"pk": 1}),
            "/programs/action-items/1/uncomplete/",
        )


class ActionItemCompletionViewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.organization = Organization.objects.create(
            name="Robotics One", slug="robotics-one"
        )
        self.other_organization = Organization.objects.create(
            name="Robotics Two", slug="robotics-two"
        )

        # Creating a Student/Adult with a linked user auto-creates the matching
        # Student/Parent UserOrganizationMembership via the existing
        # ``sync_student_org_memberships``/``sync_adult_org_memberships``
        # signals, so no explicit membership is created for these two users.
        self.student_user = User.objects.create_user(username="student-user")
        self.student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Ada",
            last_name="Lovelace",
            user=self.student_user,
        )

        self.parent_user = User.objects.create_user(username="parent-user")
        self.parent = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Grace",
            last_name="Lovelace",
            user=self.parent_user,
            is_parent=True,
        )
        AdultStudentRelationship.objects.create(
            organization=self.organization,
            adult=self.parent,
            student=self.student,
        )

        self.mentor_user = User.objects.create_user(username="mentor-user")
        UserOrganizationMembership.objects.create(
            user=self.mentor_user, organization=self.organization, role="Mentor"
        )

        self.lead_user = User.objects.create_user(username="lead-user")
        UserOrganizationMembership.objects.create(
            user=self.lead_user, organization=self.organization, role="LeadMentor"
        )

        self.other_lead_user = User.objects.create_user(username="other-lead-user")
        UserOrganizationMembership.objects.create(
            user=self.other_lead_user,
            organization=self.other_organization,
            role="LeadMentor",
        )

        self.student_action_item = ActionItem.objects.create(
            organization=self.organization,
            title="Register for FIRST",
            description="Please register your FIRST account.",
            target_role="student",
        )
        self.mentor_action_item = ActionItem.objects.create(
            organization=self.organization,
            title="Review the roster",
            description="Mentors only.",
            target_role="mentor",
        )
        mail.outbox = []

    def make_request(self, path, user, organization, method="post"):
        factory = RequestFactory()
        request = getattr(factory, method)(path)
        request.user = user
        request.organization = organization
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    def complete(self, action_item, user, organization=None):
        request = self.make_request(
            f"/programs/action-items/{action_item.pk}/complete/",
            user,
            organization or self.organization,
        )
        return ActionItemCompleteView.as_view()(request, pk=action_item.pk)

    def uncomplete(self, action_item, user, organization=None):
        request = self.make_request(
            f"/programs/action-items/{action_item.pk}/uncomplete/",
            user,
            organization or self.organization,
        )
        return ActionItemUncompleteView.as_view()(request, pk=action_item.pk)

    # -- Student / parent completion --------------------------------------

    def test_student_can_complete_and_then_uncomplete_their_own_action_item(self):
        response = self.complete(self.student_action_item, self.student_user)
        self.assertEqual(response.status_code, 302)

        completion = ActionItemCompletion.objects.get(
            action_item=self.student_action_item, student=self.student
        )
        self.assertEqual(completion.completed_by, self.student_user)
        self.assertIsNotNone(completion.completed_at)

        response = self.uncomplete(self.student_action_item, self.student_user)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            ActionItemCompletion.objects.filter(
                action_item=self.student_action_item, student=self.student
            ).exists()
        )

    def test_linked_parent_can_complete_on_behalf_of_their_student(self):
        response = self.complete(self.student_action_item, self.parent_user)
        self.assertEqual(response.status_code, 302)

        completion = ActionItemCompletion.objects.get(
            action_item=self.student_action_item, student=self.student
        )
        self.assertEqual(completion.completed_by, self.parent_user)

        parent_view = visible_action_items_for_user(self.parent_user, self.organization)
        student_view = visible_action_items_for_user(
            self.student_user, self.organization
        )
        self.assertTrue(parent_view[0].is_completed)
        self.assertTrue(student_view[0].is_completed)
        self.assertEqual(parent_view[0].completed_by, self.parent_user)

    def test_mentor_cannot_complete_a_students_action_item(self):
        from django.http import Http404

        with self.assertRaises(Http404):
            self.complete(self.student_action_item, self.mentor_user)
        self.assertFalse(
            ActionItemCompletion.objects.filter(
                action_item=self.student_action_item
            ).exists()
        )

    # -- Mentor / lead mentor / alumni completion --------------------------

    def test_matched_mentor_can_complete_and_uncomplete_a_mentor_targeted_item(self):
        response = self.complete(self.mentor_action_item, self.mentor_user)
        self.assertEqual(response.status_code, 302)
        completion = ActionItemCompletion.objects.get(
            action_item=self.mentor_action_item, user=self.mentor_user
        )
        self.assertEqual(completion.completed_by, self.mentor_user)

        response = self.uncomplete(self.mentor_action_item, self.mentor_user)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            ActionItemCompletion.objects.filter(
                action_item=self.mentor_action_item, user=self.mentor_user
            ).exists()
        )

    def test_unmatched_user_cannot_complete_a_mentor_targeted_item(self):
        from django.http import Http404

        with self.assertRaises(Http404):
            self.complete(self.mentor_action_item, self.lead_user)
        self.assertFalse(
            ActionItemCompletion.objects.filter(
                action_item=self.mentor_action_item
            ).exists()
        )

    # -- Cross-organization denial -----------------------------------------

    def test_cross_organization_user_cannot_complete_an_action_item(self):
        from django.http import Http404

        with self.assertRaises(Http404):
            self.complete(
                self.student_action_item,
                self.other_lead_user,
                organization=self.other_organization,
            )
        self.assertFalse(
            ActionItemCompletion.objects.filter(
                action_item=self.student_action_item
            ).exists()
        )

    def test_inconsistent_targeted_enrollment_denies_visibility_and_completion(self):
        from django.http import Http404

        from programs.views.action_items import ActionItemCompletionToggleView

        team = Team.objects.create(
            organization=self.organization, team_type="FRC", number=23
        )
        foreign_program = Program.objects.create(
            organization=self.other_organization, name="Foreign"
        )
        enrollment = Enrollment.objects.create(
            organization=self.organization,
            student=self.student,
            program=foreign_program,
            team=team,
        )
        self.student_action_item.target_team = team
        self.student_action_item.save(update_fields=["target_team"])
        for user in (self.student_user, self.parent_user):
            with self.subTest(user=user.pk):
                self.assertEqual(
                    visible_action_items_for_user(user, self.organization), []
                )
                with self.assertRaises(Http404):
                    self.complete(self.student_action_item, user)
                with self.assertRaises(Http404):
                    self.uncomplete(self.student_action_item, user)

        request = self.make_request(
            "/programs/action-items/toggle/", self.lead_user, self.organization
        )
        request.POST = request.POST.copy()
        request.POST["student_id"] = str(self.student.pk)
        with self.assertRaises(Http404):
            ActionItemCompletionToggleView.as_view()(
                request, pk=self.student_action_item.pk
            )
        self.assertFalse(ActionItemCompletion.objects.exists())

        local_program = Program.objects.create(
            organization=self.organization, name="Local"
        )
        enrollment.program = local_program
        enrollment.save(update_fields=["program"])
        for user in (self.student_user, self.parent_user):
            with self.subTest(allowed_user=user.pk):
                self.assertEqual(
                    [
                        item.pk
                        for item in visible_action_items_for_user(
                            user, self.organization
                        )
                    ],
                    [self.student_action_item.pk],
                )
        self.assertEqual(
            self.complete(self.student_action_item, self.parent_user).status_code, 302
        )
        self.assertEqual(
            ActionItemCompletionToggleView.as_view()(
                request, pk=self.student_action_item.pk
            ).status_code,
            302,
        )

    def test_group_program_mismatch_denies_parent_until_enrollment_matches(self):
        from django.http import Http404

        group_program = Program.objects.create(
            organization=self.organization, name="Group program"
        )
        enrollment_program = Program.objects.create(
            organization=self.organization, name="Other program"
        )
        group = Group.objects.create(
            organization=self.organization, name="Group", program=group_program
        )
        enrollment = Enrollment.objects.create(
            organization=self.organization,
            student=self.student,
            program=enrollment_program,
        )
        enrollment.groups.add(group)
        self.student_action_item.target_role = "parent"
        self.student_action_item.target_group = group
        self.student_action_item.save(update_fields=["target_role", "target_group"])
        self.assertEqual(
            visible_action_items_for_user(self.parent_user, self.organization), []
        )
        with self.assertRaises(Http404):
            self.complete(self.student_action_item, self.parent_user)
        self.assertFalse(ActionItemCompletion.objects.exists())

        enrollment.program = group_program
        enrollment.save(update_fields=["program"])
        self.assertEqual(
            [
                item.pk
                for item in visible_action_items_for_user(
                    self.parent_user, self.organization
                )
            ],
            [self.student_action_item.pk],
        )
        self.assertEqual(
            self.complete(self.student_action_item, self.parent_user).status_code, 302
        )

    # -- Idempotency ---------------------------------------------------------

    def test_double_complete_does_not_raise_or_duplicate(self):
        self.complete(self.student_action_item, self.student_user)
        self.complete(self.student_action_item, self.student_user)

        self.assertEqual(
            ActionItemCompletion.objects.filter(
                action_item=self.student_action_item, student=self.student
            ).count(),
            1,
        )

    def test_uncomplete_when_not_completed_is_a_noop(self):
        response = self.uncomplete(self.student_action_item, self.student_user)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            ActionItemCompletion.objects.filter(
                action_item=self.student_action_item
            ).exists()
        )

    # -- Badge / unread count -------------------------------------------------

    def test_badge_unread_count_excludes_completed_action_items(self):
        import json

        from programs.views.notifications import NotificationBadgeView

        request = self.make_request(
            "/programs/announcements/badge/",
            self.student_user,
            self.organization,
            method="get",
        )
        response = NotificationBadgeView.as_view()(request)
        self.assertEqual(json.loads(response.content)["unread_count"], 1)

        self.complete(self.student_action_item, self.student_user)

        request = self.make_request(
            "/programs/announcements/badge/",
            self.student_user,
            self.organization,
            method="get",
        )
        response = NotificationBadgeView.as_view()(request)
        self.assertEqual(json.loads(response.content)["unread_count"], 0)

    # -- Inbox ordering -------------------------------------------------------

    def test_completed_action_items_sink_to_the_end_of_the_inbox_context(self):
        second_action_item = ActionItem.objects.create(
            organization=self.organization,
            title="Second item",
            description="Please do this too.",
            target_role="student",
        )
        self.complete(self.student_action_item, self.student_user)

        request = self.make_request(
            "/programs/announcements/",
            self.student_user,
            self.organization,
            method="get",
        )
        view = NotificationListView()
        view.request = request
        context = view.get_context_data()

        ordered_pks = [item.pk for item in context["action_items"]]
        self.assertEqual(
            ordered_pks,
            [second_action_item.pk, self.student_action_item.pk],
        )
        self.assertFalse(context["action_items"][0].is_completed)
        self.assertTrue(context["action_items"][1].is_completed)

    # -- Overdue styling -------------------------------------------------------

    def test_overdue_action_item_is_rendered_with_overdue_badge(self):
        overdue_item = ActionItem.objects.create(
            organization=self.organization,
            title="Overdue item",
            description="This is overdue.",
            target_role="student",
            due_date=datetime.date.today() - datetime.timedelta(days=1),
        )
        _scoped_login(self.client, self.student_user, self.organization)
        self.organization.subdomain = self.organization.slug
        self.organization.save(update_fields=["subdomain"])

        response = self.client.get(
            reverse("notification_list"),
            HTTP_HOST=f"{self.organization.slug}.localhost",
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, overdue_item.title)
        self.assertContains(response, "Overdue")


class ActionItemManagementViewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.organization = Organization.objects.create(
            name="Robotics One", slug="robotics-one"
        )
        self.other_organization = Organization.objects.create(
            name="Robotics Two", slug="robotics-two"
        )
        self.organization.subdomain = self.organization.slug
        self.organization.save(update_fields=["subdomain"])
        self.other_organization.subdomain = self.other_organization.slug
        self.other_organization.save(update_fields=["subdomain"])

        self.lead = User.objects.create_user(
            username="lead-mgmt", email="lead-mgmt@example.com"
        )
        self.mentor = User.objects.create_user(
            username="mentor-mgmt", email="mentor-mgmt@example.com"
        )
        self.student_user = User.objects.create_user(username="student-mgmt")
        self.other_lead = User.objects.create_user(username="other-lead-mgmt")
        UserOrganizationMembership.objects.create(
            user=self.lead, organization=self.organization, role="LeadMentor"
        )
        UserOrganizationMembership.objects.create(
            user=self.mentor, organization=self.organization, role="Mentor"
        )
        UserOrganizationMembership.objects.create(
            user=self.student_user, organization=self.organization, role="Student"
        )
        UserOrganizationMembership.objects.create(
            user=self.other_lead,
            organization=self.other_organization,
            role="LeadMentor",
        )

        self.student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Ada",
            last_name="Lovelace",
            user=self.student_user,
        )
        self.action_item = ActionItem.objects.create(
            organization=self.organization,
            title="Register for FIRST",
            description="Please register your FIRST account.",
            target_role="student",
        )
        self.mentor_action_item = ActionItem.objects.create(
            organization=self.organization,
            title="Review the roster",
            description="Mentors only.",
            target_role="mentor",
        )
        mail.outbox = []

    def management_url(self):
        return reverse("action_item_management")

    def toggle_url(self, action_item):
        return reverse("action_item_roster_toggle", kwargs={"pk": action_item.pk})

    def test_management_list_renders_sanitized_rich_description(self):
        self.action_item.description = (
            "<p><strong>Register now</strong></p>"
            '<p><em>Before Friday</em> <img src=x onerror="run()"></p>'
            "<script>run()</script>"
        )
        self.action_item.description_is_html = True
        self.action_item.save(update_fields=["description", "description_is_html"])
        _scoped_login(self.client, self.lead, self.organization)

        response = self.client.get(
            self.management_url(), HTTP_HOST=f"{self.organization.slug}.localhost"
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<strong>Register now</strong>", html=True)
        self.assertContains(response, "<em>Before Friday</em>", html=True)
        self.assertNotContains(response, "<script>run()</script>")
        self.assertNotContains(response, "onerror")

    # -- Management list access --------------------------------------------

    def test_lead_mentor_sees_edit_delete_and_toggle_controls(self):
        _scoped_login(self.client, self.lead, self.organization)
        response = self.client.get(
            self.management_url(), HTTP_HOST=f"{self.organization.slug}.localhost"
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["can_manage"])
        self.assertContains(
            response,
            reverse("action_item_edit", kwargs={"pk": self.action_item.pk}),
        )
        self.assertContains(
            response,
            reverse("action_item_delete", kwargs={"pk": self.action_item.pk}),
        )
        self.assertContains(response, self.toggle_url(self.action_item))

    def test_mentor_sees_read_only_roster_without_edit_delete_or_toggle(self):
        _scoped_login(self.client, self.mentor, self.organization)
        response = self.client.get(
            self.management_url(), HTTP_HOST=f"{self.organization.slug}.localhost"
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["can_manage"])
        self.assertNotContains(
            response,
            reverse("action_item_edit", kwargs={"pk": self.action_item.pk}),
        )
        self.assertNotContains(
            response,
            reverse("action_item_delete", kwargs={"pk": self.action_item.pk}),
        )
        self.assertNotContains(response, self.toggle_url(self.action_item))

    def test_student_cannot_view_management_list(self):
        _scoped_login(self.client, self.student_user, self.organization)
        response = self.client.get(
            self.management_url(), HTTP_HOST=f"{self.organization.slug}.localhost"
        )

        self.assertEqual(response.status_code, 302)

    # -- Roster toggle --------------------------------------------------------

    def test_lead_mentor_can_pre_mark_a_student_complete(self):
        _scoped_login(self.client, self.lead, self.organization)
        response = self.client.post(
            self.toggle_url(self.action_item),
            {"student_id": self.student.pk, "mark": "complete"},
            HTTP_HOST=f"{self.organization.slug}.localhost",
        )

        self.assertEqual(response.status_code, 302)
        completion = ActionItemCompletion.objects.get(
            action_item=self.action_item, student=self.student
        )
        self.assertEqual(completion.completed_by, self.lead)

        student_view = visible_action_items_for_user(
            self.student_user, self.organization
        )
        self.assertTrue(student_view[0].is_completed)
        self.assertEqual(student_view[0].completed_by, self.lead)

    def test_lead_mentor_can_toggle_a_recipient_back_to_incomplete(self):
        ActionItemCompletion.objects.create(
            action_item=self.action_item,
            student=self.student,
            completed_by=self.lead,
        )
        _scoped_login(self.client, self.lead, self.organization)
        response = self.client.post(
            self.toggle_url(self.action_item),
            {"student_id": self.student.pk, "mark": "incomplete"},
            HTTP_HOST=f"{self.organization.slug}.localhost",
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            ActionItemCompletion.objects.filter(
                action_item=self.action_item, student=self.student
            ).exists()
        )

    def test_lead_mentor_can_toggle_a_mentor_targeted_recipient(self):
        _scoped_login(self.client, self.lead, self.organization)
        response = self.client.post(
            self.toggle_url(self.mentor_action_item),
            {"user_id": self.mentor.pk, "mark": "complete"},
            HTTP_HOST=f"{self.organization.slug}.localhost",
        )

        self.assertEqual(response.status_code, 302)
        completion = ActionItemCompletion.objects.get(
            action_item=self.mentor_action_item, user=self.mentor
        )
        self.assertEqual(completion.completed_by, self.lead)

    def test_mentor_cannot_toggle_completion(self):
        _scoped_login(self.client, self.mentor, self.organization)
        response = self.client.post(
            self.toggle_url(self.action_item),
            {"student_id": self.student.pk, "mark": "complete"},
            HTTP_HOST=f"{self.organization.slug}.localhost",
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            ActionItemCompletion.objects.filter(action_item=self.action_item).exists()
        )

    def test_cross_organization_lead_mentor_cannot_toggle_completion(self):
        # The project's custom 404 handler redirects to "home" instead of
        # returning a bare 404 status, so cross-organization denial is
        # asserted by invoking the view directly (as the existing Step 3/4
        # cross-organization tests do), rather than through the test client.
        from django.http import Http404

        from programs.views.action_items import ActionItemCompletionToggleView

        factory = RequestFactory()
        request = factory.post(
            f"/programs/action-items/{self.action_item.pk}/roster/toggle/",
            {"student_id": self.student.pk, "mark": "complete"},
        )
        request.user = self.other_lead
        request.organization = self.other_organization
        request.session = {}
        request._messages = FallbackStorage(request)

        with self.assertRaises(Http404):
            ActionItemCompletionToggleView.as_view()(request, pk=self.action_item.pk)
        self.assertFalse(
            ActionItemCompletion.objects.filter(action_item=self.action_item).exists()
        )
