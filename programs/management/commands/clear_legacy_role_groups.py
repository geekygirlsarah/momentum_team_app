"""Remove legacy role groups from one floating account; preview by default.

An account with no membership rows falls back to its LeadMentor, Mentor,
Parent or Student group in every organization. Removing those groups ends
that fallback without retiring the account.
"""

from organizations.account_repair import (
    apply_legacy_group_removal,
    plan_legacy_group_removal,
)

from ._account_repair_command import AccountRepairCommand


class Command(AccountRepairCommand):
    help = "Preview or remove legacy role groups from one floating user account."
    plan_function = staticmethod(plan_legacy_group_removal)
    apply_function = staticmethod(apply_legacy_group_removal)
    action_label = "Removed legacy role groups from"

    def describe(self, plan):
        self.stdout.write(
            f"Remove legacy role groups from user #{plan.user.pk}: "
            f"{', '.join(plan.groups) or 'none'}"
        )
