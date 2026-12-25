from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from organizations.models import Organization, UserOrganizationMembership
from programs.context_processors import active_program
from programs.models import Program


class ActiveProgramContextTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.get(slug="gos")
        self.other_organization = Organization.objects.create(
            name="Context Other Team",
            slug="context-other-team",
            subdomain="context-other-team",
        )
        self.user = get_user_model().objects.create_user(username="context-lead")
        UserOrganizationMembership.objects.create(
            user=self.user,
            organization=self.organization,
            role="LeadMentor",
            is_active=True,
        )
        self.factory = RequestFactory()

    def _request(self, organization, session=None):
        request = self.factory.get("/")
        request.user = self.user
        request.organization = organization
        request.session = session or {}
        return request

    def test_session_program_id_from_another_organization_is_ignored(self):
        foreign_program = Program.objects.create(
            organization=self.other_organization,
            name="Foreign Active Program",
            active=True,
        )

        context = active_program(
            self._request(self.organization, {"active_program_id": foreign_program.pk})
        )

        self.assertIsNone(context["current_program"])

    def test_session_program_id_for_same_organization_is_loaded(self):
        local_program = Program.objects.create(
            organization=self.organization,
            name="Local Active Program",
            active=True,
        )
        Program.objects.create(
            organization=self.other_organization,
            name="Foreign Active Program",
            active=True,
        )

        context = active_program(
            self._request(self.organization, {"active_program_id": local_program.pk})
        )

        self.assertEqual(context["current_program"], local_program)
