"""Shared preview/execute handling for floating-account repair commands."""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from organizations.account_repair import RepairRefused


class AccountRepairCommand(BaseCommand):
    """Preview by default; ``--execute`` needs the reviewed fingerprint."""

    plan_function = None
    apply_function = None
    action_label = ""

    def add_arguments(self, parser):
        parser.add_argument("--user-id", required=True, type=int)
        parser.add_argument("--execute", action="store_true")
        parser.add_argument(
            "--reason", help="Why the change is needed (required with --execute)."
        )
        parser.add_argument(
            "--expected-fingerprint",
            help="Fingerprint printed by the preview (required with --execute).",
        )
        parser.add_argument(
            "--actor-id",
            type=int,
            help="Active superuser recorded as the audit actor (required with --execute).",
        )

    def describe(self, plan):
        raise NotImplementedError

    def handle(self, *args, **options):
        User = get_user_model()
        user = User._base_manager.filter(pk=options["user_id"]).first()
        if user is None:
            raise CommandError("User not found.")

        if not options["execute"]:
            plan = type(self).plan_function(user)
            self.describe(plan)
            self.stdout.write(f"\nFingerprint: {plan.fingerprint}")
            if plan.refusals:
                for refusal in plan.refusals:
                    self.stdout.write(self.style.WARNING(f"Refused: {refusal}"))
            else:
                self.stdout.write(
                    "\nDry run - nothing changed. Re-run with --execute, --reason, "
                    "--actor-id and --expected-fingerprint to apply."
                )
            return

        for option in ("reason", "expected_fingerprint", "actor_id"):
            if not options[option]:
                flag = "--" + option.replace("_", "-")
                raise CommandError(f"--execute requires {flag}.")
        actor = User._base_manager.filter(
            pk=options["actor_id"], is_active=True, is_superuser=True
        ).first()
        if actor is None:
            raise CommandError("--actor-id must identify an active superuser.")
        try:
            type(self).apply_function(
                user.pk,
                reason=options["reason"],
                expected_fingerprint=options["expected_fingerprint"],
                actor=actor,
            )
        except RepairRefused as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(self.style.SUCCESS(f"{self.action_label} user #{user.pk}."))
