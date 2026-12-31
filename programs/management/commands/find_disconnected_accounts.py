"""
find_disconnected_accounts -- surface accounts disconnected from their profiles.

A portal bug silently NULL-ed ``Student.user`` (and could affect ``Adult.user``)
when a privileged user edited a profile, leaving the person unable to sign in.
This command finds the evidence:

* floating User accounts that are no longer linked to any Student or Adult
  profile (the accounts that lost their link),
* unlinked Student/Adult profiles that had a login they no longer have, and
* unambiguous email/name matches between the two (strongly-suspected victims).

It is read-only by default. Email and name matches are suggestions only and do
not verify identity. ``--fix`` links exactly one explicitly selected pair only
after the operator independently verifies the identity and confirms the action.
Saving the profile can create organization memberships; existing memberships
are not reactivated. Writers must be quiescent during a confirmed link.

Usage::

    python manage.py find_disconnected_accounts          # report only
    python manage.py find_disconnected_accounts --fix --organization-id 2 \
        --profile-type student --profile-id 17 --user-id 42 --confirm-link \
        --confirm-quiescent
"""

from __future__ import annotations

from collections import defaultdict

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from audit.events import AuditEvent
from audit.service import log_event
from organizations.models import (
    AccountOwnership,
    Organization,
    UserOrganizationMembership,
)
from programs.models import Adult, Student

User = get_user_model()


def _profile_name_key(profile):
    first = profile.preferred_first_name or profile.legal_first_name
    return (first.casefold(), profile.last_name.casefold())


def _profile_emails(profile):
    emails = []
    if getattr(profile, "personal_email", None):
        emails.append(profile.personal_email.casefold())
    return emails


def _find_pairs(fixable_floating, candidates):
    """Pair floating users with unlinked profiles (email, then name).

    Only profiles that match each other exactly once are considered
    unambiguous; a floating user that matches two different profiles makes
    both pairs ambiguous.
    """
    by_email = {}
    by_name = {}
    for user in fixable_floating:
        if user.email:
            by_email.setdefault(user.email.casefold(), []).append(user)
        if user.first_name and user.last_name:
            by_name.setdefault(
                (user.first_name.casefold(), user.last_name.casefold()), []
            ).append(user)

    pairs = [  # (label, profile, user, method)
        (label, profile, *_match_one(profile, name_key, emails, by_email, by_name))
        for label, profile, name_key, emails in candidates
    ]
    pairs = [p for p in pairs if p[2] is not None]

    counts = defaultdict(int)
    for _, _, user, _ in pairs:
        counts[user.pk] += 1
    unambiguous = [p for p in pairs if counts[p[2].pk] == 1]
    ambiguous = [p for p in pairs if counts[p[2].pk] > 1]
    return unambiguous, ambiguous


def _match_one(profile, name_key, emails, by_email, by_name):
    """Return the (user, method) a single profile matches, or (None, None)."""
    for email in emails:
        pool = by_email.get(email, [])
        if len(pool) == 1:
            return pool[0], "email"
    pool = by_name.get(name_key, [])
    if len(pool) == 1:
        return pool[0], "name"
    return None, None


class Command(BaseCommand):
    help = (
        "Find User accounts disconnected from their Student/Adult profiles "
        "(read-only); email/name matches are suggestions, not identity verification."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--fix",
            action="store_true",
            help="Link one explicitly selected and independently verified pair.",
        )
        parser.add_argument(
            "--organization-id",
            type=int,
            help="Organization that owns the selected profile (required with --fix).",
        )
        parser.add_argument(
            "--profile-type",
            choices=("student", "adult"),
            help="Type of selected profile (required with --fix).",
        )
        parser.add_argument(
            "--profile-id",
            type=int,
            help="ID of the selected Student or Adult profile (required with --fix).",
        )
        parser.add_argument(
            "--user-id",
            type=int,
            help="ID of the selected floating account (required with --fix).",
        )
        parser.add_argument(
            "--confirm-link",
            action="store_true",
            help="Confirm you independently verified this exact account/profile pair.",
        )
        parser.add_argument(
            "--confirm-quiescent",
            action="store_true",
            help="Confirm account, profile, ownership and membership writers are stopped.",
        )
        parser.add_argument(
            "--actor-id",
            type=int,
            help="ID of the operator recorded as the audit actor (with --fix).",
        )
        parser.add_argument(
            "--reason",
            help="Operator reason recorded in the audit notes (with --fix).",
        )
        parser.add_argument(
            "--expected-profile-revision",
            type=int,
            help="Refuse the link if the profile changed after it was reviewed.",
        )
        parser.add_argument(
            "--expected-fingerprint",
            help="Refuse the link if the account changed after it was reviewed.",
        )

    def handle(self, *args, **options):
        apply_fixes = options["fix"]
        selectors = (
            options["organization_id"],
            options["profile_type"],
            options["profile_id"],
            options["user_id"],
        )
        if not apply_fixes and (
            any(value is not None for value in selectors)
            or options["confirm_link"]
            or options["confirm_quiescent"]
            or options["actor_id"] is not None
            or options["reason"]
            or options["expected_profile_revision"] is not None
            or options["expected_fingerprint"]
        ):
            raise CommandError("Recovery selectors require --fix.")
        if apply_fixes:
            missing = [
                name
                for name, value in zip(
                    (
                        "--organization-id",
                        "--profile-type",
                        "--profile-id",
                        "--user-id",
                    ),
                    selectors,
                )
                if value is None
            ]
            if missing:
                raise CommandError(
                    "--fix requires one complete pair: " + ", ".join(missing) + "."
                )
            if not options["confirm_link"]:
                raise CommandError(
                    "--fix requires --confirm-link after independent identity verification."
                )
            if not options["confirm_quiescent"]:
                raise CommandError(
                    "--fix requires --confirm-quiescent after stopping account, "
                    "profile, ownership and membership writers."
                )

        floating, unlinked_students, unlinked_adults = self._collect()
        fixable_floating = [u for u in floating if not (u.is_staff or u.is_superuser)]
        candidates = self._candidates(unlinked_students, unlinked_adults)
        unambiguous, ambiguous = _find_pairs(fixable_floating, candidates)

        self._print_report(
            floating,
            unlinked_students,
            unlinked_adults,
            unambiguous,
            ambiguous,
        )

        if apply_fixes:
            self._apply_confirmed_link(
                options["organization_id"],
                options["profile_type"],
                options["profile_id"],
                options["user_id"],
                actor_id=options["actor_id"],
                reason=options["reason"],
                expected_profile_revision=options["expected_profile_revision"],
                expected_fingerprint=options["expected_fingerprint"],
            )

        if not floating and not unambiguous and not ambiguous:
            summary = self.style.SUCCESS("No disconnected accounts found.")
        else:
            summary = "Review the report above before taking action."
        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(summary)

    # ------------------------------------------------------------------ data
    def _collect(self):
        """Return floating users, then unlinked Students/Adults."""
        floating = list(
            User.objects.filter(
                student_profile__isnull=True,
                adult_profile__isnull=True,
            ).order_by("date_joined")
        )
        unlinked_students = list(Student.objects.filter(user__isnull=True))
        unlinked_adults = list(Adult.objects.filter(user__isnull=True))
        return floating, unlinked_students, unlinked_adults

    def _candidates(self, unlinked_students, unlinked_adults):
        candidates = [
            ("Student", s, _profile_name_key(s), _profile_emails(s))
            for s in unlinked_students
        ]
        candidates += [
            ("Adult", a, _profile_name_key(a), _profile_emails(a))
            for a in unlinked_adults
        ]
        return candidates

    # ---------------------------------------------------------------- report
    def _print_report(
        self,
        floating,
        unlinked_students,
        unlinked_adults,
        unambiguous,
        ambiguous,
    ):
        self.stdout.write(
            self.style.SUCCESS("Disconnected accounts report\n===================\n")
        )
        self.stdout.write(
            "Email/name matches are suggestions only; independently verify identity "
            "before any link is confirmed."
        )

        self.stdout.write(f"[1] FLOATING USER ACCOUNTS ({len(floating)})\n{'-' * 60}")
        if floating:
            for user in floating:
                marker = (
                    " (staff/superuser)" if user.is_staff or user.is_superuser else ""
                )
                self.stdout.write(
                    f"  #{user.pk} {user.email or user.username} — created "
                    f"{user.date_joined:%Y-%m-%d}{marker}"
                )
        else:
            self.stdout.write("  None.\n")

        self.stdout.write(
            f"\n[2] UNLINKED PROFILES WITHOUT A MATCHING ACCOUNT\n{'-' * 60}"
        )
        matched_ids = {p.pk for _, p, _, _ in unambiguous + ambiguous}
        leftover_students = [s for s in unlinked_students if s.pk not in matched_ids]
        leftover_adults = [a for a in unlinked_adults if a.pk not in matched_ids]
        if leftover_students or leftover_adults:
            if leftover_students:
                self.stdout.write(f"  Students: {len(leftover_students)}")
            if leftover_adults:
                self.stdout.write(f"  Adults: {len(leftover_adults)}")
            self.stdout.write(
                "  (No floating account matched these profiles; they may "
                "never have had a login.)"
            )
        else:
            self.stdout.write("  None.\n")

        self.stdout.write(f"\n[3] CANDIDATE RE-LINKS\n{'-' * 60}")
        if unambiguous:
            for label, profile, user, method in unambiguous:
                self.stdout.write(
                    self.style.WARNING(
                        f"  SUGGESTION ONLY: {label} #{profile.pk} "
                        f"({profile.display_name}, organization #{profile.organization_id}) "
                        f"<-> user #{user.pk} {user.email or user.username} via {method}"
                    )
                )
        else:
            self.stdout.write("  None.\n")

        if ambiguous:
            self.stdout.write(
                "\n  AMBIGUOUS SUGGESTIONS — heuristic cannot distinguish these pairs:"
            )
            for label, profile, user, method in ambiguous:
                self.stdout.write(
                    f"    {label} #{profile.pk} ({profile.display_name}, "
                    f"organization #{profile.organization_id}) "
                    f"<-> user #{user.pk} {user.email or user.username} via {method}"
                )

    # ----------------------------------------------------------------- apply
    def _apply_confirmed_link(
        self,
        organization_id,
        profile_type,
        profile_id,
        user_id,
        *,
        actor_id=None,
        reason=None,
        expected_profile_revision=None,
        expected_fingerprint=None,
    ):
        """Link one confirmed pair after locking and rechecking its records."""
        from organizations.account_repair import account_fingerprint

        profile_model = {"student": Student, "adult": Adult}.get(profile_type)
        if profile_model is None:
            raise CommandError("Unsupported profile type.")
        reason = (reason or "").strip()

        actor = None
        if actor_id is not None:
            actor = User._base_manager.filter(
                pk=actor_id, is_active=True, is_superuser=True
            ).first()
            if actor is None:
                raise CommandError("--actor-id must identify an active superuser.")

        with transaction.atomic():
            organization = (
                Organization._base_manager.select_for_update()
                .filter(pk=organization_id)
                .first()
            )
            if organization is None:
                raise CommandError("The selected organization does not exist.")

            user = User._base_manager.select_for_update().filter(pk=user_id).first()
            if user is None:
                raise CommandError("The selected user account does not exist.")
            if user.is_staff or user.is_superuser:
                raise CommandError("Staff and superuser accounts cannot be linked.")
            if user.username == f"retired-user-{user.pk}":
                raise CommandError("Retired accounts cannot be linked.")

            ownership = (
                AccountOwnership.objects.select_for_update().filter(user=user).first()
            )
            if ownership is not None and ownership.organization_id != organization.pk:
                raise CommandError(
                    "The selected account has platform or foreign ownership."
                )
            membership_organizations = set(
                UserOrganizationMembership.objects.select_for_update()
                .filter(user=user)
                .values_list("organization_id", flat=True)
            )
            if membership_organizations - {organization.pk}:
                raise CommandError(
                    "The selected account has a membership in another organization."
                )

            profile = (
                profile_model._base_manager.select_for_update()
                .filter(pk=profile_id)
                .first()
            )
            if profile is None:
                raise CommandError("The selected profile does not exist.")
            if profile.organization_id != organization.pk:
                raise CommandError(
                    "The selected profile is not owned by the selected organization."
                )
            if profile.user_id is not None:
                raise CommandError(
                    "The selected profile is already linked to an account."
                )

            linked_students = list(
                Student._base_manager.select_for_update()
                .filter(user_id=user.pk)
                .values_list("pk", flat=True)
            )
            linked_adults = list(
                Adult._base_manager.select_for_update()
                .filter(user_id=user.pk)
                .values_list("pk", flat=True)
            )
            if linked_students or linked_adults:
                raise CommandError(
                    "The selected user account is already linked to a profile."
                )
            if (
                expected_profile_revision is not None
                and profile.profile_revision != expected_profile_revision
            ):
                raise CommandError(
                    "The selected profile changed after it was reviewed."
                )
            if expected_fingerprint and (
                account_fingerprint(user) != expected_fingerprint
            ):
                raise CommandError(
                    "The selected account changed after it was reviewed."
                )

            profile.user = user
            profile.save(update_fields=["user"])
            notes = "Operator-confirmed disconnected account recovery."
            if reason:
                notes += f" Reason: {reason}"
            audit = log_event(
                event=AuditEvent.PROFILE_LINK_CHANGED,
                resource=profile,
                actor=actor,
                organization=organization,
                before={"user_id": None},
                after={"user_id": user.pk},
                notes=notes,
            )
            if audit is None:
                raise CommandError("Audit logging failed; profile was not linked.")

        self.stdout.write(
            self.style.SUCCESS(
                f"\nLinked {profile_type.title()} #{profile.pk} to user #{user.pk}. "
                "The recovery was recorded in the audit log. Saving may change "
                "account status or create memberships; inactive memberships are not "
                "reactivated."
            )
        )
