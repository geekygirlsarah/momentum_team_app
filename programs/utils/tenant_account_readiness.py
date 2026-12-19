"""Collect account ownership findings before a tenant-account transition."""

from collections import defaultdict
from dataclasses import dataclass

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder

from organizations.login_identity import normalize_login_email
from organizations.models import (
    AccountOwnership,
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
class ReadinessFinding:
    code: str
    details: str
    user_ids: tuple[int, ...]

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
