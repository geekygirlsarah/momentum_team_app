"""Digital sign-out tests: config model, public page, signature recording."""

import base64
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import caches
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from attendance.models import DigitalSignout, DigitalSignoutConfig, StudentPresence
from attendance.signout_utils import (
    _hash_unlock_code,
    _is_unlocked,
    _otp_cache_key,
    _set_unlocked,
)
from attendance.signout_views import _decode_signature
from organizations.models import UserOrganizationMembership
from programs.models import (
    Adult,
    AdultStudentRelationship,
    Enrollment,
    Group,
    Team,
)

from .base import (
    make_adult,
    make_lead_mentor_user,
    make_mentor_user,
    make_parent_user,
    make_program,
    make_student,
)

TEST_FILE_KEY = "ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg="
TEST_TOSEND_KEY = "ts_test_key_12345"

_test_storage_override = override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        },
    }
)


def setUpModule():
    _test_storage_override.enable()


def tearDownModule():
    _test_storage_override.disable()


# A tiny valid 1x1 PNG (bytes) for signature upload tests.
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)
TINY_PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode()


def _enroll(student, program, active=True):
    return Enrollment.objects.create(student=student, program=program, active=active)


def _unlock(client, config_id):
    config = DigitalSignoutConfig.objects.get(pk=config_id)
    response = HttpResponse()
    _set_unlocked(response, config)
    client.cookies[f"signout_unlocked_{config_id}"] = response.cookies[
        f"signout_unlocked_{config_id}"
    ].value


@override_settings(FILE_ENCRYPTION_KEY=TEST_FILE_KEY, TOSEND_API_KEY=TEST_TOSEND_KEY)
class DigitalSignoutParentPickerTests(TestCase):
    """Parent/guardian dropdown: populated per student + records chosen name."""

    def setUp(self):
        self.client = Client()
        self.program = make_program()
        self.config = DigitalSignoutConfig.objects.create(
            label="Front Door", program=self.program
        )
        self.student = make_student(preferred_first_name="Ada", last_name="Lovelace")
        Enrollment.objects.create(student=self.student, program=self.program)
        StudentPresence.objects.create(
            program=self.program, student=self.student, status=StudentPresence.PRESENT
        )
        self.parent = make_adult(
            legal_first_name="Jane", last_name="Parent", is_parent=True
        )
        AdultStudentRelationship.objects.create(adult=self.parent, student=self.student)
        _unlock(self.client, self.config.pk)
        self.url = reverse("digital_signout", args=[self.config.pk])

    def test_dropdown_populated_with_linked_parent(self):
        response = self.client.get(self.url)
        # json_script context for the picker should include the parent's name
        # for this student.
        self.assertContains(response, "Jane Parent")

    def test_post_records_chosen_parent_as_signed_by_name(self):
        response = self.client.post(
            self.url,
            {
                "student_id": self.student.pk,
                "signed_by_name": "Jane Parent",
                "signature": TINY_PNG_DATA_URL,
            },
        )
        self.assertEqual(response.status_code, 302)
        signout = DigitalSignout.objects.get()
        self.assertEqual(signout.signed_by_name, "Jane Parent")


@override_settings(FILE_ENCRYPTION_KEY=TEST_FILE_KEY, TOSEND_API_KEY=TEST_TOSEND_KEY)
class AttendancePresenceTests(TestCase):
    """StudentPresence model + Who's Here Today mentor/tablet behavior."""

    def setUp(self):
        self.client = Client()
        self.program = make_program()
        self.config = DigitalSignoutConfig.objects.create(
            label="Front Door", program=self.program
        )
        self.student = make_student(preferred_first_name="Ada", last_name="Lovelace")
        Enrollment.objects.create(student=self.student, program=self.program)
        self.url = reverse("digital_signout", args=[self.config.pk])
        self.mgmt_url = reverse("program_digital_signout", args=[self.program.pk])
        _unlock(self.client, self.config.pk)

    # ── Model defaults / uniqueness ───────────────────────────────────────

    def test_presence_defaults_to_today(self):
        p = StudentPresence.objects.create(
            program=self.program, student=self.student, status=StudentPresence.PRESENT
        )
        self.assertEqual(p.date, timezone.localdate())

    def test_per_day_record_overwrites_status(self):
        # The model enforces one record per program/student/date (unique
        # together); "overwrite" is implemented in the view via update_or_create
        # so toggling marks today's row instead of creating duplicates.
        StudentPresence.objects.create(
            program=self.program, student=self.student, status=StudentPresence.PRESENT
        )
        StudentPresence.objects.update_or_create(
            program=self.program,
            student=self.student,
            date=timezone.localdate(),
            defaults={"status": StudentPresence.ABSENT},
        )
        self.assertEqual(StudentPresence.objects.count(), 1)
        self.assertEqual(StudentPresence.objects.get().status, StudentPresence.ABSENT)

    # ── Mentor management UI (Who's Here Today) ──────────────────────────

    def test_mentor_can_mark_absent(self):
        client = Client()
        client.force_login(make_lead_mentor_user())
        response = client.post(
            self.mgmt_url,
            {"action": "mark_absent", "student_id": self.student.pk},
        )
        self.assertEqual(response.status_code, 302)
        p = StudentPresence.objects.get(student=self.student)
        self.assertEqual(p.status, StudentPresence.ABSENT)
        self.assertIsNotNone(p.marked_by)

    def test_mentor_can_mark_present(self):
        StudentPresence.objects.create(
            program=self.program, student=self.student, status=StudentPresence.ABSENT
        )
        client = Client()
        client.force_login(make_lead_mentor_user())
        response = client.post(
            self.mgmt_url,
            {"action": "mark_present", "student_id": self.student.pk},
        )
        self.assertEqual(response.status_code, 302)
        p = StudentPresence.objects.get(student=self.student)
        self.assertEqual(p.status, StudentPresence.PRESENT)

    def test_non_mentor_cannot_mark_presence(self):
        client = Client()
        client.force_login(make_parent_user())
        client.post(
            self.mgmt_url,
            {"action": "mark_absent", "student_id": self.student.pk},
        )
        # Parent is not authorized for program_digital_signout challenge/view
        self.assertEqual(StudentPresence.objects.count(), 0)

    def test_management_view_shows_today_status(self):
        StudentPresence.objects.create(
            program=self.program, student=self.student, status=StudentPresence.ABSENT
        )
        client = Client()
        client.force_login(make_lead_mentor_user())
        response = client.get(self.mgmt_url)
        self.assertContains(response, "Who&#x27;s Here Today")
        self.assertContains(response, "Ada")

    def test_management_view_unmarked_student_shows_absent(self):
        # Unmarked (no StudentPresence row) is treated as absent and offers a
        # "Mark Present" action.
        client = Client()
        client.force_login(make_lead_mentor_user())
        response = client.get(self.mgmt_url)
        self.assertContains(response, "Ada")
        self.assertContains(response, ">Absent<")
        self.assertContains(response, 'value="mark_present"')

    # ── Tablet view: only explicit present shown; absent/unmarked hidden ──

    def test_absent_student_hidden_from_picker(self):
        StudentPresence.objects.create(
            program=self.program, student=self.student, status=StudentPresence.ABSENT
        )
        response = self.client.get(self.url)
        self.assertNotContains(response, "Ada")

    def test_unmarked_student_hidden_from_picker(self):
        response = self.client.get(self.url)
        self.assertNotContains(response, "Ada")

    def test_present_student_renders_and_signs_out(self):
        StudentPresence.objects.create(
            program=self.program, student=self.student, status=StudentPresence.PRESENT
        )
        response = self.client.get(self.url)
        self.assertContains(response, "Ada")
        resp = self.client.post(
            self.url,
            {
                "student_id": self.student.pk,
                "signed_by_name": "Jane Parent",
                "signature": TINY_PNG_DATA_URL,
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(DigitalSignout.objects.count(), 1)

    def test_signing_out_absent_student_rejected(self):
        StudentPresence.objects.create(
            program=self.program, student=self.student, status=StudentPresence.ABSENT
        )
        resp = self.client.post(
            self.url,
            {
                "student_id": self.student.pk,
                "signed_by_name": "Jane Parent",
                "signature": TINY_PNG_DATA_URL,
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(DigitalSignout.objects.count(), 0)

    def test_signing_out_unmarked_student_rejected(self):
        resp = self.client.post(
            self.url,
            {
                "student_id": self.student.pk,
                "signed_by_name": "Jane Parent",
                "signature": TINY_PNG_DATA_URL,
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(DigitalSignout.objects.count(), 0)


class SignoutGroupBadgeTests(TestCase):
    """Who's Here Today shows team and group badges like other program pages."""

    def setUp(self):
        self.program = make_program()
        self.client = Client()
        self.client.force_login(make_lead_mentor_user())
        self.url = reverse("program_digital_signout", args=[self.program.pk])
        self.team = Team.objects.create(
            team_type="FRC", number=1, name="Steel", color="#c1121f"
        )
        self.build_group = Group.objects.create(
            name="Build Crew",
            organization=self.program.organization,
            program=self.program,
            color="#2a9d8f",
        )
        self.drivetrain_group = Group.objects.create(
            name="Drivetrain",
            organization=self.program.organization,
            program=self.program,
            color="#3a86ff",
        )
        self.student = make_student(preferred_first_name="Ada", last_name="Lovelace")
        enrollment = Enrollment.objects.create(
            student=self.student,
            program=self.program,
            team=self.team,
        )
        enrollment.groups.add(self.build_group, self.drivetrain_group)

    def test_badges_render_next_to_student_name(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "FRC 1 Steel")
        self.assertContains(response, "Build Crew")
        self.assertContains(response, "Drivetrain")
        self.assertContains(response, "team-badge")
        self.assertContains(response, "group-badge")
        # Group colors are applied inline (as on the program detail/photo pages).
        self.assertContains(response, "background-color: #c1121f")
        self.assertContains(response, "background-color: #2a9d8f")
        self.assertContains(response, "background-color: #3a86ff")

    def test_student_without_group_shows_no_badges(self):
        ungrouped_program = make_program(name="Ungrouped Program")
        other = make_student(preferred_first_name="Grace", last_name="Hopper")
        Enrollment.objects.create(student=other, program=ungrouped_program)
        response = self.client.get(
            reverse("program_digital_signout", args=[ungrouped_program.pk])
        )
        self.assertContains(response, "Grace")
        self.assertNotContains(response, "team-badge")
        self.assertNotContains(response, "group-badge")

    def test_badges_come_from_this_programs_enrollment(self):
        # A student can hold a different team in another program; the badges
        # must follow the program being viewed.
        other_program = make_program(name="Other Program")
        other_team = Team.objects.create(team_type="FTC", number=9, name="Nine")
        Enrollment.objects.create(
            student=self.student, program=other_program, team=other_team
        )
        response = self.client.get(self.url)
        self.assertContains(response, "FRC 1 Steel")
        self.assertNotContains(response, "FTC 9")


class SignoutConfigModelTests(TestCase):
    def setUp(self):
        self.program = make_program()

    def test_config_str(self):
        config = DigitalSignoutConfig.objects.create(
            label="Front Door", program=self.program
        )
        self.assertIn("Front Door", str(config))

    def test_config_defaults_to_active(self):
        config = DigitalSignoutConfig.objects.create(
            label="Front Door", program=self.program
        )
        self.assertTrue(config.is_active)


class DigitalSignoutPageTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.program = make_program()
        self.config = DigitalSignoutConfig.objects.create(
            label="Front Door", program=self.program
        )
        self.student = make_student(preferred_first_name="Ada", last_name="Lovelace")
        Enrollment.objects.create(student=self.student, program=self.program)
        StudentPresence.objects.create(
            program=self.program, student=self.student, status=StudentPresence.PRESENT
        )
        _unlock(self.client, self.config.pk)

    def test_page_is_public_no_redirect(self):
        url = reverse("digital_signout", args=[self.config.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_page_title_and_program(self):
        url = reverse("digital_signout", args=[self.config.pk])
        response = self.client.get(url)
        self.assertContains(response, self.program.name)
        self.assertContains(response, self.config.label)

    def test_locked_page_hides_form(self):
        locked_client = Client()
        url = reverse("digital_signout", args=[self.config.pk])
        response = locked_client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "locked")
        self.assertNotContains(response, "studentPicker")

    def test_page_lists_active_enrolled_students(self):
        url = reverse("digital_signout", args=[self.config.pk])
        response = self.client.get(url)
        self.assertContains(response, "Ada")
        self.assertContains(response, "Lovelace")

    def test_graduated_student_is_not_listed(self):
        self.student.graduated = True
        self.student.save()
        url = reverse("digital_signout", args=[self.config.pk])
        response = self.client.get(url)
        self.assertNotContains(response, "Ada")

    def test_inactive_config_not_accessible(self):
        self.config.is_active = False
        self.config.save()
        url = reverse("digital_signout", args=[self.config.pk])
        response = self.client.get(url)
        self.assertIn(response.status_code, [302, 404])


@override_settings(FILE_ENCRYPTION_KEY=TEST_FILE_KEY, TOSEND_API_KEY=TEST_TOSEND_KEY)
class DigitalSignoutSubmissionTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.program = make_program()
        self.config = DigitalSignoutConfig.objects.create(
            label="Front Door", program=self.program
        )
        self.student = make_student(preferred_first_name="Ada", last_name="Lovelace")
        Enrollment.objects.create(student=self.student, program=self.program)
        StudentPresence.objects.create(
            program=self.program, student=self.student, status=StudentPresence.PRESENT
        )
        self.url = reverse("digital_signout", args=[self.config.pk])
        _unlock(self.client, self.config.pk)

    def _post(self, **overrides):
        data = {
            "student_id": self.student.pk,
            "signed_by_name": "Jane Parent",
            "signature": TINY_PNG_DATA_URL,
        }
        data.update(overrides)
        return self.client.post(self.url, data)

    def test_valid_submission_redirects_to_confirmation(self):
        """A successful POST redirects (PRG) so reloading never re-submits."""
        response = self._post()
        self.assertEqual(response.status_code, 302)
        station_url = reverse("digital_signout", args=[self.config.pk])
        # `_confirmation_url` builds an absolute Location; verify the path
        # matches the station URL and carries the signout id.
        self.assertIn(station_url, response.url)
        signout = DigitalSignout.objects.get()
        self.assertIn(f"done={signout.pk}", response.url)
        self.assertEqual(signout.student, self.student)
        self.assertEqual(signout.signed_by_name, "Jane Parent")
        self.assertEqual(signout.program, self.program)
        self.assertTrue(signout.signature)
        self.assertTrue(signout.signature.name.endswith(".png"))

    def test_confirmation_page_shows_signed_out(self):
        response = self._post()
        self.assertEqual(response.status_code, 302)
        followed = response.client.get(response.url)
        self.assertEqual(followed.status_code, 200)
        self.assertContains(followed, "Signed Out")
        self.assertEqual(DigitalSignout.objects.count(), 1)

    def test_done_returns_to_fresh_form_for_next_signout(self):
        """The "Done" flow (GET without query) shows the form so another
        student can be signed out — no double-record on refresh."""
        self._post()  # sign out Ada
        self.assertEqual(DigitalSignout.objects.count(), 1)
        # "Done" navigates to the bare URL (no ?done=) -> a fresh form
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "studentPicker")
        self.assertNotContains(response, "Signed Out")
        # signing out a *different* student is allowed and creates a second record
        other = make_student(preferred_first_name="Grace", last_name="Hopper")
        Enrollment.objects.create(student=other, program=self.program)
        StudentPresence.objects.create(
            program=self.program, student=other, status=StudentPresence.PRESENT
        )
        response = self.client.post(
            self.url,
            {
                "student_id": other.pk,
                "signed_by_name": "Jane Parent",
                "signature": TINY_PNG_DATA_URL,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(DigitalSignout.objects.count(), 2)

    def test_signature_file_contents_are_png(self):
        self._post()
        signout = DigitalSignout.objects.get()
        with signout.signature.open("rb") as f:
            content = f.read()
        self.assertTrue(content.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_missing_signed_by_name_rejected(self):
        response = self._post(signed_by_name="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(DigitalSignout.objects.count(), 0)

    def test_empty_signature_rejected(self):
        response = self._post(signature="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(DigitalSignout.objects.count(), 0)

    def test_invalid_png_signature_rejected(self):
        bad_data_url = "data:image/png;base64," + base64.b64encode(b"not png").decode()
        response = self._post(signature=bad_data_url)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(DigitalSignout.objects.count(), 0)

    def test_student_from_another_program_rejected(self):
        other_program = make_program(name="Other")
        other_student = make_student(preferred_first_name="Grace", last_name="Hopper")
        Enrollment.objects.create(student=other_student, program=other_program)
        response = self._post(student_id=other_student.pk)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(DigitalSignout.objects.count(), 0)

    def test_missing_student_id_rejected(self):
        response = self._post(student_id="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(DigitalSignout.objects.count(), 0)

    def test_absent_enrolled_student_rejected(self):
        absent_student = make_student(
            preferred_first_name="Absent", last_name="Student"
        )
        Enrollment.objects.create(student=absent_student, program=self.program)
        # Note: No StudentPresence(status=PRESENT) for today
        response = self._post(student_id=absent_student.pk)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(DigitalSignout.objects.count(), 0)


class DigitalSignoutManagementTests(TestCase):
    """Program-page management view: access control, unlock/lock cookie, config."""

    def setUp(self):
        self.program = make_program()
        self.config = DigitalSignoutConfig.objects.create(
            label="Front Door", program=self.program
        )
        self.url = reverse("program_digital_signout", args=[self.program.pk])

    def test_unauthenticated_redirects(self):
        response = Client().get(self.url)
        self.assertIn(response.status_code, [301, 302])

    def test_lead_mentor_can_access(self):
        client = Client()
        client.force_login(make_lead_mentor_user())
        response = client.get(self.url)
        self.assertEqual(response.status_code, 200)

    def test_mentor_can_access(self):
        client = Client()
        client.force_login(make_mentor_user())
        response = client.get(self.url)
        self.assertEqual(response.status_code, 200)

    def test_parent_denied(self):
        from django.contrib.auth.models import User

        from programs.models import Adult

        client = Client()
        user = User.objects.create_user("parent", password="password123")  # nosec B106
        Adult.objects.create(
            user=user, legal_first_name="Parent", last_name="User", is_parent=True
        )
        client.force_login(user)
        response = client.get(self.url)
        self.assertEqual(response.status_code, 302)

    def test_management_page_ensures_config_for_program(self):
        # Delete the pre-created config so the view must create one.
        self.config.delete()
        self.assertEqual(DigitalSignoutConfig.objects.count(), 0)
        client = Client()
        client.force_login(make_lead_mentor_user())
        response = client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(DigitalSignoutConfig.objects.count(), 1)

    def test_unlock_sets_cookie(self):
        client = Client()
        client.force_login(make_lead_mentor_user())
        response = client.post(self.url, {"action": "unlock"})
        self.assertEqual(response.status_code, 302)
        cookie_name = f"signout_unlocked_{self.config.pk}"
        cookie_value = client.cookies[cookie_name].value
        self.assertNotEqual(cookie_value, "1")
        self.assertTrue(
            _is_unlocked(
                SimpleNamespace(COOKIES={cookie_name: cookie_value}), self.config
            )
        )

    def test_lock_clears_cookie(self):
        client = Client()
        client.force_login(make_lead_mentor_user())
        client.post(self.url, {"action": "unlock"})
        client.post(self.url, {"action": "lock"})
        cookie = client.cookies.get(f"signout_unlocked_{self.config.pk}")
        # Django marks deleted cookies with a falsy / empty-ifier; treat as cleared
        self.assertTrue(cookie is None or not cookie.value)


@override_settings(FILE_ENCRYPTION_KEY=TEST_FILE_KEY, TOSEND_API_KEY=TEST_TOSEND_KEY)
class DigitalSignoutUndoTests(TestCase):
    """Dimming already-signed-out students + undoing a sign-out."""

    def setUp(self):
        self.client = Client()
        self.program = make_program()
        self.config = DigitalSignoutConfig.objects.create(
            label="Front Door", program=self.program
        )
        self.student = make_student(preferred_first_name="Ada", last_name="Lovelace")
        Enrollment.objects.create(student=self.student, program=self.program)
        StudentPresence.objects.create(
            program=self.program, student=self.student, status=StudentPresence.PRESENT
        )
        self.url = reverse("digital_signout", args=[self.config.pk])
        _unlock(self.client, self.config.pk)
        self.signout = DigitalSignout.objects.create(
            config=self.config,
            program=self.program,
            student=self.student,
            signed_by_name="Jane Parent",
            signed_at=timezone.now(),
        )

    def _post(self, **overrides):
        data = {
            "student_id": self.student.pk,
            "signed_by_name": "Jane Parent",
            "signature": TINY_PNG_DATA_URL,
        }
        data.update(overrides)
        return self.client.post(self.url, data)

    def test_signed_out_student_is_marked_dimmer(self):
        response = self.client.get(self.url)
        self.assertContains(response, f'data-signed-out="{self.signout.pk}"')

    def test_unsigned_student_is_not_marked(self):
        other = make_student(preferred_first_name="Grace", last_name="Hopper")
        Enrollment.objects.create(student=other, program=self.program)
        StudentPresence.objects.create(
            program=self.program, student=other, status=StudentPresence.PRESENT
        )
        response = self.client.get(self.url)
        self.assertContains(response, "Grace")
        # Only Ada (signed out) has the card marker — the unsigned Grace does not
        self.assertContains(response, 'data-signed-out="', count=1)

    def test_undo_deletes_signout(self):
        response = self.client.post(
            self.url, {"action": "undo", "signout_id": self.signout.pk}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(DigitalSignout.objects.count(), 0)
        page = self.client.get(self.url)
        self.assertNotContains(page, 'data-signed-out="')

    def test_undo_does_not_delete_old_signout(self):
        old = DigitalSignout.objects.create(
            config=self.config,
            program=self.program,
            student=self.student,
            signed_by_name="Old",
            signed_at=timezone.now() - timezone.timedelta(days=2),
        )
        self.assertEqual(DigitalSignout.objects.count(), 2)
        response = self.client.post(self.url, {"action": "undo", "signout_id": old.pk})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(DigitalSignout.objects.count(), 2)

    def test_undo_does_not_delete_other_config_signout(self):
        other_program = make_program(name="Other")
        other_config = DigitalSignoutConfig.objects.create(
            label="Other", program=other_program
        )
        other = DigitalSignout.objects.create(
            config=other_config,
            program=other_program,
            student=self.student,
            signed_by_name="X",
            signed_at=timezone.now(),
        )
        self.assertEqual(DigitalSignout.objects.count(), 2)
        response = self.client.post(
            self.url, {"action": "undo", "signout_id": other.pk}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(DigitalSignout.objects.count(), 2)

    def test_undo_requires_unlock(self):
        locked_client = Client()
        response = locked_client.post(
            self.url, {"action": "undo", "signout_id": self.signout.pk}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(DigitalSignout.objects.count(), 1)

    def test_second_signout_same_student_blocked(self):
        response = self._post()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(DigitalSignout.objects.count(), 1)


class DecodeSignatureTests(TestCase):
    def test_valid_png_data_url_decodes(self):
        raw = _decode_signature(TINY_PNG_DATA_URL)
        self.assertEqual(raw, TINY_PNG)

    def test_non_png_url_rejected(self):
        with self.assertRaises(ValidationError):
            _decode_signature("data:image/jpeg;base64,AAAA")

    def test_empty_rejected(self):
        with self.assertRaises(ValidationError):
            _decode_signature("")

    def test_none_rejected(self):
        with self.assertRaises(ValidationError):
            _decode_signature(None)

    def test_wrong_scheme_rejected(self):
        with self.assertRaises(ValidationError):
            _decode_signature("https://example.com/signature.png")

    def test_invalid_base64_data_rejected(self):
        with self.assertRaises(ValidationError):
            _decode_signature("data:image/png;base64,invalid!@#$base64===")

    def test_short_signature_rejected(self):
        data_url = "data:image/png;base64," + base64.b64encode(TINY_PNG[:10]).decode()
        with self.assertRaises(ValidationError):
            _decode_signature(data_url)

    def test_valid_base64_non_png_header_rejected(self):
        non_png_bytes = b"NOT_A_PNG_HEADER_PADDING_BYTES_1234567890_1234567890_1234567890_1234567890"
        data_url = "data:image/png;base64," + base64.b64encode(non_png_bytes).decode()
        with self.assertRaises(ValidationError):
            _decode_signature(data_url)


@override_settings(FILE_ENCRYPTION_KEY=TEST_FILE_KEY, TOSEND_API_KEY=TEST_TOSEND_KEY)
class DigitalSignoutUnlockEndpointTests(TestCase):
    def setUp(self):
        caches["security"].clear()
        self.client = Client()
        self.program = make_program("Signout Unlock Program")
        self.config = DigitalSignoutConfig.objects.create(
            organization=self.program.organization,
            label="Front Door Station",
            program=self.program,
        )
        self.user = User.objects.create_user(
            username="signout-mentor", email="mentor@andrew.cmu.edu"
        )
        self.mentor = Adult.objects.create(
            organization=self.program.organization,
            user=self.user,
            legal_first_name="Mentor",
            last_name="Joe",
            andrew_email="mentor@andrew.cmu.edu",
            is_mentor=True,
            mentor_active=True,
            login_enabled=True,
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.user,
            organization=self.program.organization,
            role="Mentor",
            defaults={"is_active": True},
        )

    @patch("api.signout_views.get_adapter")
    def test_signout_request_code_success(self, get_adapter):
        adapter = get_adapter.return_value
        adapter.generate_login_code.return_value = "123456"
        adapter.send_mail.return_value = None
        url = reverse("api_signout_request_code", args=[self.config.id])
        response = self.client.post(
            url,
            data=json.dumps({"email": "mentor@andrew.cmu.edu"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        cache_record = caches["security"].get(
            _otp_cache_key(self.config, self.user.email)
        )
        self.assertNotIn("code", cache_record)
        self.assertEqual(cache_record["code_hash"], _hash_unlock_code("123456"))
        adapter.send_mail.assert_called_once()

    def test_signout_request_code_unauthorized_email(self):
        url = reverse("api_signout_request_code", args=[self.config.id])
        response = self.client.post(
            url,
            data=json.dumps({"email": "unknown@example.com"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()["success"])

    def test_signout_request_code_empty_email(self):
        url = reverse("api_signout_request_code", args=[self.config.id])
        response = self.client.post(
            url,
            data=json.dumps({"email": ""}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])

    @patch("api.signout_views.get_adapter")
    def test_signout_unlock_success_and_replay_is_denied(self, get_adapter):
        adapter = get_adapter.return_value
        adapter.generate_login_code.return_value = "123456"
        adapter.send_mail.return_value = None
        request_url = reverse("api_signout_request_code", args=[self.config.id])
        requested = self.client.post(
            request_url,
            data=json.dumps({"email": self.user.email}),
            content_type="application/json",
        )
        self.assertEqual(requested.status_code, 200)
        cache_key = _otp_cache_key(self.config, self.user.email)
        url = reverse("api_signout_unlock", args=[self.config.id])
        response = self.client.post(
            url,
            data=json.dumps({"email": self.user.email, "code": "123456"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        cookie_name = f"signout_unlocked_{self.config.id}"
        cookie_value = response.cookies[cookie_name].value
        self.assertNotEqual(cookie_value, "1")
        self.assertTrue(
            _is_unlocked(
                SimpleNamespace(COOKIES={cookie_name: cookie_value}), self.config
            )
        )
        self.assertEqual(response.cookies[cookie_name]["max-age"], 8 * 60 * 60)
        cache_record = caches["security"].get(cache_key)
        self.assertNotIn("code", cache_record)
        self.assertEqual(cache_record["code_hash"], _hash_unlock_code("123456"))
        replay = self.client.post(
            url,
            data=json.dumps({"email": self.user.email, "code": "123456"}),
            content_type="application/json",
        )
        self.assertEqual(replay.status_code, 403)

    @patch("api.signout_views.get_adapter")
    def test_signout_unlock_invalid_code(self, get_adapter):
        adapter = get_adapter.return_value
        adapter.generate_login_code.return_value = "123456"
        adapter.send_mail.return_value = None
        requested = self.client.post(
            reverse("api_signout_request_code", args=[self.config.id]),
            data=json.dumps({"email": self.user.email}),
            content_type="application/json",
        )
        self.assertEqual(requested.status_code, 200)
        url = reverse("api_signout_unlock", args=[self.config.id])
        response = self.client.post(
            url,
            data=json.dumps({"email": self.user.email, "code": "654321"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()["success"])
        self.assertNotIn(f"signout_unlocked_{self.config.pk}", response.cookies)

    def test_signout_lock_clears_cookie(self):
        cookie_name = f"signout_unlocked_{self.config.pk}"
        _unlock(self.client, self.config.pk)
        url = reverse("api_signout_lock", args=[self.config.pk])
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        if cookie_name in response.cookies:
            self.assertEqual(response.cookies[cookie_name].value, "")

    def test_signout_page_locked_renders_unlock_form(self):
        url = reverse("digital_signout", args=[self.config.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Unlock Sign-out Station")
        self.assertContains(response, "unlockEmail")
        self.assertContains(response, "requestCodeBtn")

    def test_signout_direct_unlock_when_authenticated_mentor(self):
        mentor_user = make_mentor_user()
        UserOrganizationMembership.objects.get_or_create(
            user=mentor_user,
            organization=self.program.organization,
            role="Mentor",
            defaults={"is_active": True},
        )
        self.client.force_login(mentor_user)
        url = reverse("digital_signout", args=[self.config.pk])
        response = self.client.post(url, {"action": "direct_unlock"})
        self.assertEqual(response.status_code, 302)
        cookie_name = f"signout_unlocked_{self.config.pk}"
        cookie_value = self.client.cookies[cookie_name].value
        self.assertNotEqual(cookie_value, "1")
        self.assertTrue(
            _is_unlocked(
                SimpleNamespace(COOKIES={cookie_name: cookie_value}), self.config
            )
        )

    def test_signout_direct_unlock_denied_for_unauthenticated_or_parent(self):
        parent_user = make_parent_user()
        self.client.force_login(parent_user)
        url = reverse("digital_signout", args=[self.config.pk])
        self.client.post(url, {"action": "direct_unlock"})
        cookie_name = f"signout_unlocked_{self.config.pk}"
        self.assertNotIn(cookie_name, self.client.cookies)

    def test_signout_direct_lock_action(self):
        cookie_name = f"signout_unlocked_{self.config.pk}"
        _unlock(self.client, self.config.pk)
        url = reverse("digital_signout", args=[self.config.pk])
        response = self.client.post(url, {"action": "lock"})
        self.assertEqual(response.status_code, 302)
        cookie = self.client.cookies.get(cookie_name)
        self.assertTrue(cookie is None or not cookie.value)


@override_settings(FILE_ENCRYPTION_KEY=TEST_FILE_KEY, TOSEND_API_KEY=TEST_TOSEND_KEY)
class DigitalSignoutSignatureEncryptionAndEndpointTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.program = make_program("Signout Sig Program")
        self.config = DigitalSignoutConfig.objects.create(
            label="Sig Station", program=self.program
        )
        self.student = make_student(preferred_first_name="Ada", last_name="Lovelace")
        Enrollment.objects.create(student=self.student, program=self.program)

        from attendance.signout_views import _upload_signature_bytes

        self.signout = DigitalSignout(
            program=self.program,
            config=self.config,
            student=self.student,
            signed_by_name="Jane Guardian",
        )
        _upload_signature_bytes(self.signout, TINY_PNG)
        self.signout.save()

        self.lead_user = make_lead_mentor_user()
        self.mentor_user = make_mentor_user()
        self.parent_user = make_parent_user()

        self.url = reverse(
            "program_digital_signout_signature",
            kwargs={"program_id": self.program.pk, "pk": self.signout.pk},
        )

    def test_signature_file_is_encrypted_on_storage(self):
        from django.core.files.storage import default_storage

        with default_storage.open(self.signout.signature.name, "rb") as fh:
            raw_bytes = fh.read()
        self.assertNotEqual(raw_bytes, TINY_PNG)

        with self.signout.signature.open("rb") as fh:
            decrypted = fh.read()
        self.assertEqual(decrypted, TINY_PNG)

    def test_signature_view_unauthenticated_redirected(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

    def test_signature_view_lead_mentor_access(self):
        self.client.force_login(self.lead_user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertEqual(b"".join(response.streaming_content), TINY_PNG)

    def test_signature_view_mentor_access(self):
        self.client.force_login(self.mentor_user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertEqual(b"".join(response.streaming_content), TINY_PNG)

    def test_signature_view_parent_denied(self):
        self.client.force_login(self.parent_user)
        response = self.client.get(self.url)
        self.assertIn(response.status_code, (302, 403))

    def test_program_digital_signout_page_defers_signatures_until_selected(self):
        self.client.force_login(self.lead_user)
        url = reverse("program_digital_signout", args=[self.program.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ada Lovelace")
        self.assertContains(response, "Jane Guardian")
        self.assertContains(response, f'href="{self.url}"')
        self.assertContains(response, "View signature")
        self.assertNotContains(response, f'src="{self.url}"')

    def test_program_digital_signout_page_without_signature_has_no_link(self):
        self.signout.signature = ""
        self.signout.save(update_fields=["signature"])
        self.client.force_login(self.lead_user)
        response = self.client.get(
            reverse("program_digital_signout", args=[self.program.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Jane Guardian")
        self.assertNotContains(response, f'href="{self.url}"')
