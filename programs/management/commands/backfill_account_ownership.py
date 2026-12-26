"""Assign scoped login ownership to an organization's existing members in bulk.

Each candidate's initial login address is their single verified allauth address,
the identity the live code-only login already accepts. Profile and User email
values are never used. Every assignment is delegated to
``assign_account_ownership`` so its validation, policy, conflict, and audit
rules apply unchanged. The address still requires code verification at the
account's first scoped login. Output contains IDs only.
"""

from collections import Counter
from io import StringIO

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from organizations.login_identity import normalize_login_email
from organizations.models import Organization


def _verified_candidate(rows):
    """Return (email, None) for one unambiguous verified address, else (None, reason)."""
    by_key = {}
    for email, primary in rows:
        try:
            key = normalize_login_email(email)
        except ValidationError:
            continue
        entry = by_key.setdefault(key, [email, False])
        entry[1] = entry[1] or primary
    if not by_key:
        return None, "NO_VERIFIED_ADDRESS"
    if len(by_key) == 1:
        return next(iter(by_key.values()))[0], None
    primaries = [email for email, primary in by_key.values() if primary]
    if len(primaries) == 1:
        return primaries[0], None
    return None, "AMBIGUOUS_VERIFIED_ADDRESSES"


class Command(BaseCommand):
    help = (
        "Preview or assign scoped login ownership for an organization's active "
        "members who do not yet have a login address. Preview by default."
    )

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True, type=int)
        parser.add_argument("--actor-id", required=True, type=int)
        parser.add_argument("--execute", action="store_true")
        parser.add_argument(
            "--confirm-quiescent",
            action="store_true",
            help="Confirm that account and membership writers are stopped.",
        )

    def handle(self, *args, **options):
        if options["execute"] and not options["confirm_quiescent"]:
            raise CommandError(
                "Execution requires --confirm-quiescent after stopping account "
                "and membership writers."
            )
        User = get_user_model()
        if not User.objects.filter(
            pk=options["actor_id"], is_active=True, is_superuser=True
        ).exists():
            raise CommandError("Actor must be an active platform superuser.")
        organization = Organization.objects.filter(
            pk=options["organization_id"]
        ).first()
        if organization is None:
            raise CommandError("Organization not found.")

        members = User.objects.filter(
            is_active=True,
            organization_memberships__organization=organization,
            organization_memberships__is_active=True,
        ).distinct()
        superuser_ids = sorted(
            members.filter(is_superuser=True).values_list("pk", flat=True)
        )
        candidate_ids = sorted(
            members.filter(is_superuser=False)
            .filter(
                Q(account_ownership__isnull=True)
                | Q(account_ownership__login_email__isnull=True)
            )
            .values_list("pk", flat=True)
        )

        verified = {}
        for user_id, email, primary in EmailAddress.objects.filter(
            user_id__in=candidate_ids, verified=True
        ).values_list("user_id", "email", "primary"):
            verified.setdefault(user_id, []).append((email, primary))

        proposals = {}
        results = []
        for user_id in candidate_ids:
            email, reason = _verified_candidate(verified.get(user_id, []))
            if reason:
                results.append((user_id, "SKIP", reason))
            else:
                proposals[user_id] = email

        # An address held by more than one account never selects either of them.
        keys = {
            user_id: normalize_login_email(email)
            for user_id, email in proposals.items()
        }
        batch_counts = Counter(keys.values())
        holders = {}
        for holder_id, email in EmailAddress.objects.values_list("user_id", "email"):
            try:
                holders.setdefault(normalize_login_email(email), set()).add(holder_id)
            except ValidationError:
                continue

        for user_id in sorted(proposals):
            key = keys[user_id]
            if batch_counts[key] > 1 or holders.get(key, set()) - {user_id}:
                results.append((user_id, "SKIP", "SHARED_ADDRESS"))
                continue
            output = StringIO()
            try:
                call_command(
                    "assign_account_ownership",
                    user_id=user_id,
                    organization_id=organization.pk,
                    actor_id=options["actor_id"],
                    login_email=proposals[user_id],
                    execute=options["execute"],
                    confirm_quiescent=options["confirm_quiescent"],
                    stdout=output,
                )
            except CommandError as exc:
                results.append((user_id, "SKIP", f"REJECTED: {exc}"))
            else:
                results.append(
                    (user_id, "ASSIGNED" if options["execute"] else "WOULD_ASSIGN", "")
                )

        mode = "EXECUTE" if options["execute"] else "DRY RUN"
        self.stdout.write(
            f"{mode}: organization={organization.pk} candidates={len(candidate_ids)} "
            "(IDs only; addresses are never printed)."
        )
        for user_id, status, reason in sorted(results):
            self.stdout.write(f"user={user_id} {status} {reason}".rstrip())
        for user_id in superuser_ids:
            self.stdout.write(
                f"user={user_id} SKIP SUPERUSER_REQUIRES_CONVERSION_OR_SEPARATE_ACCOUNT"
            )
        counts = Counter(status for _, status, _ in results)
        self.stdout.write(
            "Summary: "
            + " ".join(f"{status}={counts[status]}" for status in sorted(counts))
            + f" SUPERUSER={len(superuser_ids)}"
        )
