from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from organizations.models import Organization, UserOrganizationMembership
from programs.action_item_utils import (
    action_item_completion_roster,
    action_item_email_recipients,
    action_item_recipients,
    visible_action_items_for_user,
)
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
from programs.utils.notice_email import send_notice_email


class ActionItemModelTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Robotics One", slug="robotics-one"
        )
        self.other_organization = Organization.objects.create(
            name="Robotics Two", slug="robotics-two"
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
        self.student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Ada",
            last_name="Lovelace",
        )

    def make_action_item(self, **kwargs):
        defaults = {
            "organization": self.organization,
            "title": "Register for FIRST",
            "description": "Please register your FIRST account.",
            "target_role": "student",
        }
        defaults.update(kwargs)
        return ActionItem.objects.create(**defaults)

    def test_str_returns_title(self):
        action_item = self.make_action_item(title="Finish the waiver")
        self.assertEqual(str(action_item), "Finish the waiver")

    def test_action_item_can_be_created_without_team_or_group(self):
        action_item = self.make_action_item()
        self.assertIsNone(action_item.target_team)
        self.assertIsNone(action_item.target_group)
        self.assertIsNone(action_item.email_sent_at)

    def test_action_item_can_target_a_single_team(self):
        action_item = self.make_action_item(target_team=self.team)
        self.assertEqual(action_item.target_team, self.team)

    def test_action_item_can_target_a_single_group(self):
        action_item = self.make_action_item(target_group=self.group)
        self.assertEqual(action_item.target_group, self.group)

    def test_action_item_cannot_target_both_team_and_group(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_action_item(target_team=self.team, target_group=self.group)

    def test_team_scoping_is_rejected_for_mentor_role(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_action_item(target_role="mentor", target_team=self.team)

    def test_group_scoping_is_rejected_for_lead_mentor_role(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_action_item(
                    target_role="lead_mentor", target_group=self.group
                )

    def test_team_scoping_is_allowed_for_parent_role(self):
        action_item = self.make_action_item(target_role="parent", target_team=self.team)
        self.assertEqual(action_item.target_role, "parent")
        self.assertEqual(action_item.target_team, self.team)

    def test_full_clean_rejects_team_and_group_together(self):
        action_item = ActionItem(
            organization=self.organization,
            title="Register for FIRST",
            description="Please register your FIRST account.",
            target_role="student",
            target_team=self.team,
            target_group=self.group,
        )
        with self.assertRaises(ValidationError):
            action_item.full_clean()

    def test_full_clean_rejects_team_scoping_for_mentor_role(self):
        action_item = ActionItem(
            organization=self.organization,
            title="Register for FIRST",
            description="Please register your FIRST account.",
            target_role="mentor",
            target_team=self.team,
        )
        with self.assertRaises(ValidationError):
            action_item.full_clean()

    def test_clean_rejects_team_from_another_organization(self):
        other_team = Team.objects.create(
            organization=self.other_organization, team_type="FRC", number=2
        )
        action_item = ActionItem(
            organization=self.organization,
            title="Register for FIRST",
            description="Please register your FIRST account.",
            target_role="student",
            target_team=other_team,
        )
        with self.assertRaises(ValidationError):
            action_item.clean()

    def test_clean_rejects_group_from_another_organization(self):
        other_program = Program.objects.create(
            organization=self.other_organization, name="Other Season"
        )
        other_group = Group.objects.create(
            organization=self.other_organization,
            name="Other Outreach",
            program=other_program,
        )
        action_item = ActionItem(
            organization=self.organization,
            title="Register for FIRST",
            description="Please register your FIRST account.",
            target_role="student",
            target_group=other_group,
        )
        with self.assertRaises(ValidationError):
            action_item.clean()


class ActionItemCompletionModelTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Robotics One", slug="robotics-one"
        )
        self.other_organization = Organization.objects.create(
            name="Robotics Two", slug="robotics-two"
        )
        self.student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Ada",
            last_name="Lovelace",
        )
        self.other_student = Student.objects.create(
            organization=self.other_organization,
            legal_first_name="Grace",
            last_name="Hopper",
        )
        User = get_user_model()
        self.mentor_user = User.objects.create_user(username="mentor")
        self.action_item = ActionItem.objects.create(
            organization=self.organization,
            title="Register for FIRST",
            description="Please register your FIRST account.",
            target_role="student",
        )

    def test_completion_requires_exactly_one_recipient(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ActionItemCompletion.objects.create(action_item=self.action_item)

    def test_completion_rejects_both_student_and_user(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ActionItemCompletion.objects.create(
                    action_item=self.action_item,
                    student=self.student,
                    user=self.mentor_user,
                )

    def test_completion_can_be_keyed_to_a_student(self):
        completion = ActionItemCompletion.objects.create(
            action_item=self.action_item,
            student=self.student,
        )
        self.assertEqual(completion.student, self.student)
        self.assertIsNone(completion.user)
        self.assertIn(self.student.display_name, str(completion))

    def test_completion_can_be_keyed_to_a_user(self):
        completion = ActionItemCompletion.objects.create(
            action_item=self.action_item,
            user=self.mentor_user,
        )
        self.assertEqual(completion.user, self.mentor_user)
        self.assertIsNone(completion.student)

    def test_duplicate_student_completion_is_rejected(self):
        ActionItemCompletion.objects.create(
            action_item=self.action_item,
            student=self.student,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ActionItemCompletion.objects.create(
                    action_item=self.action_item,
                    student=self.student,
                )

    def test_duplicate_user_completion_is_rejected(self):
        ActionItemCompletion.objects.create(
            action_item=self.action_item,
            user=self.mentor_user,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ActionItemCompletion.objects.create(
                    action_item=self.action_item,
                    user=self.mentor_user,
                )

    def test_clean_rejects_student_from_another_organization(self):
        completion = ActionItemCompletion(
            action_item=self.action_item,
            student=self.other_student,
        )
        with self.assertRaises(ValidationError):
            completion.clean()

    def test_full_clean_rejects_student_from_another_organization(self):
        completion = ActionItemCompletion(
            action_item=self.action_item,
            student=self.other_student,
        )
        with self.assertRaises(ValidationError):
            completion.full_clean()


class ActionItemRecipientResolutionTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Robotics One", slug="robotics-one"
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

        self.team_student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Ada",
            last_name="Lovelace",
        )
        Enrollment.objects.create(
            organization=self.organization,
            student=self.team_student,
            program=self.program,
            team=self.team,
            active=True,
        )
        self.group_student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Grace",
            last_name="Hopper",
        )
        Enrollment.objects.create(
            organization=self.organization,
            student=self.group_student,
            program=self.program,
            active=True,
        ).groups.add(self.group)
        self.unscoped_student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Hedy",
            last_name="Lamarr",
        )
        self.inactive_enrollment_student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Katherine",
            last_name="Johnson",
        )
        Enrollment.objects.create(
            organization=self.organization,
            student=self.inactive_enrollment_student,
            program=self.program,
            team=self.team,
            active=False,
        )

        User = get_user_model()
        self.mentor_user = User.objects.create_user(
            username="mentor", email="mentor@example.com"
        )
        UserOrganizationMembership.objects.create(
            user=self.mentor_user, organization=self.organization, role="Mentor"
        )
        self.inactive_mentor_user = User.objects.create_user(
            username="inactive-mentor", email="inactive-mentor@example.com"
        )
        membership = UserOrganizationMembership.objects.create(
            user=self.inactive_mentor_user,
            organization=self.organization,
            role="Mentor",
        )
        membership.is_active = False
        membership.save(update_fields=["is_active"])
        self.lead_user = User.objects.create_user(
            username="lead", email="lead@example.com"
        )
        UserOrganizationMembership.objects.create(
            user=self.lead_user, organization=self.organization, role="LeadMentor"
        )
        self.alumni_user = User.objects.create_user(
            username="alumni", email="alumni@example.com"
        )
        UserOrganizationMembership.objects.create(
            user=self.alumni_user, organization=self.organization, role="Alumni"
        )

    def make_action_item(self, **kwargs):
        defaults = {
            "organization": self.organization,
            "title": "Register for FIRST",
            "description": "Please register your FIRST account.",
            "target_role": "student",
        }
        defaults.update(kwargs)
        return ActionItem.objects.create(**defaults)

    def test_unscoped_student_role_matches_the_full_organization_audience(self):
        action_item = self.make_action_item()

        recipients = action_item_recipients(action_item)

        self.assertEqual(
            set(recipients["students"]),
            {
                self.team_student,
                self.group_student,
                self.unscoped_student,
                self.inactive_enrollment_student,
            },
        )
        self.assertFalse(recipients["users"].exists())

    def test_team_scoped_role_matches_only_actively_enrolled_students(self):
        action_item = self.make_action_item(target_team=self.team)

        recipients = action_item_recipients(action_item)

        self.assertEqual(set(recipients["students"]), {self.team_student})

    def test_group_scoped_role_matches_only_actively_enrolled_students(self):
        action_item = self.make_action_item(target_group=self.group)

        recipients = action_item_recipients(action_item)

        self.assertEqual(set(recipients["students"]), {self.group_student})

    def test_mentor_role_matches_only_active_mentor_memberships(self):
        action_item = self.make_action_item(target_role="mentor")

        recipients = action_item_recipients(action_item)

        self.assertEqual(set(recipients["users"]), {self.mentor_user})
        self.assertFalse(recipients["students"].exists())

    def test_lead_mentor_role_matches_only_lead_mentor_memberships(self):
        action_item = self.make_action_item(target_role="lead_mentor")

        recipients = action_item_recipients(action_item)

        self.assertEqual(set(recipients["users"]), {self.lead_user})

    def test_alumni_role_matches_only_alumni_memberships(self):
        action_item = self.make_action_item(target_role="alumni")

        recipients = action_item_recipients(action_item)

        self.assertEqual(set(recipients["users"]), {self.alumni_user})

    # -- Completion roster -------------------------------------------------

    def test_roster_for_team_scoped_item_only_lists_team_matched_students(self):
        action_item = self.make_action_item(target_team=self.team)

        roster = action_item_completion_roster(action_item)

        self.assertEqual({entry["recipient"] for entry in roster}, {self.team_student})
        self.assertFalse(roster[0]["is_completed"])
        self.assertIsNone(roster[0]["completed_by"])
        self.assertIsNone(roster[0]["completed_at"])

    def test_roster_for_group_scoped_item_only_lists_group_matched_students(self):
        action_item = self.make_action_item(target_group=self.group)

        roster = action_item_completion_roster(action_item)

        self.assertEqual({entry["recipient"] for entry in roster}, {self.group_student})

    def test_roster_annotates_completion_state_for_each_matched_recipient(self):
        action_item = self.make_action_item(target_role="mentor")
        ActionItemCompletion.objects.create(
            action_item=action_item,
            user=self.mentor_user,
            completed_by=self.lead_user,
        )

        roster = action_item_completion_roster(action_item)

        self.assertEqual(len(roster), 1)
        entry = roster[0]
        self.assertEqual(entry["recipient"], self.mentor_user)
        self.assertTrue(entry["is_completed"])
        self.assertEqual(entry["completed_by"], self.lead_user)
        self.assertIsNotNone(entry["completed_at"])


class ActionItemEmailRecipientTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Robotics One", slug="robotics-one"
        )
        self.student = Student.objects.create(
            organization=self.organization,
            legal_first_name="Ada",
            last_name="Lovelace",
            personal_email="ada@example.com",
        )
        self.opted_in_parent = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Grace",
            last_name="Lovelace",
            personal_email="grace@example.com",
            is_parent=True,
            email_updates=True,
            login_enabled=True,
        )
        AdultStudentRelationship.objects.create(
            organization=self.organization,
            adult=self.opted_in_parent,
            student=self.student,
        )
        self.opted_out_parent = Adult.objects.create(
            organization=self.organization,
            legal_first_name="Byron",
            last_name="Lovelace",
            personal_email="byron@example.com",
            is_parent=True,
            email_updates=False,
            login_enabled=True,
        )
        AdultStudentRelationship.objects.create(
            organization=self.organization,
            adult=self.opted_out_parent,
            student=self.student,
        )
        User = get_user_model()
        self.mentor_user = User.objects.create_user(
            username="mentor", email="mentor@example.com"
        )
        UserOrganizationMembership.objects.create(
            user=self.mentor_user, organization=self.organization, role="Mentor"
        )

    def test_student_role_notifies_the_student_and_opted_in_parents_only(self):
        action_item = ActionItem.objects.create(
            organization=self.organization,
            title="Register for FIRST",
            description="Please register your FIRST account.",
            target_role="student",
        )

        addresses = action_item_email_recipients(action_item)

        self.assertEqual(addresses, ["ada@example.com", "grace@example.com"])

    def test_parent_role_notifies_opted_in_parents_but_not_the_student(self):
        action_item = ActionItem.objects.create(
            organization=self.organization,
            title="Sign the permission slip",
            description="Please sign the attached permission slip.",
            target_role="parent",
        )

        addresses = action_item_email_recipients(action_item)

        self.assertEqual(addresses, ["grace@example.com"])

    def test_mentor_role_notifies_matched_users(self):
        action_item = ActionItem.objects.create(
            organization=self.organization,
            title="Review the schedule",
            description="Please review the updated schedule.",
            target_role="mentor",
        )

        addresses = action_item_email_recipients(action_item)

        self.assertEqual(addresses, ["mentor@example.com"])


class VisibleActionItemsForUserTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Robotics One", slug="robotics-one"
        )
        User = get_user_model()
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
        self.action_item = ActionItem.objects.create(
            organization=self.organization,
            title="Register for FIRST",
            description="Please register your FIRST account.",
            target_role="student",
        )

    def test_student_sees_their_own_action_item_as_incomplete(self):
        visible = visible_action_items_for_user(self.student_user, self.organization)

        self.assertEqual([item.pk for item in visible], [self.action_item.pk])
        self.assertFalse(visible[0].is_completed)
        self.assertEqual(visible[0].relevant_student, self.student)

    def test_linked_parent_sees_the_students_action_item(self):
        visible = visible_action_items_for_user(self.parent_user, self.organization)

        self.assertEqual([item.pk for item in visible], [self.action_item.pk])
        self.assertEqual(visible[0].relevant_student, self.student)

    def test_completion_by_the_student_is_also_visible_to_the_parent(self):
        ActionItemCompletion.objects.create(
            action_item=self.action_item,
            student=self.student,
            completed_by=self.student_user,
        )

        parent_view = visible_action_items_for_user(self.parent_user, self.organization)
        student_view = visible_action_items_for_user(
            self.student_user, self.organization
        )

        self.assertTrue(parent_view[0].is_completed)
        self.assertEqual(parent_view[0].completed_by, self.student_user)
        self.assertTrue(student_view[0].is_completed)

    def test_inactive_membership_does_not_grant_action_item_visibility(self):
        membership = UserOrganizationMembership.objects.get(
            user=self.student_user, organization=self.organization
        )
        membership.is_active = False
        membership.save(update_fields=["is_active"])

        visible = visible_action_items_for_user(self.student_user, self.organization)

        self.assertEqual(visible, [])

    def test_mentor_targeted_item_is_not_visible_to_a_student(self):
        ActionItem.objects.create(
            organization=self.organization,
            title="Review the roster",
            description="Mentors only.",
            target_role="mentor",
        )

        visible = visible_action_items_for_user(self.student_user, self.organization)

        self.assertEqual([item.pk for item in visible], [self.action_item.pk])


class SendNoticeEmailTests(TestCase):
    def setUp(self):
        mail.outbox = []
        self.organization = Organization.objects.create(
            name="Robotics One", slug="robotics-one"
        )
        self.action_item = ActionItem.objects.create(
            organization=self.organization,
            title="Register for FIRST",
            description="Please register your FIRST account.",
            target_role="student",
        )

    def test_sends_one_message_per_recipient_and_stamps_email_sent_at(self):
        sent_count = send_notice_email(
            organization=self.organization,
            subject="New action item",
            template_name="programs/emails/action_item_notice.html",
            context={
                "title": self.action_item.title,
                "body_content": "<p>Please register.</p>",
            },
            recipients=["student@example.com", "parent@example.com"],
            record=self.action_item,
            history_category="action_item",
        )

        self.assertEqual(sent_count, 2)
        self.assertEqual(len(mail.outbox), 2)
        sent_to = sorted(message.to[0] for message in mail.outbox)
        self.assertEqual(sent_to, ["parent@example.com", "student@example.com"])
        for message in mail.outbox:
            self.assertEqual(message.subject, "New action item")
            self.assertIn("Please register.", message.alternatives[0][0])
            self.assertIn("An action item has been assigned to you.", message.body)
            self.assertIn(
                "An action item has been assigned to you.", message.alternatives[0][0]
            )

        self.action_item.refresh_from_db()
        self.assertIsNotNone(self.action_item.email_sent_at)

    def test_announcement_email_identifies_the_notice(self):
        send_notice_email(
            organization=self.organization,
            subject="Announcement",
            template_name="programs/emails/announcement_notice.html",
            context={"title": "Announcement", "body_content": "<p>News</p>"},
            recipients=["member@example.com"],
            record=self.action_item,
        )

        message = mail.outbox[0]
        self.assertIn("A new announcement has been posted for you.", message.body)
        self.assertIn(
            "A new announcement has been posted for you.", message.alternatives[0][0]
        )

    def test_deduplicates_and_ignores_blank_recipients(self):
        send_notice_email(
            organization=self.organization,
            subject="New action item",
            template_name="programs/emails/action_item_notice.html",
            context={"title": self.action_item.title, "body_content": "<p>Hi</p>"},
            recipients=["dup@example.com", "dup@example.com", "", "  "],
            record=self.action_item,
        )

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["dup@example.com"])

    def test_no_recipients_sends_nothing_and_does_not_stamp_email_sent_at(self):
        sent_count = send_notice_email(
            organization=self.organization,
            subject="New action item",
            template_name="programs/emails/action_item_notice.html",
            context={"title": self.action_item.title, "body_content": "<p>Hi</p>"},
            recipients=[],
            record=self.action_item,
        )

        self.assertEqual(sent_count, 0)
        self.assertEqual(len(mail.outbox), 0)
        self.action_item.refresh_from_db()
        self.assertIsNone(self.action_item.email_sent_at)

    @mock.patch("programs.utils.notice_email.send_messages_in_background")
    def test_dispatches_through_the_background_email_pipeline(self, mock_send_bg):
        send_notice_email(
            organization=self.organization,
            subject="New action item",
            template_name="programs/emails/action_item_notice.html",
            context={"title": self.action_item.title, "body_content": "<p>Hi</p>"},
            recipients=["student@example.com"],
            record=self.action_item,
            history_category="action_item",
        )

        self.assertEqual(mock_send_bg.call_count, 1)
        messages_sent = mock_send_bg.call_args[0][0]
        self.assertEqual(len(messages_sent), 1)
        self.assertEqual(messages_sent[0].to, ["student@example.com"])
        self.assertTrue(messages_sent[0]._momentum_delivery_tracking)
        self.assertEqual(
            messages_sent[0]._momentum_organization_id, self.organization.pk
        )
