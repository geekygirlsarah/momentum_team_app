"""
merge_user_accounts -- fold one duplicate User account into another.

Separate User accounts can accumulate for the same person (one keyed by a
personal email, one by their Andrew email). This command merges a "source"
account into a surviving "target" account:

* moves allauth EmailAddress records (keeping exactly one primary),
* moves groups and user permissions,
* re-points every FK/OneToOne reference from the source to the target
  (pghistory snapshot rows are left unchanged so history stays accurate),
* fills empty ``first_name``/``last_name`` on the target from the source,
* and removes the source User.

The merge is refused when the accounts have different organization
memberships, when the source is a staff or superuser account or has staged
ownership, when the target is retired, or when both accounts hold a record that
allows only one per account. Each merge writes a ``RECORDS_MERGED`` audit entry.

Read-only by default; pass ``--execute`` to actually perform the merge.

Usage::

    python manage.py merge_user_accounts --source <pk> --target <pk>      # report only
    python manage.py merge_user_accounts --source <pk> --target <pk> --execute \
        [--reason "<why>" --actor-id <pk> --expected-fingerprint <fingerprint>]
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from organizations.account_repair import (
    MEMBERSHIP_MISMATCH,
    RepairRefused,
    apply_account_merge,
    plan_account_merge,
    user_relation_fields,
)

User = get_user_model()

# Kept for callers that enumerate account references.
_user_fk_fields = user_relation_fields


class Command(BaseCommand):
    help = (
        "Fold a duplicate User account (source) into a surviving account (target), "
        "re-linking all emails, permissions and references; read-only unless --execute."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--source", type=int, required=True, help="PK of the account to merge away."
        )
        parser.add_argument(
            "--target", type=int, required=True, help="PK of the account to keep."
        )
        parser.add_argument(
            "--execute",
            action="store_true",
            help="Actually apply the merge (read-only by default).",
        )
        parser.add_argument("--reason", help="Recorded in the audit entry.")
        parser.add_argument(
            "--actor-id",
            type=int,
            help="Active superuser recorded as the audit actor.",
        )
        parser.add_argument(
            "--expected-fingerprint",
            help="Fingerprint printed by the preview; refuses a changed account.",
        )

    def handle(self, *args, **options):
        source = User._base_manager.filter(pk=options["source"]).first()
        target = User._base_manager.filter(pk=options["target"]).first()
        if not source or not target:
            raise CommandError(
                "--source and --target must both exist "
                f"(got source={options['source']}, target={options['target']})."
            )
        if source.pk == target.pk:
            raise CommandError("--source and --target must be different users.")

        plan = plan_account_merge(source, target)
        self._print_plan(plan)

        if not options["execute"]:
            self.stdout.write(f"\nFingerprint: {plan.fingerprint}")
            self.stdout.write(
                "\nDry run - nothing changed. Re-run with --execute to apply."
            )
            return

        actor = None
        if options["actor_id"] is not None:
            actor = User._base_manager.filter(
                pk=options["actor_id"], is_active=True, is_superuser=True
            ).first()
            if actor is None:
                raise CommandError("--actor-id must identify an active superuser.")
        try:
            apply_account_merge(
                source.pk,
                target.pk,
                reason=options["reason"] or "",
                expected_fingerprint=options["expected_fingerprint"],
                actor=actor,
            )
        except RepairRefused as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(
            self.style.SUCCESS(f"\nMerged #{options['source']} into #{target.pk}.")
        )

    def _print_plan(self, plan):
        source, target = plan.source, plan.target
        self.stdout.write(
            self.style.SUCCESS(
                f"Merge account #{source.pk} ({source.username}) into "
                f"#{target.pk} ({target.username})"
            )
        )
        if plan.emails:
            self.stdout.write("\nEmail addresses to move:")
            for email in plan.emails:
                suffix = " - already on target, dropped" if email["duplicate"] else ""
                self.stdout.write(
                    f"  - {email['email']} (primary={email['primary']}, "
                    f"verified={email['verified']}){suffix}"
                )
        if plan.groups_added or plan.permissions_added:
            self.stdout.write("\nGroup/permission memberships to move:")
            if plan.groups_added:
                self.stdout.write(f"  - groups: {', '.join(plan.groups_added)}")
            if plan.permissions_added:
                self.stdout.write(f"  - user permissions: {plan.permissions_added}")
        if plan.references:
            self.stdout.write("\nReferences to re-point:")
            for label, name, count in plan.references:
                self.stdout.write(f"  - {label}.{name}: {count}")
        if plan.history:
            self.stdout.write("\nHistory rows left unchanged (they keep the old id):")
            for label, name, count in plan.history:
                self.stdout.write(f"  - {label}.{name}: {count}")
        if plan.fields:
            self.stdout.write("\nFields to backfill on target:")
            for name, value in plan.fields:
                self.stdout.write(f"  - {name}: {value!r}")
        for warning in plan.warnings:
            self.stdout.write(self.style.WARNING(f"\nWarning: {warning}"))
        if not plan.memberships_match:
            self.stdout.write(
                self.style.WARNING(
                    "\nOrganization membership sets differ; merge execution is blocked."
                )
            )
        for refusal in plan.refusals:
            if refusal != MEMBERSHIP_MISMATCH:
                self.stdout.write(self.style.WARNING(f"\nRefused: {refusal}"))
        if not plan.has_changes:
            self.stdout.write("\nNothing to merge.")
