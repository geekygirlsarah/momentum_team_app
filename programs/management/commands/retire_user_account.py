"""Retire one floating account; preview by default.

Retiring deactivates the account, removes its login addresses, groups,
permissions and calendar token, deactivates its memberships, and replaces its
username. History and audit rows keep the account id. Removed addresses are
stored only in encrypted audit details.
"""

from organizations.account_repair import apply_retirement, plan_retirement

from ._account_repair_command import AccountRepairCommand


class Command(AccountRepairCommand):
    help = "Preview or retire one floating (profile-less) user account."
    plan_function = staticmethod(plan_retirement)
    apply_function = staticmethod(apply_retirement)
    action_label = "Retired"

    def describe(self, plan):
        user = plan.user
        self.stdout.write(f"Retire user #{user.pk} -> {plan.new_username}")
        self.stdout.write(f"  Login addresses to remove: {len(plan.addresses)}")
        for address in plan.addresses:
            self.stdout.write(
                f"    - {address.email} (verified={address.verified}, "
                f"primary={address.primary})"
            )
        self.stdout.write(f"  Groups to remove: {', '.join(plan.groups) or 'none'}")
        self.stdout.write(f"  User permissions to remove: {plan.permission_count}")
        self.stdout.write(
            f"  Active memberships to deactivate: {len(plan.active_memberships)}"
        )
        for membership in plan.active_memberships:
            self.stdout.write(
                f"    - #{membership.pk} {membership.organization} ({membership.role})"
            )
        self.stdout.write(
            f"  Calendar token to delete: {'yes' if plan.has_calendar_token else 'no'}"
        )
