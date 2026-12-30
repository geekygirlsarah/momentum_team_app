"""Kiosk tests: config model, page views, unlock endpoint, OTP unlock, proxy tap/lookup."""

import json
import secrets
from datetime import datetime, timedelta
from datetime import timezone as datetime_timezone
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.core import signing
from django.core.cache import caches
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from attendance.kiosk_utils import (
    _hash_unlock_code,
    _otp_cache_key,
    _otp_ready_cache_key,
)
from attendance.models import AttendanceEvent, AttendanceSession, KioskConfig, RFIDCard
from organizations.models import UserOrganizationMembership
from programs.models import Adult, Enrollment, Program, ProgramFeature, Student

from .base import make_client, make_program, scoped_test_login


def _set_unlocked_cookie(client, kiosk):
    client.cookies[f"kiosk_unlocked_{kiosk.pk}"] = signing.dumps(
        {"kiosk_id": kiosk.pk, "organization_id": kiosk.organization_id},
        salt="attendance.kiosk_unlock",
    )


class KioskConfigModelTests(TestCase):
    def setUp(self):
        self.program = make_program()

    def test_kiosk_config_str(self):
        config = KioskConfig.objects.create(
            label="Build Space Kiosk", program=self.program
        )
        self.assertIn("Build Space Kiosk", str(config))

    def test_kiosk_config_defaults(self):
        config = KioskConfig.objects.create(label="Kiosk", program=self.program)
        self.assertTrue(config.is_active)

    def test_kiosk_config_requires_label_and_program(self):
        with self.assertRaises(Exception):
            KioskConfig.objects.create(label="X")


class KioskPageViewTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.program = make_program()
        self.kiosk_config = KioskConfig.objects.create(
            label="Main Kiosk", program=self.program
        )

    def test_kiosk_page_is_public(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        response = self.client.get(url)
        self.assertNotEqual(response.status_code, 302)
        self.assertEqual(response.status_code, 200)

    def test_kiosk_page_no_api_key_in_response(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "X-API-KEY")

    def test_kiosk_page_contains_program_id(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, str(self.program.pk))

    def test_inactive_kiosk_not_accessible(self):
        self.kiosk_config.is_active = False
        self.kiosk_config.save()
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        response = self.client.get(url)
        self.assertIn(response.status_code, [302, 404])

    def test_nonexistent_kiosk_not_accessible(self):
        url = reverse("kiosk_signin", args=[99999])
        response = self.client.get(url)
        self.assertIn(response.status_code, [302, 404])

    def test_locked_kiosk_shows_unlock_form(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Unlock Kiosk", content)

    def test_unlocked_kiosk_shows_signin_ui(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("autofocus", content)

    def test_kiosk_page_has_guest_section_when_unlocked(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertTrue(
            "visitor" in content.lower() or "guest" in content.lower(),
            "Kiosk page should have a guest/visitor section",
        )

    def test_kiosk_toast_container_positioned_at_bottom(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn("position-fixed top-0 start-50", content)
        self.assertIn("position-fixed bottom-0", content)

    def test_kiosk_page_reminds_students_to_use_member_section(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(f"{self.program.organization.name} student", content)
        self.assertIn("Members side", content)

    def test_kiosk_page_explains_name_requirements_and_ambiguous_matches(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        content = response.content.decode()
        self.assertIn("type your first and last name", content)
        self.assertIn("No exact member match found.", content)
        self.assertIn("at least two parts", content)
        self.assertIn(
            "This name matches multiple members. Please ask a mentor for help.",
            content,
        )

    def test_kiosk_page_focuses_member_input_after_guest_signin(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("memberInput", content)

    def test_kiosk_enter_key_wired_to_member_signin(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(
            'memberInput.addEventListener("keydown"',
            content,
            "Pressing Enter in the member name field should trigger sign-in",
        )

    def test_kiosk_enter_key_wired_to_guest_signin(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(
            'guestInput.addEventListener("keydown"',
            content,
            "Pressing Enter in the guest name field should trigger sign-in",
        )

    def test_kiosk_enter_key_wired_to_guest_team_number_signin(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(
            'guestTeamInput.addEventListener("keydown"',
            content,
            "Pressing Enter in the guest team number field should trigger sign-in",
        )

    def test_kiosk_page_has_two_column_layout(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("col-md-6", content)
        self.assertIn("MEMBER SIGN-IN", content)
        self.assertIn("VISITOR / GUEST", content)

    def test_kiosk_page_has_no_tabs(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn("nav-tabs", content)
        self.assertNotIn('data-bs-toggle="tab"', content)

    def test_kiosk_page_has_flash_overlay(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("flashOverlay", content)
        self.assertIn("flash-icon", content)
        self.assertIn("flash-message", content)

    def test_kiosk_page_has_rfid_detection_on_visitor_input(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("guestInput", content)
        self.assertIn("0-9a-fA-F", content)

    def test_kiosk_detects_short_decimal_rfid_not_just_long_hex(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("^[0-9]+$", content)
        self.assertIn("val.length >= 3", content)

    def test_kiosk_member_not_found_shows_red_flash(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(
            'showFlash("RFID card not recognized',
            content,
            "An unrecognized RFID should trigger the full-screen red flash, "
            "not just the bottom toast.",
        )
        self.assertIn(
            "showFlash(noMatchMessage, false);",
            content,
            "An unmatched member name should explain the exact-match requirement in the full-screen red flash.",
        )
        self.assertIn("No exact member match found.", content)

    def test_kiosk_page_has_show_flash_function(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("showFlash", content)

    def test_kiosk_modal_focus_restoration(self):
        """Test that focus is properly restored to member input after closing Who's Here modal"""
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # Check that the JavaScript code for modal focus restoration exists
        self.assertIn("whoIsHereModal._element.addEventListener", content)
        self.assertIn("memberInput.focus()", content)

    def test_kiosk_page_has_correct_modal_focus_handling(self):
        """Test that the kiosk page has correct focus handling for the Who's Here modal"""
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()

        # Verify the JavaScript that handles modal closing and focus restoration
        # This should ensure the member input gets focused after modal closes
        expected_js = (
            "whoIsHereModal._element.addEventListener('hidden.bs.modal', function () {"
        )
        self.assertIn(expected_js, content)

        # Verify it focuses the member input field
        self.assertIn(
            'var memberInput = document.getElementById("memberInput")', content
        )
        self.assertIn("memberInput.focus()", content)

    def test_kiosk_page_member_column_has_rfid_hint(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("RFID", content)
        self.assertIn("memberInput", content)

    def test_kiosk_page_visitor_column_has_member_warning(self):
        url = reverse("kiosk_signin", args=[self.kiosk_config.pk])
        _set_unlocked_cookie(self.client, self.kiosk_config)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn(f"{self.program.organization.name} student", content)
        self.assertIn("Members side", content)


@override_settings(
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "kiosk-unlock-tests",
        },
        "security": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "kiosk-unlock-security-tests",
        },
    }
)
class KioskUnlockEndpointTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        caches["security"].clear()
        User = get_user_model()
        self.client = Client()
        self.program = make_program()
        self.kiosk_config = KioskConfig.objects.create(
            label="Unlock Test Kiosk", program=self.program
        )
        self.user = User.objects.create_user(
            username="mentor@example.com",
            email="mentor@example.com",
            password="TestPass123!",  # nosec B106
        )
        Adult.objects.create(
            organization=self.kiosk_config.organization,
            user=self.user,
            legal_first_name="Mentor",
            last_name="Test",
            is_mentor=True,
            mentor_active=True,
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.user,
            organization=self.kiosk_config.organization,
            role="Mentor",
            defaults={"is_active": True},
        )

    def test_unlock_with_valid_credentials_sets_cookie(self):
        cache_key = _otp_cache_key(self.kiosk_config, "mentor@example.com")
        nonce = secrets.token_urlsafe(16)
        caches["security"].set(
            cache_key,
            {
                "code_hash": _hash_unlock_code("654321"),
                "nonce": nonce,
                "user_id": self.user.pk,
            },
            600,
        )
        caches["security"].set(
            _otp_ready_cache_key(self.kiosk_config, "mentor@example.com", nonce),
            True,
            600,
        )
        url = reverse("api_kiosk_unlock", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"email": "mentor@example.com", "code": "654321"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get("success"))
        cookie_name = f"kiosk_unlocked_{self.kiosk_config.pk}"
        self.assertIn(cookie_name, response.cookies)

    def test_unlock_with_invalid_credentials_returns_error(self):
        url = reverse("api_kiosk_unlock", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"email": "mentor@example.com", "code": "WrongCode"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        data = response.json()
        self.assertFalse(data.get("success"))

    def test_lock_clears_cookie(self):
        cookie_name = f"kiosk_unlocked_{self.kiosk_config.pk}"
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lock", args=[self.kiosk_config.pk])
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get("success"))
        if cookie_name in response.cookies:
            self.assertEqual(response.cookies[cookie_name].value, "")


class KioskIndexTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.program = make_program()

    def test_kiosk_index_lists_active_kiosks(self):
        KioskConfig.objects.create(
            label="Active Kiosk", program=self.program, is_active=True
        )
        response = self.client.get(reverse("kiosk_index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Active Kiosk")

    def test_kiosk_index_excludes_inactive_kiosks(self):
        KioskConfig.objects.create(
            label="Inactive Kiosk", program=self.program, is_active=False
        )
        response = self.client.get(reverse("kiosk_index"))
        self.assertNotContains(response, "Inactive Kiosk")

    def test_kiosk_index_excludes_programs_without_attendance(self):
        from programs.models import Program

        other_program = Program.objects.create(name="No Attendance Program")
        KioskConfig.objects.create(
            label="Ghost Kiosk", program=other_program, is_active=True
        )
        response = self.client.get(reverse("kiosk_index"))
        self.assertNotContains(response, "Ghost Kiosk")


@override_settings(
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "kiosk-otp-tests",
        },
        "security": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "kiosk-otp-security-tests",
        },
    }
)
class KioskOTPUntockTests(TestCase):
    def setUp(self):
        caches["security"].clear()
        self.client = Client()
        self.program = make_program("OTP Program")
        self.kiosk = KioskConfig.objects.create(label="OTP Kiosk", program=self.program)
        from django.contrib.auth import get_user_model

        User = get_user_model()
        self.user = User.objects.create_user(
            username="mentor@andrew.cmu.edu",
            email="mentor@andrew.cmu.edu",
        )
        self.mentor = Adult.objects.create(
            organization=self.kiosk.organization,
            user=self.user,
            legal_first_name="Mentor",
            last_name="Joe",
            andrew_email="mentor@andrew.cmu.edu",
            is_mentor=True,
            mentor_active=True,
        )
        UserOrganizationMembership.objects.get_or_create(
            user=self.user,
            organization=self.kiosk.organization,
            role="Mentor",
            defaults={"is_active": True},
        )

    def test_kiosk_request_code_success(self):
        url = reverse("api_kiosk_request_code", args=[self.kiosk.id])
        response = self.client.post(
            url,
            data=json.dumps({"email": "mentor@andrew.cmu.edu"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        cache_key = _otp_cache_key(self.kiosk, "mentor@andrew.cmu.edu")
        cache_record = caches["security"].get(cache_key)
        self.assertIsNotNone(cache_record)
        self.assertNotIn("code", cache_record)
        self.assertEqual(len(cache_record["code_hash"]), 64)

    def test_kiosk_request_code_unauthorized_email(self):
        url = reverse("api_kiosk_request_code", args=[self.kiosk.id])
        response = self.client.post(
            url,
            data=json.dumps({"email": "unknown@example.com"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()["success"])

    def test_kiosk_unlock_success(self):
        cache_key = _otp_cache_key(self.kiosk, "mentor@andrew.cmu.edu")
        nonce = secrets.token_urlsafe(16)
        caches["security"].set(
            cache_key,
            {
                "code_hash": _hash_unlock_code("123456"),
                "nonce": nonce,
                "user_id": self.user.pk,
            },
            600,
        )
        caches["security"].set(
            _otp_ready_cache_key(self.kiosk, "mentor@andrew.cmu.edu", nonce),
            True,
            600,
        )
        url = reverse("api_kiosk_unlock", args=[self.kiosk.id])
        response = self.client.post(
            url,
            data=json.dumps({"email": "mentor@andrew.cmu.edu", "code": "123456"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])
        cookie_name = f"kiosk_unlocked_{self.kiosk.id}"
        payload = signing.loads(
            response.cookies[cookie_name].value, salt="attendance.kiosk_unlock"
        )
        self.assertEqual(payload["kiosk_id"], self.kiosk.id)
        self.assertEqual(payload["organization_id"], self.kiosk.organization_id)
        self.assertIsNotNone(caches["security"].get(f"{cache_key}_redeeming_{nonce}"))

    def test_kiosk_unlock_invalid_code(self):
        cache_key = _otp_cache_key(self.kiosk, "mentor@andrew.cmu.edu")
        caches["security"].set(
            cache_key,
            {
                "code_hash": _hash_unlock_code("123456"),
                "nonce": secrets.token_urlsafe(16),
                "user_id": self.user.pk,
                "ready": True,
            },
            600,
        )
        url = reverse("api_kiosk_unlock", args=[self.kiosk.id])
        response = self.client.post(
            url,
            data=json.dumps({"email": "mentor@andrew.cmu.edu", "code": "wrong"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()["success"])


class KioskProxyTapTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.program = make_program()
        self.kiosk_config = KioskConfig.objects.create(
            label="Tap Test Kiosk", program=self.program
        )

    def test_mentor_signout_reports_program_week_hours(self):
        now = datetime(2026, 11, 10, 12, tzinfo=datetime_timezone.utc)
        mentor = Adult.objects.create(
            legal_first_name="Test", last_name="Mentor", is_mentor=True
        )
        other_program = make_program(name="Other program")
        for program, check_in, minutes in [
            (self.program, now - timedelta(days=1), 90),
            (self.program, now - timedelta(days=8), 600),
            (other_program, now - timedelta(days=1), 600),
        ]:
            AttendanceSession.objects.create(
                program=program,
                adult=mentor,
                check_in=check_in,
                check_out=check_in + timedelta(minutes=minutes),
                duration_minutes=minutes,
            )
        AttendanceSession.objects.create(
            program=self.program, adult=mentor, check_in=now - timedelta(hours=1)
        )
        _set_unlocked_cookie(self.client, self.kiosk_config)
        with patch("django.utils.timezone.now", return_value=now):
            response = self.client.post(
                reverse("api_kiosk_tap", args=[self.kiosk_config.pk]),
                data=json.dumps({"adult_id": mentor.pk}),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["event_type"], "OUT")
        self.assertEqual(response.json()["week_hours"], 2.5)
        self.assertNotIn("session_hours", response.json())

    def test_visitor_signout_does_not_report_hours(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        for _ in range(2):
            response = self.client.post(
                url,
                data=json.dumps({"visitor_name": "Test Visitor"}),
                content_type="application/json",
            )
        self.assertEqual(response.json()["event_type"], "OUT")
        self.assertNotIn("week_hours", response.json())
        self.assertNotIn("session_hours", response.json())

    def test_tap_without_cookie_returns_403(self):
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"visitor_name": "Test Visitor"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_tap_with_cookie_records_attendance(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"visitor_name": "Test Visitor"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("event_type", data)

    def test_tap_with_cookie_returns_event_type(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"visitor_name": "Jane Doe"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn(data["event_type"], ["IN", "OUT"])

    def test_tap_rejects_visitor_name_with_only_one_part(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"visitor_name": "Taylor"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("at least two parts", response.json()["error"])
        self.assertFalse(AttendanceEvent.objects.exists())

    def test_tap_rejects_non_string_visitor_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"visitor_name": ["Taylor", "Smith"]}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(AttendanceEvent.objects.exists())

    def test_tap_accepts_visitor_with_multipart_surname(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"visitor_name": "Taylor van Buren"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(AttendanceEvent.objects.get().visitor_name, "Taylor van Buren")


class KioskProxyLookupTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.program = make_program()
        self.kiosk_config = KioskConfig.objects.create(
            label="Lookup Test Kiosk", program=self.program
        )
        self.student = Student.objects.create(legal_first_name="Bob", last_name="Jones")
        Enrollment.objects.create(
            student=self.student, program=self.program, active=True
        )
        self.rfid = RFIDCard.objects.create(uid="RFID999", student=self.student)

    def test_lookup_without_cookie_returns_403(self):
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "Bob"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"], "Kiosk is locked.")

    def test_lookup_with_cookie_by_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "Bob Jones"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("students", data)
        self.assertGreaterEqual(len(data["students"]), 1)

    def test_lookup_does_not_match_student_by_first_name_only(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "Bob"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["students"], [])

    def test_lookup_requires_exact_student_first_and_last_names(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        for name in ("Bobby Jones", "Bob Jonesy", "Bob Smith"):
            with self.subTest(name=name):
                response = self.client.get(url, {"name": name})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["students"], [])

    def test_lookup_student_name_match_is_case_insensitive(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "bOB jONES"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [person["id"] for person in response.json()["students"]],
            [self.student.pk],
        )

    def test_lookup_student_matches_multi_part_last_name(self):
        student = Student.objects.create(
            legal_first_name="Ana", last_name="van der Meer"
        )
        Enrollment.objects.create(student=student, program=self.program, active=True)
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "ANA VAN DER MEER"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [person["id"] for person in response.json()["students"]], [student.pk]
        )

    def test_lookup_returns_all_duplicate_exact_student_matches(self):
        duplicate = Student.objects.create(legal_first_name="Bob", last_name="Jones")
        Enrollment.objects.create(student=duplicate, program=self.program, active=True)
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "Bob Jones"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {person["id"] for person in response.json()["students"]},
            {self.student.pk, duplicate.pk},
        )

    def test_lookup_with_cookie_by_rfid(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"rfid": "RFID999"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("students", data)
        self.assertEqual(len(data["students"]), 1)
        self.assertEqual(data["students"][0]["id"], self.student.id)

    def test_lookup_no_params_returns_empty(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["students"], [])

    def test_lookup_by_student_preferred_name(self):
        student = Student.objects.create(
            legal_first_name="Barbara", preferred_first_name="Babs", last_name="Smith"
        )
        Enrollment.objects.create(student=student, program=self.program, active=True)
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "bABS sMITH"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        ids = [s["id"] for s in data["students"]]
        self.assertIn(student.id, ids)

    def test_lookup_by_student_legal_name(self):
        student = Student.objects.create(
            legal_first_name="Barbara", preferred_first_name="Babs", last_name="Smith"
        )
        Enrollment.objects.create(student=student, program=self.program, active=True)
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "bARBARA sMITH"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        ids = [s["id"] for s in data["students"]]
        self.assertIn(student.id, ids)

    def test_lookup_by_mentor_preferred_name(self):
        mentor = Adult.objects.create(
            legal_first_name="Robert",
            preferred_first_name="Bobby",
            last_name="Martin",
            is_mentor=True,
        )
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "Bobby Martin"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        ids = [s["id"] for s in data["students"]]
        self.assertIn(mentor.id, ids)

    def test_lookup_by_mentor_legal_name(self):
        mentor = Adult.objects.create(
            preferred_first_name="Robert",
            legal_first_name="Rob",
            last_name="Martin",
            is_mentor=True,
        )
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "Robert Martin"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        ids = [s["id"] for s in data["students"]]
        self.assertIn(mentor.id, ids)


class KioskConfigSettingsTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        User = get_user_model()
        self.user = User.objects.create_user(
            username="leadmentor@example.com",
            email="leadmentor@example.com",
            password="TestPass123!",  # nosec B106
        )
        group, _ = Group.objects.get_or_create(name="LeadMentor")
        self.user.groups.add(group)
        self.program = make_program()
        UserOrganizationMembership.objects.get_or_create(
            user=self.user,
            organization=self.program.organization,
            defaults={"role": "LeadMentor", "is_active": True},
        )
        self.client = Client()
        scoped_test_login(self.client, self.user)

    def test_kiosk_configs_shown_in_settings(self):
        response = self.client.get("/programs/settings/?tab=kiosk_configs")
        self.assertEqual(response.status_code, 200)

    def test_add_kiosk_config(self):
        response = self.client.post(
            reverse("portal_kiosk"),
            {
                "action": "add_kiosk_config",
                "label": "New Kiosk",
                "program_id": self.program.pk,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(KioskConfig.objects.filter(label="New Kiosk").exists())

    def test_delete_kiosk_config(self):
        config = KioskConfig.objects.create(label="Delete Me", program=self.program)
        response = self.client.post(
            reverse("portal_kiosk"),
            {
                "action": "delete_kiosk_config",
                "kiosk_config_id": config.pk,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(KioskConfig.objects.filter(pk=config.pk).exists())

    def test_toggle_kiosk_config_active(self):
        config = KioskConfig.objects.create(
            label="Toggle Me", program=self.program, is_active=True
        )
        response = self.client.post(
            reverse("portal_kiosk"),
            {
                "action": "toggle_kiosk_config",
                "kiosk_config_id": config.pk,
            },
        )
        self.assertEqual(response.status_code, 302)
        config.refresh_from_db()
        self.assertFalse(config.is_active)


class KioskFirstNameTests(TestCase):
    """Kiosk API tap/lookup responses should return first-name-only for
    students and mentors, but the who-is-here screen returns full names for
    everyone (in case of emergencies)."""

    def setUp(self):
        self.client = Client()
        self.program = make_program()
        self.kiosk_config = KioskConfig.objects.create(
            label="Name Test Kiosk", program=self.program
        )

        self.student = Student.objects.create(
            legal_first_name="Ada",
            preferred_first_name="Ada",
            last_name="Lovelace",
        )
        Enrollment.objects.create(
            student=self.student, program=self.program, active=True
        )
        self.mentor = Adult.objects.create(
            legal_first_name="Robert",
            preferred_first_name="Bobby",
            last_name="Martin",
            is_mentor=True,
        )
        self.rfid_student = RFIDCard.objects.create(
            uid="RFID-STU-001", student=self.student
        )

    # ── tap endpoint ───────────────────────────────────────────────────

    def test_tap_student_returns_first_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"student_id": self.student.pk}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["student"], "Ada")

    def test_tap_student_uses_first_name_over_legal(self):
        self.student.preferred_first_name = "Addy"
        self.student.save()
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"student_id": self.student.pk}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["student"], "Addy")

    def test_tap_student_without_first_name_uses_legal(self):
        self.student.preferred_first_name = None
        self.student.save()
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"student_id": self.student.pk}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["student"], "Ada")

    def test_tap_student_by_rfid_returns_first_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"rfid_uid": "RFID-STU-001"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["student"], "Ada")

    def test_tap_mentor_returns_preferred_first_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"adult_id": self.mentor.pk}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["student"], "Bobby")

    def test_tap_mentor_without_preferred_uses_first_name(self):
        self.mentor.preferred_first_name = None
        self.mentor.save()
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"adult_id": self.mentor.pk}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["student"], "Robert")

    def test_tap_visitor_returns_full_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        response = self.client.post(
            url,
            data=json.dumps({"visitor_name": "Jane Doe"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["student"], "Jane Doe")

    # ── lookup endpoint ────────────────────────────────────────────────

    def test_lookup_student_requires_full_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "Ada"})
        data = response.json()
        self.assertEqual(data["students"], [])

    def test_lookup_student_by_rfid_returns_first_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"rfid": "RFID-STU-001"})
        data = response.json()
        self.assertEqual(data["students"][0]["name"], "Ada")

    def test_lookup_mentor_returns_preferred_first_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "Bobby Martin"})
        data = response.json()
        mentors = [person for person in data["students"] if person["type"] == "mentor"]
        self.assertEqual([person["id"] for person in mentors], [self.mentor.pk])
        self.assertEqual(mentors[0]["name"], "Bobby")

    def test_lookup_mentor_requires_exact_full_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        for name in ("Bobby", "Bobby Mart", "Bobby Martinson", "Robert Smith"):
            with self.subTest(name=name):
                response = self.client.get(url, {"name": name})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["students"], [])

    def test_lookup_mentor_matches_legal_first_name_case_insensitively(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "rOBERT mARTIN"})
        mentors = [
            person
            for person in response.json()["students"]
            if person["type"] == "mentor"
        ]
        self.assertEqual([person["id"] for person in mentors], [self.mentor.pk])

    def test_lookup_mentor_matches_multipart_last_name(self):
        self.mentor.last_name = "van der Meer"
        self.mentor.save()
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "bOBBY VAN DER MEER"})
        mentors = [
            person
            for person in response.json()["students"]
            if person["type"] == "mentor"
        ]
        self.assertEqual([person["id"] for person in mentors], [self.mentor.pk])

    def test_lookup_mentor_without_preferred_requires_full_legal_name(self):
        self.mentor.preferred_first_name = None
        self.mentor.save()
        _set_unlocked_cookie(self.client, self.kiosk_config)
        url = reverse("api_kiosk_lookup", args=[self.kiosk_config.pk])
        response = self.client.get(url, {"name": "Robert"})
        self.assertEqual(response.json()["students"], [])
        response = self.client.get(url, {"name": "Robert Martin"})
        mentors = [
            person
            for person in response.json()["students"]
            if person["type"] == "mentor"
        ]
        self.assertEqual([person["id"] for person in mentors], [self.mentor.pk])

    # ── who-is-here endpoint ───────────────────────────────────────────

    def test_who_is_here_student_returns_full_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        tap_url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        self.client.post(
            tap_url,
            data=json.dumps({"student_id": self.student.pk}),
            content_type="application/json",
        )
        url = reverse("api_kiosk_who_is_here", args=[self.kiosk_config.pk])
        response = self.client.get(url)
        data = response.json()
        names = [p["name"] for p in data["people"]]
        self.assertIn("Ada Lovelace", names)

    def test_who_is_here_mentor_returns_full_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        tap_url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        self.client.post(
            tap_url,
            data=json.dumps({"adult_id": self.mentor.pk}),
            content_type="application/json",
        )
        url = reverse("api_kiosk_who_is_here", args=[self.kiosk_config.pk])
        response = self.client.get(url)
        data = response.json()
        names = [p["name"] for p in data["people"]]
        self.assertIn("Bobby Martin", names)

    def test_who_is_here_visitor_returns_full_name(self):
        _set_unlocked_cookie(self.client, self.kiosk_config)
        tap_url = reverse("api_kiosk_tap", args=[self.kiosk_config.pk])
        self.client.post(
            tap_url,
            data=json.dumps({"visitor_name": "Jane Doe"}),
            content_type="application/json",
        )
        url = reverse("api_kiosk_who_is_here", args=[self.kiosk_config.pk])
        response = self.client.get(url)
        data = response.json()
        names = [p["name"] for p in data["people"]]
        self.assertIn("Jane Doe", names)
