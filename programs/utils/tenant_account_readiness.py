"""Collect account ownership findings before a tenant-account transition."""

from collections import defaultdict
from dataclasses import dataclass

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder

from organizations.login_email_policy import organization_login_email_allowed_for_roles
from organizations.login_identity import normalize_login_email
from organizations.models import (
    AccountOwnership,
    Organization,
    ScopedLoginAddress,
    UserOrganizationMembership,
)
from programs.models import Adult, Student
from programs.utils.contact_email import is_historical_alumni_pair


def _consistent_login_address(email, email_key):
    if not isinstance(email, str) or email != email.strip() or len(email) > 254:
        return False
    try:
        return normalize_login_email(email) == email_key
    except ValidationError:
        return False


def _scope(organization_id):
    return organization_id if organization_id is not None else "platform"


@dataclass(frozen=True)
class FindingGuide:
    priority: str
    title: str
    meaning: str
    fix: str


PRIORITIES = (
    (
        "blocker",
        "Fix before the switch-over",
        "These people will not be able to sign in once scoped login is turned on.",
    ),
    (
        "review",
        "Worth a look",
        "Not urgent and often harmless. Each type explains when it matters.",
    ),
    (
        "expected",
        "Normal, usually no action",
        "Expected states listed for completeness. You do not need to check each one.",
    ),
)

FINDING_GUIDES = {
    "NO_LOGIN_ADDRESS": FindingGuide(
        "blocker",
        "Team member without a login address",
        "This person has an active membership but no scoped login address, so "
        "they cannot sign in after the switch-over.",
        "Run backfill_account_ownership for the organization; it assigns the "
        "verified address they already sign in with. If it skips someone, use "
        "Set login address on their account. If they no longer need access, "
        "deactivate their membership instead.",
    ),
    "NO_ALLOWED_LOGIN_ADDRESS": FindingGuide(
        "blocker",
        "Team member whose email is not allowed for their role",
        "This person has no login address yet, and the backfill will skip them: "
        "one of their roles (for example Mentor) is set to require an "
        "organization email, and the addresses they sign in with today are not "
        "one. A person with several roles must follow the strictest one.",
        "If they have an organization email, enter it with Set login address. "
        "If not, remove that role from their membership, or turn off the "
        "requirement for that role in the organization's settings (this "
        "applies to everyone with the role). The error on Set login address "
        "names the role and the allowed domain.",
    ),
    "STAGED_OWNER_LOGIN_NOT_ALLOWED": FindingGuide(
        "blocker",
        "Login address not allowed for this person's role",
        "The login address was set, but one of the person's roles now requires "
        "an organization email and this address is not one, so sign-in will be "
        "refused. This usually happens after turning on a 'require organization "
        "email' setting.",
        "After the switch-over, replace the address with Login email recovery "
        "in the platform admin. Or remove that role from their membership, or "
        "turn the requirement back off.",
    ),
    "STAGED_OWNER_LOGIN_UNSET": FindingGuide(
        "blocker",
        "Login address not set",
        "The account is assigned to an organization but has no login address, so "
        "it cannot sign in after the switch-over.",
        "Run backfill_account_ownership for the organization, or use Set login "
        "address on the account.",
    ),
    "STAGED_OWNER_ROLE_MISMATCH": FindingGuide(
        "blocker",
        "Account type does not match where it signs in",
        "A superuser is assigned to an organization, or a regular account is "
        "assigned to the platform. Sign-in is refused for this account.",
        "For a combined platform and team account, keep a separate platform "
        "account and convert this one after the switch-over. If a team account "
        "was made a superuser by mistake, remove its superuser status in Django "
        "admin (Users).",
    ),
    "STAGED_LEGACY_LOGIN_INVALID": FindingGuide(
        "blocker",
        "Login address is malformed",
        "The stored login address is not a valid email or does not match its "
        "lookup key, so sign-in with it is refused. This should be rare.",
        "After the switch-over, replace it with Login email recovery from the "
        "platform admin. Before then, correct it from a Django shell.",
    ),
    "STAGED_LOGIN_IDENTITY_COLLISION": FindingGuide(
        "blocker",
        "Login address duplicated in the unused reserved-address table",
        "The same address also exists in the experimental reserved-address "
        "table, so sign-in with it is refused. This should be rare.",
        "Delete the matching ScopedLoginAddress row from a Django shell; the "
        "reserved-address feature is not used for sign-in.",
    ),
    "PLATFORM_AND_ORGANIZATION": FindingGuide(
        "review",
        "Superuser who is also a team member",
        "A platform admin account that also has a team membership, such as a "
        "combined admin and Lead Mentor account. The backfill skips these.",
        "Keep a separate platform account (Prepare separate platform account). "
        "After the switch-over, sign in with it and use Convert to team account "
        "on this one; it keeps its team records and loses superuser access.",
    ),
    "MULTI_ORGANIZATION": FindingGuide(
        "review",
        "Linked to more than one organization",
        "The account has memberships or profiles in several organizations, "
        "including inactive ones. A login address can only belong to one "
        "organization, so assigning one is refused until this is resolved.",
        "If the other link is a leftover, remove that membership or profile "
        "link. If the person is active in both, keep this account for one "
        "organization and invite them to the other with a separate address.",
    ),
    "UNASSIGNED_USER": FindingGuide(
        "review",
        "Account with no organization",
        "Not a superuser and has no membership or profile anywhere, so it "
        "cannot sign in after the switch-over. Usually an old or duplicate "
        "account.",
        "Open the account. Retire it if unused (see Unused accounts), link it "
        "to the right profile (see Account Investigation), or add a membership "
        "if the person still needs access.",
    ),
    "PROFILE_WITHOUT_MEMBERSHIP": FindingGuide(
        "review",
        "Profile linked but membership missing",
        "The profile is linked to an account, but the account has no "
        "membership in that profile's organization.",
        "Use Add membership from profile (the Missing memberships page) to "
        "create the membership the profile implies.",
    ),
    "SHARED_LOGIN_ADDRESS": FindingGuide(
        "review",
        "Email used by several accounts",
        "Usually family members sharing an email, or a duplicate account. The "
        "backfill skips shared addresses, so these people need a login address "
        "set by hand if they sign in.",
        "Check Address conflicts. Merge or retire a duplicate account. For a "
        "family, give each person who signs in their own address with Set "
        "login address; one address can only sign in to one account per "
        "organization.",
    ),
    "AMBIGUOUS_LOCAL_PROFILES": FindingGuide(
        "review",
        "Account has both a student and an adult profile",
        "Some messages skip this person because it is unclear which profile " "to use.",
        "If the student is now an alum, mark the student graduated and the "
        "adult as alumni. Otherwise unlink the wrong profile from the account's "
        "investigation page.",
    ),
    "STAGED_OWNER_MISSING_MEMBERSHIP": FindingGuide(
        "review",
        "Login assigned to an organization without a membership",
        "The account has a login address for an organization where it has no "
        "membership, so it cannot sign in there.",
        "If the person should have access, add their membership on the "
        "organization page. If not, no action is needed.",
    ),
    "STAGED_OWNER_ASSOCIATION_MISMATCH": FindingGuide(
        "review",
        "Also linked to another organization",
        "The account's login belongs to one organization, but it also has a "
        "membership or profile elsewhere. It can only sign in to its own "
        "organization.",
        "Usually fine if the other link is old. If the person is active in "
        "both, invite them to the other organization with a separate address.",
    ),
    "STAGED_RESERVED_LOGIN_INVALID": FindingGuide(
        "review",
        "Invalid row in the unused reserved-address table",
        "Comes from an experimental feature that is not used for sign-in.",
        "No effect on sign-in. Ignore it, or delete the row from a Django shell.",
    ),
    "STAGED_RESERVED_SCOPE_MISMATCH": FindingGuide(
        "review",
        "Mismatched row in the unused reserved-address table",
        "Comes from an experimental feature that is not used for sign-in.",
        "No effect on sign-in. Ignore it, or delete the row from a Django shell.",
    ),
    "UNLINKED_PROFILE": FindingGuide(
        "expected",
        "Profile with no account",
        "Most students and adults never create an account. After the "
        "switch-over, an eligible person can create one by requesting a code "
        "to their profile email on the team's sign-in page.",
        "No action needed. Fix the profile's contact email if it is wrong; if "
        "the person used a different account before, see Account Investigation.",
    ),
    "STAGED_OWNER_LOGIN_UNVERIFIED": FindingGuide(
        "expected",
        "Login address not confirmed yet",
        "The address was assigned but the person has not signed in with a code "
        "since. It is confirmed automatically on their first sign-in.",
        "No action needed.",
    ),
    "PROFILE_EMAIL_MISMATCH": FindingGuide(
        "expected",
        "Account email differs from profile email",
        "Common, for example a personal versus a school address. After the "
        "switch-over, sign-in uses the login address, not these.",
        "No action needed unless the profile's contact emails are out of date; "
        "then correct them with Review profile.",
    ),
    "ALUMNI_LOCAL_PROFILES": FindingGuide(
        "expected",
        "Graduated student who is now an alum",
        "The account has a graduated student profile and an alumni adult "
        "profile, which is normal.",
        "No action needed.",
    ),
}

UNKNOWN_GUIDE = FindingGuide("review", "Other finding", "", "Open the account.")


def summarize_findings(findings):
    """Group finding counts by priority for an overview."""
    counts = {}
    for finding in findings:
        counts[finding.code] = counts.get(finding.code, 0) + 1
    groups = []
    for key, label, description in PRIORITIES:
        types = [
            {"code": code, "guide": guide_for(code), "count": count}
            for code, count in sorted(counts.items())
            if guide_for(code).priority == key
        ]
        groups.append(
            {
                "key": key,
                "label": label,
                "description": description,
                "types": types,
                "total": sum(item["count"] for item in types),
            }
        )
    return groups


def guide_for(code):
    return FINDING_GUIDES.get(code, UNKNOWN_GUIDE)


@dataclass(frozen=True)
class ReadinessFinding:
    code: str
    details: str
    user_ids: tuple[int, ...]

    @property
    def guide(self):
        return guide_for(self.code)

    @property
    def profile_reference(self):
        if self.code not in (
            "UNLINKED_PROFILE",
            "PROFILE_WITHOUT_MEMBERSHIP",
            "PROFILE_EMAIL_MISMATCH",
        ):
            return None
        fields = dict(item.split("=", 1) for item in self.details.split())
        profile_type = fields.get("type")
        profile_id = fields.get("profile", "")
        if profile_type not in ("adult", "student") or not profile_id.isdecimal():
            return None
        return {"type": profile_type, "id": int(profile_id)}


class TenantAccountReadiness:
    def collect(self):
        users = {
            pk: {"email": email or "", "superuser": superuser, "organizations": set()}
            for pk, email, superuser in get_user_model()
            .objects.order_by("pk")
            .values_list("pk", "email", "is_superuser")
        }
        memberships = set(
            UserOrganizationMembership.objects.values_list("user_id", "organization_id")
        )
        for user_id, organization_id in memberships:
            users[user_id]["organizations"].add(organization_id)

        profiles = []
        local_profiles = defaultdict(dict)
        for label, model, status_field in (
            ("adult", Adult, "is_alumni"),
            ("student", Student, "graduated"),
        ):
            for (
                pk,
                user_id,
                organization_id,
                personal_email,
                org_email,
                is_incomplete,
                status,
            ) in model.all_objects.order_by("pk").values_list(
                "pk",
                "user_id",
                "organization_id",
                "personal_email",
                "org_email",
                "is_incomplete_application_profile",
                status_field,
            ):
                profiles.append(
                    (label, pk, user_id, organization_id, personal_email, org_email)
                )
                if user_id:
                    users[user_id]["organizations"].add(organization_id)
                    if not is_incomplete:
                        local_profiles[(user_id, organization_id)][label] = (pk, status)

        login_addresses = defaultdict(set)
        for user_id, user in users.items():
            if user["email"].strip():
                login_addresses[user["email"].strip().casefold()].add(user_id)
        for user_id, email in EmailAddress.objects.values_list("user_id", "email"):
            if email and email.strip():
                login_addresses[email.strip().casefold()].add(user_id)

        findings = []

        def emit(text, *, related_user_id=None):
            code, details = text.split(" ", 1)
            user_ids = []
            for item in details.split():
                key, value = item.split("=", 1)
                if key in ("user", "users"):
                    user_ids.extend(int(user_id) for user_id in value.split(","))
            if related_user_id is not None and related_user_id not in user_ids:
                user_ids.append(related_user_id)
            findings.append(ReadinessFinding(code, details, tuple(user_ids)))

        for user_id, user in users.items():
            organizations = user["organizations"]
            if len(organizations) > 1:
                org_ids = ",".join(str(pk) for pk in sorted(organizations))
                emit(f"MULTI_ORGANIZATION user={user_id} organizations={org_ids}")
            if user["superuser"] and organizations:
                emit(f"PLATFORM_AND_ORGANIZATION user={user_id}")
            if not organizations and not user["superuser"]:
                emit(f"UNASSIGNED_USER user={user_id}")

        active_members = defaultdict(set)
        active_roles = defaultdict(set)
        for (
            user_id,
            organization_id,
            role,
            user_active,
            superuser,
        ) in UserOrganizationMembership.objects.filter(
            is_active=True, organization__is_active=True
        ).values_list(
            "user_id",
            "organization_id",
            "role",
            "user__is_active",
            "user__is_superuser",
        ):
            active_roles[(user_id, organization_id)].add(role)
            if user_active and not superuser:
                active_members[user_id].add(organization_id)
        organizations_by_id = Organization.objects.in_bulk(
            {organization_id for _, organization_id in active_roles}
        )
        verified_addresses = defaultdict(list)
        for user_id, email in EmailAddress.objects.filter(verified=True).values_list(
            "user_id", "email"
        ):
            verified_addresses[user_id].append(email)

        def policy_allows(user_id, organization_id, email):
            roles = active_roles.get((user_id, organization_id))
            organization = organizations_by_id.get(organization_id)
            if not roles or organization is None:
                return True
            try:
                return organization_login_email_allowed_for_roles(
                    organization, roles, email
                )
            except ValidationError:
                return False

        owned = set(AccountOwnership.objects.values_list("user_id", flat=True))
        for user_id in sorted(set(active_members) - owned):
            org_ids = sorted(active_members[user_id])
            joined = ",".join(str(pk) for pk in org_ids)
            addresses = verified_addresses.get(user_id, [])
            if addresses and any(
                not any(policy_allows(user_id, org_id, email) for email in addresses)
                for org_id in org_ids
            ):
                emit(f"NO_ALLOWED_LOGIN_ADDRESS user={user_id} organizations={joined}")
            else:
                emit(f"NO_LOGIN_ADDRESS user={user_id} organizations={joined}")

        for (user_id, organization_id), local in sorted(local_profiles.items()):
            if "adult" in local and "student" in local:
                adult_id, is_alumni = local["adult"]
                student_id, graduated = local["student"]
                finding = (
                    "ALUMNI_LOCAL_PROFILES"
                    if is_historical_alumni_pair(is_alumni, graduated)
                    else "AMBIGUOUS_LOCAL_PROFILES"
                )
                emit(
                    f"{finding} user={user_id} organization={organization_id} "
                    f"adult={adult_id} student={student_id}"
                )

        for label, pk, user_id, organization_id, personal_email, org_email in profiles:
            identity = f"type={label} profile={pk} organization={organization_id}"
            if not user_id:
                emit(f"UNLINKED_PROFILE {identity}")
                continue
            identity = f"type={label} profile={pk} user={user_id} organization={organization_id}"
            if (user_id, organization_id) not in memberships:
                emit(f"PROFILE_WITHOUT_MEMBERSHIP {identity}")
            profile_addresses = {
                email.strip().casefold()
                for email in (personal_email, org_email)
                if email and email.strip()
            }
            login_email = users[user_id]["email"].strip().casefold()
            if (
                login_email
                and profile_addresses
                and login_email not in profile_addresses
            ):
                emit(f"PROFILE_EMAIL_MISMATCH {identity}")

        for user_ids in sorted(
            {tuple(sorted(ids)) for ids in login_addresses.values() if len(ids) > 1}
        ):
            emit("SHARED_LOGIN_ADDRESS users=" + ",".join(map(str, user_ids)))
        ownership_fields = [
            "pk",
            "user_id",
            "organization_id",
            "login_email",
            "login_email_key",
        ]
        verification_migration = (
            "organizations",
            "0022_accountownership_login_email_verified",
        )
        has_verified_login_field = (
            verification_migration in MigrationRecorder(connection).applied_migrations()
        )
        if has_verified_login_field:
            ownership_fields.append("login_email_verified_at")
        owners = AccountOwnership.objects.order_by("pk").values_list(*ownership_fields)
        owner_users = {}
        for owner in owners:
            owner_id, user_id, organization_id, email, email_key = owner[:5]
            owner_users[owner_id] = user_id
            email_verified_at = owner[5] if len(owner) > 5 else None
            user = users[user_id]
            identity = (
                f"ownership={owner_id} user={user_id} "
                f"organization={_scope(organization_id)}"
            )
            if user["superuser"] != (organization_id is None):
                emit(f"STAGED_OWNER_ROLE_MISMATCH {identity}")
            if (
                organization_id is not None
                and (user_id, organization_id) not in memberships
            ):
                emit(f"STAGED_OWNER_MISSING_MEMBERSHIP {identity}")
            for associated_org in sorted(user["organizations"] - {organization_id}):
                emit(
                    f"STAGED_OWNER_ASSOCIATION_MISMATCH {identity} "
                    f"associated_organization={associated_org}"
                )
            if email is None and email_key is None:
                emit(f"STAGED_OWNER_LOGIN_UNSET {identity}")
            elif email_verified_at is None:
                emit(f"STAGED_OWNER_LOGIN_UNVERIFIED {identity}")
            if email is None and email_key is None:
                continue
            if not _consistent_login_address(email, email_key):
                emit(
                    f"STAGED_LEGACY_LOGIN_INVALID ownership={owner_id} "
                    f"organization={_scope(organization_id)}",
                    related_user_id=user_id,
                )
            elif organization_id is not None and not policy_allows(
                user_id, organization_id, email
            ):
                emit(f"STAGED_OWNER_LOGIN_NOT_ALLOWED {identity}")
        addresses = ScopedLoginAddress.objects.order_by("pk").values_list(
            "pk",
            "ownership_id",
            "organization_id",
            "ownership__organization_id",
            "email",
            "email_key",
        )
        for (
            address_id,
            owner_id,
            address_org,
            owner_org,
            email,
            email_key,
        ) in addresses:
            if address_org != owner_org:
                emit(
                    f"STAGED_RESERVED_SCOPE_MISMATCH address={address_id} "
                    f"ownership={owner_id} address_organization={_scope(address_org)} "
                    f"owner_organization={_scope(owner_org)}",
                    related_user_id=owner_users.get(owner_id),
                )
            if not _consistent_login_address(email, email_key):
                emit(
                    f"STAGED_RESERVED_LOGIN_INVALID address={address_id} "
                    f"ownership={owner_id} organization={_scope(address_org)}",
                    related_user_id=owner_users.get(owner_id),
                )
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT o.id, a.id, o.organization_id
                FROM organizations_accountownership o
                JOIN organizations_scopedloginaddress a
                    ON o.login_email_key = a.email_key
                    AND (o.organization_id = a.organization_id OR
                        (o.organization_id IS NULL AND a.organization_id IS NULL))
                ORDER BY o.id, a.id
                """)
            for owner_id, address_id, organization_id in cursor:
                emit(
                    "STAGED_LOGIN_IDENTITY_COLLISION "
                    f"ownership={owner_id} address={address_id} "
                    f"organization={_scope(organization_id)}",
                    related_user_id=owner_users.get(owner_id),
                )
        return findings
