import os
import re
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.validators import URLValidator, validate_email
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View

from audit.events import AuditEvent
from audit.service import log_deletion, log_event
from organizations import domain_recovery
from organizations.domain_forms import OrganizationDomainRequestForm
from organizations.domain_utils import normalize_domain_hostname
from organizations.domain_verification import verify_domain_txt
from organizations.models import (
    Organization,
    OrganizationDomain,
    OrganizationInvitation,
    OrganizationSettings,
    organization_user_display_name,
)
from organizations.utils import (
    get_organization_email_settings,
    get_organization_momentum_url,
    get_organization_payment_settings,
    get_organization_timezone_name,
    update_organization_email_settings,
    update_organization_payment_settings,
    update_organization_sender_account,
    update_organization_sender_preferences,
    update_organization_settings,
)
from programs.constants import TEAM_TYPES
from programs.forms import (
    MentorAgreementForm,
    MentorOnboardingStepForm,
    OrganizationTimeZoneForm,
    PaymentInstructionsForm,
    ProfileRateLimitSettingsForm,
)
from programs.models import (
    BackgroundCheck,
    BackgroundCheckType,
    Enrollment,
    Group,
    MentorAgreement,
    MentorOnboardingStep,
    Program,
    RolePermission,
    SlidingScale,
    SlidingScaleSettings,
    Team,
)
from programs.permission_views import (
    ORDERS_SECTIONS,
    LeadMentorRequiredMixin,
    can_user_read,
    can_user_write,
    user_is_lead_mentor,
)
from programs.utils.profile_rate_limit import (
    PROFILE_RATE_LIMIT_COUNT_CHOICES,
    PROFILE_RATE_LIMIT_COUNT_SETTING,
    PROFILE_RATE_LIMIT_WINDOW_CHOICES,
    PROFILE_RATE_LIMIT_WINDOW_SETTING,
    get_profile_rate_limit_settings,
)

try:
    from attendance.models import KioskConfig
except ImportError:
    KioskConfig = None


ROLE_PERMISSION_SECTION_GROUPS = (
    {
        "name": "Student",
        "sections": (
            "student_info",
            "identity",
            "contact_address",
            "health_medical",
            "school",
            "cmu_andrew",
            "background_checks",
            "student_documents",
            "discord",
            "first_website",
            "parents_emergency",
            "other_details",
            "attendance",
        ),
    },
    {"name": "Adult", "sections": ("adult_info",)},
    {
        "name": "Payments",
        "sections": ("payments", "sliding_scale", "fees"),
    },
    {
        "name": "Programs",
        "sections": ("programs", "team_assignments", "program_groups"),
    },
    {"name": "Messaging", "sections": ("mail_merge",)},
    {"name": "Badges", "sections": ("badge_award", "badge_manage")},
    {
        "name": "Orders",
        "sections": (
            "orders-view",
            "orders-request",
            "orders-manage",
            "orders-shipping",
        ),
    },
    {"name": "Calendar", "sections": ("calendar",)},
    {"name": "Travel", "sections": ("travel_details",)},
)

ROLE_PERMISSION_DESCRIPTIONS = {
    "student_info": "General student profile information.",
    "identity": "Student names and identity details.",
    "contact_address": "Student contact information and home or mailing address.",
    "health_medical": "Student health conditions, allergies, and medical needs.",
    "school": "Student school, grade, and academic details.",
    "cmu_andrew": "Student CMU Andrew ID information.",
    "background_checks": "Student background-check records and status.",
    "student_documents": "Student signed forms and documents.",
    "discord": "Student Discord account and participation details.",
    "first_website": "Student FIRST website account information.",
    "parents_emergency": "Student parent, guardian, and emergency contacts.",
    "other_details": "Additional student profile details.",
    "attendance": "Student attendance and participation records.",
    "adult_info": "Adult profiles and contact information.",
    "payments": "Payment records and account balances.",
    "sliding_scale": "Sliding-scale eligibility and award details.",
    "fees": "Program fees and student fee assignments.",
    "programs": "Programs and student enrollment information.",
    "mail_merge": "Access to the mail-merge messaging tool.",
    "team_assignments": "Student team and role assignments.",
    "program_groups": "Program-specific groups and their membership.",
    "badge_award": "Award badges to students.",
    "badge_manage": "Create and manage badge definitions.",
    "orders-view": "View requested orders and their details.",
    "orders-request": "Submit item requests for orders.",
    "orders-manage": "Create and manage purchase orders.",
    "orders-shipping": "Add shipping information to orders.",
    "calendar": "Portal calendar events and details.",
    "travel_details": "Trip itineraries and participant travel details.",
}


SETTINGS_SECTION_GROUPS = (
    {
        "label": "People & Access",
        "sections": (
            {
                "key": "teams",
                "label": "Teams",
                "icon": "bi-people",
                "keywords": ["team", "roster"],
                "description": "Add and update teams, including their type, number, name, and color.",
            },
            {
                "key": "groups",
                "label": "Groups",
                "icon": "bi-tags",
                "keywords": ["program", "categories"],
                "description": "Manage program groups for active, upcoming, past, and inactive programs.",
            },
            {
                "key": "lead_mentors",
                "label": "Lead Mentors",
                "icon": "bi-person-badge",
                "keywords": ["invitations", "administrators", "staff"],
                "description": "Assign existing users or invite and manage organization Lead Mentors.",
                "badge_key": "pending_lead_mentor_invitation_count",
                "badge_label": "Unaccepted Lead Mentor invitations",
                "badge_variant": "bg-danger",
            },
            {
                "key": "org_accounts",
                "label": "Org Accounts",
                "icon": "bi-person-badge-fill",
                "keywords": ["username", "login", "accounts", "domains"],
                "description": "Configure organization account labels and email-domain restrictions for member roles.",
            },
            {
                "key": "permissions",
                "label": "Permissions",
                "icon": "bi-shield-lock",
                "keywords": ["roles", "access", "authorization"],
                "description": "Set role-based read and write access for system sections.",
            },
            {
                "key": "profile_access",
                "label": "Profile Access",
                "icon": "bi-shield-lock-fill",
                "keywords": ["rate limit", "profiles", "requests"],
                "description": "Limit rapid student and adult profile-page requests from regular mentors.",
            },
        ),
    },
    {
        "label": "Program Operations",
        "sections": (
            {
                "key": "kiosk_configs",
                "label": "Kiosk Sign-In",
                "icon": "bi-tablet",
                "keywords": ["kiosk", "attendance", "station"],
                "description": "Create and manage public sign-in stations linked to programs.",
            },
            {
                "key": "imports",
                "label": "Imports",
                "icon": "bi-cloud-upload",
                "keywords": ["csv", "excel", "upload", "data"],
                "description": "Import student, parent, mentor, and relationship records from CSV or Excel.",
            },
            {
                "key": "onboarding",
                "label": "Mentor Onboarding",
                "icon": "bi-list-check",
                "keywords": ["checklist", "steps", "mentors"],
                "description": "Configure built-in and custom mentor onboarding checklist steps.",
            },
            {
                "key": "agreements",
                "label": "Agreements",
                "icon": "bi-file-earmark-check",
                "keywords": ["contracts", "mentor", "documents"],
                "description": "Create, update, and activate mentor agreements and document versions.",
            },
            {
                "key": "background_checks",
                "label": "Clearances",
                "icon": "bi-shield-check",
                "keywords": ["background checks", "screening", "expiration"],
                "description": "Define clearance types, validity periods, applicable roles, and age criteria.",
            },
        ),
    },
    {
        "label": "Finance",
        "sections": (
            {
                "key": "sliding_scale_settings",
                "label": "Sliding Scale",
                "icon": "bi-percent",
                "keywords": ["financial aid", "discount", "income", "fees"],
                "description": "Review sliding-scale applications and configure income-based discount guidelines.",
                "badge_key": "pending_sliding_scale_count",
                "badge_label": "Pending sliding-scale applications",
                "badge_variant": "bg-danger",
            },
            {
                "key": "payment_instructions",
                "label": "Payment Instructions",
                "icon": "bi-credit-card",
                "keywords": ["payments", "parent", "online", "fees"],
                "description": "Set parent payment guidance and an optional online payment destination.",
            },
        ),
    },
    {
        "label": "Organization",
        "sections": (
            {
                "key": "portal_address",
                "label": "Portal Address",
                "icon": "bi-globe2",
                "keywords": ["domain", "timezone", "url", "dns"],
                "description": "View your portal address, set its time zone, and request custom domains.",
                "badge_key": "pending_domain_verification_count",
                "badge_label": "Domains awaiting DNS verification",
                "badge_variant": "bg-danger",
            },
            {
                "key": "branding",
                "label": "Branding",
                "icon": "bi-palette",
                "keywords": ["logo", "colors", "appearance"],
                "description": "Customize portal and email logos, colors, contact details, and template appearance.",
            },
            {
                "key": "email",
                "label": "Email Settings",
                "icon": "bi-envelope-at",
                "keywords": ["sender", "notifications", "reply-to", "emails"],
                "description": "Configure sender and reply-to details, notification options, and sender identities.",
            },
        ),
    },
)


SETTINGS_SECTION_KEYS = tuple(
    section["key"] for group in SETTINGS_SECTION_GROUPS for section in group["sections"]
)


def _settings_nav_groups(context):
    return [
        {
            "label": group["label"],
            "sections": [
                {
                    **section,
                    "badge": context.get(section.get("badge_key")),
                }
                for section in group["sections"]
            ],
        }
        for group in SETTINGS_SECTION_GROUPS
    ]


PUBLIC_EMAIL_PROVIDER_DOMAINS = frozenset(
    {
        "aol.com",
        "fastmail.com",
        "gmail.com",
        "gmx.com",
        "gmx.net",
        "googlemail.com",
        "hey.com",
        "hotmail.com",
        "icloud.com",
        "live.com",
        "mail.com",
        "me.com",
        "msn.com",
        "outlook.com",
        "pm.me",
        "proton.me",
        "protonmail.com",
        "qq.com",
        "yahoo.com",
        "yandex.com",
        "yandex.ru",
        "zoho.com",
    }
)

MENTOR_ONBOARDING_BUILT_IN_STEPS = (
    "Application approved",
    "Background clearances",
    "Organization agreements",
)


def _validate_email_address(value, label, *, allow_blank=True):
    value = str(value or "").strip()
    if not value and allow_blank:
        return ""
    try:
        validate_email(value)
    except ValidationError as exc:
        raise ValidationError(f"Enter a valid email address for {label}.") from exc
    return value


def _validate_sender_display_name(value):
    value = str(value or "").strip()
    if "\r" in value or "\n" in value:
        raise ValidationError("Sender display names must not contain line breaks.")
    return value


def _active_sender_domains(organization):
    return set(
        OrganizationDomain.objects.filter(
            organization=organization,
            status=OrganizationDomain.STATUS_ACTIVE,
            dns_verified_at__isnull=False,
            activated_at__isnull=False,
        ).values_list("hostname", flat=True)
    )


def _validate_sender_address(
    value, label, organization, *, expected_domain=None, allow_blank=True
):
    value = _validate_email_address(value, label, allow_blank=allow_blank)
    if not value:
        return value
    sender_domain = value.rsplit("@", 1)[1].lower().rstrip(".")
    if expected_domain and sender_domain != expected_domain:
        raise ValidationError(
            f"The {label} must use the configured custom email domain."
        )
    if sender_domain not in _active_sender_domains(organization):
        raise ValidationError(
            "Sender addresses must use an active, DNS-verified domain "
            "registered to this organization."
        )
    return value


def _validate_unique_email_domain(domain, organization):
    for data in OrganizationSettings.objects.exclude(
        organization=organization
    ).values_list("data", flat=True):
        email_settings = data.get("email_settings") if isinstance(data, dict) else None
        custom_domain = (
            email_settings.get("custom_domain")
            if isinstance(email_settings, dict)
            else None
        )
        existing_domain = (
            custom_domain.get("domain") if isinstance(custom_domain, dict) else ""
        )
        if str(existing_domain or "").strip().lower().rstrip(".") == domain:
            raise ValidationError(
                "This email custom domain is already configured for another organization."
            )


def _validate_https_logo_url(value, request):
    value = str(value or "").strip()
    if not value:
        return ""
    if value.startswith("/") and not value.startswith("//"):
        return f"https://{request.get_host()}{value}"
    if value.startswith("//"):
        raise ValidationError("Logo URLs must use https.")
    try:
        URLValidator(schemes=["https"])(value)
    except ValidationError as exc:
        raise ValidationError("Logo URLs must use https.") from exc
    return value


def _validate_org_email_domain(value):
    if not value:
        return ""
    try:
        domain = normalize_domain_hostname(value)
    except ValidationError as exc:
        raise ValidationError("Enter a valid organization email hostname.") from exc
    if any(
        domain == provider or domain.endswith(f".{provider}")
        for provider in PUBLIC_EMAIL_PROVIDER_DOMAINS
    ):
        raise ValidationError(
            "Use a custom organization domain, not a public email provider."
        )
    return domain


def _stored_notification_sender(organization):
    data = (
        OrganizationSettings.objects.filter(organization=organization)
        .values_list("data", flat=True)
        .first()
    )
    email_settings = data.get("email_settings") if isinstance(data, dict) else None
    value = (
        email_settings.get("notification_from_email")
        if isinstance(email_settings, dict)
        else None
    )
    return value if isinstance(value, str) else ""


def _request_organization(request):
    organization = getattr(request, "organization", None)
    if organization is None:
        raise Http404
    return organization


def _has_foreign_enrollments(field_name, resource, organization, program=None):
    ownership = {
        "organization": organization,
        "student__organization": organization,
        "program__organization": organization,
    }
    if program is not None:
        ownership["program"] = program
    return (
        Enrollment.objects.filter(**{field_name: resource})
        .exclude(**ownership)
        .exists()
    )


class PortalSettingsView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    template_name = "programs/settings.html"

    def get(self, request):
        org = _request_organization(request)
        active_tab = request.GET.get("tab")
        if active_tab not in SETTINGS_SECTION_KEYS:
            active_tab = None

        section_builders = {
            "teams": self._teams_context,
            "groups": self._groups_context,
            "lead_mentors": self._lead_mentors_context,
            "org_accounts": self._org_accounts_context,
            "permissions": self._permissions_context,
            "profile_access": self._profile_access_context,
            "kiosk_configs": self._kiosk_configs_context,
            "imports": self._imports_context,
            "onboarding": self._onboarding_context,
            "agreements": self._agreements_context,
            "background_checks": self._background_checks_context,
            "sliding_scale_settings": self._sliding_scale_context,
            "payment_instructions": self._payment_instructions_context,
            "portal_address": self._portal_address_context,
            "branding": self._branding_context,
            "email": self._email_context,
        }

        context = {
            "role": "LeadMentor",  # Required for base.html to show Nav correctly
            "organization": org,
            "active_tab": active_tab,
            "active_section_template": (
                "programs/partials/settings/_index.html"
                if active_tab is None
                else f"programs/partials/settings/{active_tab}.html"
            ),
            # Rendered as a badge in the settings navigation on every section.
            "pending_sliding_scale_count": (
                SlidingScale.objects.for_organization(org)
                .filter(status=SlidingScale.STATUS_PENDING)
                .count()
            ),
            "pending_lead_mentor_invitation_count": (
                OrganizationInvitation.objects.for_organization(org)
                .filter(
                    role="LeadMentor",
                    status=OrganizationInvitation.STATUS_PENDING,
                )
                .count()
            ),
            "pending_domain_verification_count": (
                OrganizationDomain.objects.for_organization(org)
                .filter(status=OrganizationDomain.STATUS_PENDING_VERIFICATION)
                .count()
            ),
        }
        if active_tab is not None:
            context.update(section_builders[active_tab](request, org))
        context["settings_nav_groups"] = _settings_nav_groups(context)
        return render(request, self.template_name, context)

    def _programs_queryset(self, org):
        return (
            Program.objects.for_organization(org)
            .prefetch_related(
                Prefetch(
                    "groups",
                    queryset=Group.objects.for_organization(org).filter(
                        program__organization=org
                    ),
                ),
            )
            .order_by("-active", "name")
        )

    def _attendance_programs(self, programs):
        return [p for p in programs if p.has_feature("attendance")]

    def _teams_context(self, request, org):
        return {
            "teams": Team.objects.for_organization(org),
            "team_types": TEAM_TYPES,
        }

    def _groups_context(self, request, org):
        programs = self._programs_queryset(org)
        active_upcoming_programs = []
        inactive_past_programs = []
        for program in programs:
            if program.status in ("Active", "Upcoming"):
                active_upcoming_programs.append(program)
            else:
                inactive_past_programs.append(program)
        active_upcoming_programs.sort(
            key=lambda program: (
                program.start_date is None,
                program.start_date or date.max,
                program.name.casefold(),
            )
        )
        inactive_past_programs.sort(
            key=lambda program: (
                program.end_date is None,
                date.max - program.end_date if program.end_date else timedelta.max,
                program.name.casefold(),
            )
        )
        return {
            "groups": (
                Group.objects.for_organization(org)
                .filter(program__organization=org)
                .select_related("program")
            ),
            "programs": programs,
            "active_upcoming_programs": active_upcoming_programs,
            "inactive_past_programs": inactive_past_programs,
        }

    def _lead_mentors_context(self, request, org):
        from django.contrib.auth import get_user_model

        from organizations.models import (
            OrganizationInvitation,
            UserOrganizationMembership,
        )

        User = get_user_model()

        lead_mentor_memberships = (
            UserOrganizationMembership.objects.filter(
                organization=org, role="LeadMentor", is_active=True
            )
            .select_related(
                "user", "user__adult_profile", "user__student_profile", "invited_by"
            )
            .order_by(
                "user__first_name", "user__last_name", "user__email", "user__username"
            )
        )
        lead_mentor_user_ids = set(
            lead_mentor_memberships.values_list("user_id", flat=True)
        )

        eligible_lead_mentor_users = (
            User.objects.filter(
                is_active=True,
                organization_memberships__organization=org,
                organization_memberships__is_active=True,
            )
            .exclude(id__in=lead_mentor_user_ids)
            .select_related("adult_profile", "student_profile")
            .order_by("first_name", "last_name", "email", "username")
            .distinct()
        )
        for user in eligible_lead_mentor_users:
            user.organization_display_name = organization_user_display_name(
                user, org.pk
            )

        pending_lead_mentor_invitations = (
            OrganizationInvitation.objects.filter(
                organization=org,
                role="LeadMentor",
                status=OrganizationInvitation.STATUS_PENDING,
            )
            .select_related(
                "invited_by",
                "invited_by__adult_profile",
                "invited_by__student_profile",
            )
            .order_by("-created_at")
        )
        for invitation in pending_lead_mentor_invitations:
            if invitation.invited_by:
                invitation.inviter_display_name = organization_user_display_name(
                    invitation.invited_by, org.pk
                )

        return {
            "lead_mentor_memberships": lead_mentor_memberships,
            "eligible_lead_mentor_users": eligible_lead_mentor_users,
            "pending_lead_mentor_invitations": pending_lead_mentor_invitations,
        }

    def _org_accounts_context(self, request, org):
        # Organization account fields are supplied by the shared organization
        # context processor.
        return {}

    def _permissions_context(self, request, org):
        sections = RolePermission.SECTION_CHOICES
        roles = RolePermission.ROLE_CHOICES

        # Ensure all combinations exist for this organization
        for role_code, role_name in roles:
            for section_code, section_name in sections:
                # Orders content is scoped to students/mentors by default, so the
                # auto-created rows must not inherit the model default (all
                # roles enabled); a Lead Mentor can flip these in the UI later.
                defaults = {}
                if section_code in ORDERS_SECTIONS:
                    orders_ok = role_code in ("Mentor", "Student")
                    defaults = {
                        "can_read": orders_ok,
                        "can_write": orders_ok,
                    }
                elif section_code == "travel_details":
                    defaults = {
                        "can_read": role_code == "Mentor",
                        "can_write": False,
                    }
                elif section_code in ("mail_merge", "program_groups"):
                    defaults = {"can_read": False, "can_write": False}
                RolePermission.objects.get_or_create(
                    organization=org,
                    role=role_code,
                    section=section_code,
                    defaults=defaults,
                )

        permissions = RolePermission.objects.for_organization(org)

        # Keep the original flat rows in context for existing settings consumers,
        # while also preparing category groups for the matrix display.
        grouped_permissions = []
        permission_groups = [
            {"name": group["name"], "permissions": []}
            for group in ROLE_PERMISSION_SECTION_GROUPS
        ]
        permission_groups_by_name = {
            group["name"]: group for group in permission_groups
        }
        section_group_names = {
            section_code: group["name"]
            for group in ROLE_PERMISSION_SECTION_GROUPS
            for section_code in group["sections"]
        }
        for section_code, section_name in sections:
            active_column = ORDERS_SECTIONS.get(section_code)
            is_mail_merge = section_code == "mail_merge"
            mentor_only = section_code in (
                "mail_merge",
                "program_groups",
                "travel_details",
            )
            uses_read = (
                is_mail_merge or active_column is None or active_column == "view"
            )
            uses_write = not is_mail_merge and (
                active_column is None or active_column != "view"
            )
            item = {
                "name": section_name,
                "label": section_name.partition(" - ")[2] or section_name,
                "description": ROLE_PERMISSION_DESCRIPTIONS[section_code],
                "mentor": permissions.filter(
                    section=section_code, role="Mentor"
                ).first(),
                "parent": (
                    None
                    if mentor_only
                    else permissions.filter(section=section_code, role="Parent").first()
                ),
                "student": (
                    None
                    if mentor_only
                    else permissions.filter(
                        section=section_code, role="Student"
                    ).first()
                ),
                "orders_section": section_code in ORDERS_SECTIONS,
                "uses_read": uses_read,
                "uses_write": uses_write,
            }
            grouped_permissions.append(item)
            permission_groups_by_name[section_group_names[section_code]][
                "permissions"
            ].append(item)

        return {
            "grouped_permissions": grouped_permissions,
            "permission_groups": permission_groups,
            "sections": sections,
        }

    def _profile_access_context(self, request, org):
        profile_rate_limit_settings = get_profile_rate_limit_settings(org)
        profile_rate_limit_form = ProfileRateLimitSettingsForm(
            initial={
                "profile_rate_limit_count": (
                    profile_rate_limit_settings["count"]
                    if profile_rate_limit_settings["count"]
                    in PROFILE_RATE_LIMIT_COUNT_CHOICES
                    else PROFILE_RATE_LIMIT_COUNT_CHOICES[-1]
                ),
                "profile_rate_limit_window_seconds": (
                    profile_rate_limit_settings["window_seconds"]
                    if profile_rate_limit_settings["window_seconds"]
                    in PROFILE_RATE_LIMIT_WINDOW_CHOICES
                    else PROFILE_RATE_LIMIT_WINDOW_CHOICES[0]
                ),
            }
        )
        return {
            "profile_rate_limit_settings": profile_rate_limit_settings,
            "profile_rate_limit_form": profile_rate_limit_form,
        }

    def _kiosk_configs_context(self, request, org):
        kiosk_configs = None
        if KioskConfig:
            kiosk_configs = (
                KioskConfig.objects.for_organization(org)
                .filter(program__organization=org)
                .select_related("program")
            )
        return {
            "kiosk_configs": kiosk_configs,
            "attendance_programs": self._attendance_programs(
                self._programs_queryset(org)
            ),
        }

    def _imports_context(self, request, org):
        programs = self._programs_queryset(org)
        return {
            "programs": programs,
            "attendance_programs": self._attendance_programs(programs),
        }

    def _onboarding_context(self, request, org):
        mentor_onboarding_steps = (
            MentorOnboardingStep.objects.for_organization(org)
            .filter(organization=org)
            .order_by("display_order", "title", "pk")
        )
        mentor_onboarding_step_forms = getattr(
            request, "_mentor_onboarding_step_forms", None
        )
        if mentor_onboarding_step_forms is None:
            mentor_onboarding_step_forms = [
                {
                    "step": step,
                    "form": MentorOnboardingStepForm(
                        instance=step, prefix=f"step-{step.pk}"
                    ),
                }
                for step in mentor_onboarding_steps
            ]
        for index, item in enumerate(mentor_onboarding_step_forms, start=1):
            item["number"] = len(MENTOR_ONBOARDING_BUILT_IN_STEPS) + index

        return {
            "mentor_onboarding_steps": mentor_onboarding_steps,
            "mentor_onboarding_step_forms": mentor_onboarding_step_forms,
            "mentor_onboarding_builtin_steps": MENTOR_ONBOARDING_BUILT_IN_STEPS,
            "mentor_onboarding_builtin_step_count": len(
                MENTOR_ONBOARDING_BUILT_IN_STEPS
            ),
            "mentor_onboarding_step_form": MentorOnboardingStepForm(),
        }

    def _agreements_context(self, request, org):
        agreements = MentorAgreement.objects.for_organization(org)
        return {
            "mentor_agreements": agreements.order_by("slug", "-version"),
            "mentor_agreement_slugs": agreements.values_list(
                "slug", flat=True
            ).distinct(),
        }

    def _background_checks_context(self, request, org):
        return {
            "background_check_types": BackgroundCheckType.objects.for_organization(
                org
            ).order_by("display_order", "name"),
        }

    def _sliding_scale_context(self, request, org):
        return {
            "sliding_scale_settings": SlidingScaleSettings.get_solo(
                request.organization
            ),
        }

    def _payment_instructions_context(self, request, org):
        return {"payment_settings": get_organization_payment_settings(org)}

    def _portal_address_context(self, request, org):
        organization_domains = (
            OrganizationDomain.objects.for_organization(org).order_by(
                "-created_at", "hostname"
            )
            if org
            else OrganizationDomain.objects.none()
        )
        return {
            "organization_domains": organization_domains,
            "momentum_portal_url": get_organization_momentum_url(org),
            "organization_time_zone": get_organization_timezone_name(org),
            "organization_time_zone_form": OrganizationTimeZoneForm(
                initial={"time_zone": get_organization_timezone_name(org)}
            ),
        }

    def _branding_context(self, request, org):
        return {"email_settings": get_organization_email_settings(org)}

    def _email_context(self, request, org):
        return {
            "email_settings": get_organization_email_settings(org),
            "notification_from_override": _stored_notification_sender(org),
            "momentum_sender_email": getattr(settings, "NOTIFICATION_FROM_EMAIL", None)
            or settings.DEFAULT_FROM_EMAIL,
        }


class PortalTimeZoneSettingsView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Update the resolved organization's display time zone."""

    def post(self, request):
        organization = _request_organization(request)
        form = OrganizationTimeZoneForm(request.POST)
        if not form.is_valid():
            error = form.errors.get("time_zone", ["Enter a valid IANA time zone."])[0]
            messages.error(request, error)
            return redirect("/programs/settings/?tab=portal_address")

        update_organization_settings(
            organization, {"time_zone": form.cleaned_data["time_zone"]}
        )
        messages.success(request, "Organization time zone updated successfully.")
        return redirect("/programs/settings/?tab=portal_address")


class PortalProfileRateLimitSettingsView(
    LoginRequiredMixin, LeadMentorRequiredMixin, View
):
    """Update the current organization's bounded profile-view limits."""

    def post(self, request):
        organization = _request_organization(request)
        form = ProfileRateLimitSettingsForm(request.POST)
        if not form.is_valid():
            messages.error(
                request,
                "Choose one of the available profile access limits and time windows.",
            )
            return redirect("/programs/settings/?tab=profile_access")

        before = get_profile_rate_limit_settings(organization)
        new_settings = {
            PROFILE_RATE_LIMIT_COUNT_SETTING: int(
                form.cleaned_data["profile_rate_limit_count"]
            ),
            PROFILE_RATE_LIMIT_WINDOW_SETTING: int(
                form.cleaned_data["profile_rate_limit_window_seconds"]
            ),
        }
        update_organization_settings(organization, new_settings)
        after = get_profile_rate_limit_settings(organization)
        log_event(
            request=request,
            event=AuditEvent.ORGANIZATION_UPDATED,
            resource=organization,
            before=before,
            after=after,
            notes="Updated organization profile access limits.",
        )
        messages.success(request, "Profile access limits updated successfully.")
        return redirect("/programs/settings/?tab=profile_access")


class PortalPaymentInstructionsView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Update payment guidance for the resolved organization."""

    def post(self, request):
        organization = _request_organization(request)
        form = PaymentInstructionsForm(request.POST)
        if not form.is_valid():
            messages.error(
                request,
                "Enter valid payment instructions and an HTTP(S) online payment URL.",
            )
            return redirect("/programs/settings/?tab=payment_instructions")

        before = get_organization_payment_settings(organization)
        update_organization_payment_settings(
            organization,
            instructions=form.cleaned_data["payment_instructions"],
            online_payment_url=form.cleaned_data["online_payment_url"],
        )
        after = get_organization_payment_settings(organization)
        log_event(
            request=request,
            event=AuditEvent.ORGANIZATION_UPDATED,
            resource=organization,
            before={
                "payment_instructions_configured": bool(before["instructions"]),
                "online_payment_configured": bool(before["online_payment_url"]),
            },
            after={
                "payment_instructions_configured": bool(after["instructions"]),
                "online_payment_configured": bool(after["online_payment_url"]),
            },
            notes="Updated parent payment instructions.",
        )
        messages.success(request, "Payment instructions updated successfully.")
        return redirect("/programs/settings/?tab=payment_instructions")


class PortalSlidingScaleSettingsView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Handles updates to the portal-wide sliding scale calculation settings."""

    def post(self, request):
        settings_obj = SlidingScaleSettings.get_solo(request.organization)
        fields = [
            "base_amount",
            "additional_member_amount",
            "low_multiplier",
            "high_multiplier",
        ]
        try:
            for field in fields:
                value = request.POST.get(field)
                setattr(settings_obj, field, Decimal(value))
        except (TypeError, InvalidOperation):
            messages.error(request, "Please enter valid numbers for all fields.")
            return redirect("/programs/settings/?tab=sliding_scale_settings")

        settings_obj.save()
        messages.success(request, "Sliding scale settings updated successfully.")
        return redirect("/programs/settings/?tab=sliding_scale_settings")


class PortalPermissionsUpdateView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Handles the 'update_permissions' action from the settings page."""

    def post(self, request):
        org = getattr(request, "organization", None)
        if not org:
            messages.error(request, "No organization is selected.")
            return redirect("/programs/settings/?tab=permissions")
        permissions = RolePermission.objects.for_organization(org)
        for perm in permissions:
            perm_key = f"perm_{perm.id}"
            if perm_key in request.POST:
                val = request.POST.get(perm_key)
                if val == "write":
                    perm.can_read = True
                    perm.can_write = True
                elif val == "read":
                    perm.can_read = True
                    perm.can_write = False
                else:  # "none"
                    perm.can_read = False
                    perm.can_write = False
            else:
                read_key = f"read_{perm.id}"
                write_key = f"write_{perm.id}"
                perm.can_read = read_key in request.POST
                perm.can_write = write_key in request.POST
            if perm.section == "mail_merge":
                perm.can_write = False
            if org and perm.organization is None:
                perm.organization = org
            perm.save()
        messages.success(request, "Permissions updated successfully.")
        return redirect("/programs/settings/?tab=permissions")


class PortalTeamView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Handles add/delete/update actions for Teams from the settings page."""

    def post(self, request):
        organization = _request_organization(request)
        action = request.POST.get("action")

        if action == "add_team":
            team_type = request.POST.get("team_type")
            number = request.POST.get("number")
            name = request.POST.get("name")
            color = request.POST.get("color")
            if team_type and number:
                Team.objects.create(
                    organization=organization,
                    team_type=team_type,
                    number=number,
                    name=name,
                    color=color,
                )
                messages.success(request, f"Team {team_type} {number} added.")
            return redirect("/programs/settings/?tab=teams")

        elif action == "delete_team":
            team_id = request.POST.get("team_id")
            if team_id:
                team = (
                    Team.objects.for_organization(organization)
                    .filter(id=team_id)
                    .first()
                )
                if team:
                    if _has_foreign_enrollments("team", team, organization):
                        messages.error(
                            request,
                            "This team cannot be deleted while it is linked to records owned by another organization.",
                        )
                        return redirect("/programs/settings/?tab=teams")
                    log_deletion(
                        resource=team,
                        request=request,
                        before={
                            "team_type": team.team_type,
                            "number": team.number,
                            "name": team.name,
                            "color": team.color,
                        },
                        notes="Team deleted from Portal Settings.",
                    )
                    team.delete()
                messages.success(request, "Team deleted.")
            return redirect("/programs/settings/?tab=teams")

        elif action == "update_team":
            team_id = request.POST.get("team_id")
            team_type = request.POST.get("team_type")
            number = request.POST.get("number")
            name = request.POST.get("name")
            color = request.POST.get("color")
            if team_id:
                team = (
                    Team.objects.for_organization(organization)
                    .filter(id=team_id)
                    .first()
                )
                if team:
                    team.team_type = team_type
                    team.number = number
                    team.name = name
                    team.color = color
                    team.save()
                    messages.success(request, "Team updated.")
            return redirect("/programs/settings/?tab=teams")

        return redirect("/programs/settings/?tab=teams")


class ProgramGroupsView(LoginRequiredMixin, View):
    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return super().dispatch(request, *args, **kwargs)
        organization = _request_organization(request)
        self.program = get_object_or_404(
            Program.objects.for_organization(organization), pk=kwargs["pk"]
        )
        if not can_user_read(request.user, "programs", self.program, org=organization):
            messages.error(request, "You do not have permission to view this program.")
            return redirect("home")
        if not can_user_read(
            request.user, "program_groups", self.program, org=organization
        ):
            messages.error(
                request, "You do not have permission to view program groups."
            )
            return redirect("home")
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, pk):
        organization = request.organization
        return render(
            request,
            "programs/groups.html",
            {
                "program": self.program,
                "groups": Group.objects.for_organization(organization).filter(
                    program=self.program, program__organization=organization
                ),
                "can_edit_groups": can_user_write(
                    request.user, "program_groups", self.program, org=organization
                ),
                "can_delete_groups": user_is_lead_mentor(
                    request.user, org=organization
                ),
            },
        )

    def post(self, request, pk):
        organization = request.organization
        destination = redirect("program_groups", pk=pk)
        action = request.POST.get("action")
        if not can_user_write(
            request.user, "program_groups", self.program, org=organization
        ):
            messages.error(
                request, "You do not have permission to edit program groups."
            )
            return destination
        if action not in ("add_group", "update_group", "delete_group"):
            messages.error(request, "Unknown group action.")
            return destination
        group = None
        if action != "add_group":
            group_id = request.POST.get("group_id", "")
            if (
                not group_id.isascii()
                or not group_id.isdecimal()
                or len(group_id) > 19
                or int(group_id) > 9223372036854775807
            ):
                messages.error(request, "That group could not be found.")
                return destination
            group = get_object_or_404(
                Group.objects.for_organization(organization),
                pk=group_id,
                program=self.program,
                program__organization=organization,
            )
        if action == "delete_group":
            if not user_is_lead_mentor(request.user, org=organization):
                messages.error(request, "Only Lead Mentors can delete groups.")
                return destination
            from orders.models import OrderItem

            if (
                _has_foreign_enrollments(
                    "groups", group, organization, program=self.program
                )
                or OrderItem.objects.filter(groups=group)
                .exclude(organization=organization)
                .exists()
            ):
                messages.error(
                    request,
                    "This group is linked to records owned by another organization and cannot be deleted.",
                )
                return destination
            log_deletion(
                resource=group,
                request=request,
                before={
                    "name": group.name,
                    "color": group.color,
                    "program_id": group.program_id,
                },
                notes="Program group deleted from program settings.",
            )
            group.delete()
            messages.success(request, "Group deleted.")
            return destination

        name = request.POST.get("name", "").strip()
        color = request.POST.get("color", "")
        if not name or len(name) > 100 or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            messages.error(request, "Enter a group name and a valid color.")
            return destination
        duplicates = Group.objects.for_organization(organization).filter(
            program=self.program, name=name
        )
        if group is not None:
            duplicates = duplicates.exclude(pk=group.pk)
        if duplicates.exists():
            messages.error(
                request, "A group with that name already exists in this program."
            )
            return destination
        try:
            with transaction.atomic():
                if group is None:
                    Group.objects.create(
                        organization=organization,
                        program=self.program,
                        name=name,
                        color=color,
                    )
                else:
                    group.name = name
                    group.color = color
                    group.save()
        except IntegrityError:
            messages.error(
                request, "The group could not be saved. Check its name and try again."
            )
            return destination
        messages.success(request, "Group saved.")
        return destination


class PortalGroupView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Manage program-specific groups from Portal Settings."""

    def post(self, request):
        organization = _request_organization(request)
        action = request.POST.get("action")
        group_id = request.POST.get("group_id")
        program_id = request.POST.get("program_id")

        if action == "add_group":
            name = request.POST.get("name", "").strip()
            color = request.POST.get("color")
            program = (
                Program.objects.for_organization(organization)
                .filter(pk=program_id)
                .first()
            )
            if program is None or not name:
                messages.error(request, "Choose a program and enter a group name.")
                return redirect("/programs/settings/?tab=groups")
            Group.objects.create(
                organization=organization,
                program=program,
                name=name,
                color=color,
            )
            messages.success(request, f"Group {name} added.")
            return redirect("/programs/settings/?tab=groups")

        if action in ("update_group", "delete_group"):
            group = (
                Group.objects.for_organization(organization)
                .filter(program__organization=organization, pk=group_id)
                .first()
            )
            if group is None:
                messages.error(request, "That group could not be found.")
                return redirect("/programs/settings/?tab=groups")

            if action == "update_group":
                name = request.POST.get("name", "").strip()
                if not name:
                    messages.error(request, "Group names cannot be blank.")
                else:
                    group.name = name
                    group.color = request.POST.get("color")
                    group.save()
                    messages.success(request, "Group updated.")
                return redirect("/programs/settings/?tab=groups")

            from orders.models import OrderItem

            if (
                _has_foreign_enrollments(
                    "groups", group, organization, program=group.program
                )
                or OrderItem.objects.filter(groups=group)
                .exclude(organization=organization)
                .exists()
            ):
                messages.error(
                    request,
                    "This group is linked to records owned by another organization and cannot be deleted.",
                )
                return redirect("/programs/settings/?tab=groups")
            log_deletion(
                resource=group,
                request=request,
                before={
                    "name": group.name,
                    "color": group.color,
                    "program_id": group.program_id,
                },
                notes="Program group deleted from Portal Settings.",
            )
            group.delete()
            messages.success(request, "Group deleted.")
            return redirect("/programs/settings/?tab=groups")

        messages.error(request, "Unknown group action.")
        return redirect("/programs/settings/?tab=groups")


class PortalKioskView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Handles add/delete/toggle actions for Kiosks from the settings page."""

    def post(self, request):
        organization = _request_organization(request)
        action = request.POST.get("action")

        if action == "add_kiosk_config" and KioskConfig:
            label = request.POST.get("label", "").strip()
            program_id = request.POST.get("program_id")
            if label and program_id:
                program = (
                    Program.objects.for_organization(organization)
                    .filter(pk=program_id)
                    .first()
                )
                if program is not None:
                    KioskConfig.objects.create(
                        organization=organization,
                        label=label,
                        program=program,
                    )
                    messages.success(request, f"Kiosk '{label}' added.")
            return redirect("/programs/settings/?tab=kiosk_configs")

        elif action == "delete_kiosk_config" and KioskConfig:
            kiosk_config_id = request.POST.get("kiosk_config_id")
            if kiosk_config_id:
                kiosk = (
                    KioskConfig.objects.for_organization(organization)
                    .filter(program__organization=organization, id=kiosk_config_id)
                    .first()
                )
                if kiosk:
                    log_deletion(
                        resource=kiosk,
                        request=request,
                        before={
                            "label": kiosk.label,
                            "program_id": kiosk.program_id,
                            "is_active": kiosk.is_active,
                        },
                        notes="Kiosk configuration deleted from Portal Settings.",
                    )
                    kiosk.delete()
                messages.success(request, "Kiosk configuration deleted.")
            return redirect("/programs/settings/?tab=kiosk_configs")

        elif action == "toggle_kiosk_config" and KioskConfig:
            kiosk_config_id = request.POST.get("kiosk_config_id")
            if kiosk_config_id:
                kiosk = (
                    KioskConfig.objects.for_organization(organization)
                    .filter(program__organization=organization, id=kiosk_config_id)
                    .first()
                )
                if kiosk:
                    kiosk.is_active = not kiosk.is_active
                    kiosk.save(update_fields=["is_active"])
                    state = "activated" if kiosk.is_active else "deactivated"
                    messages.success(request, f"Kiosk '{kiosk.label}' {state}.")
            return redirect("/programs/settings/?tab=kiosk_configs")

        return redirect("/programs/settings/?tab=kiosk_configs")


class PortalAgreementView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Handles create / update / toggle / delete actions for Mentor Agreements."""

    def post(self, request):
        org = getattr(request, "organization", None)
        if org is None:
            raise Http404
        agreements = MentorAgreement.objects.for_organization(org)
        action = request.POST.get("action")

        if action == "add_agreement":
            form = MentorAgreementForm(request.POST, request.FILES)
            if form.is_valid():
                slug = form.cleaned_data["slug"]
                version = (
                    agreements.filter(slug=slug)
                    .order_by("-version")
                    .values_list("version", flat=True)
                    .first()
                )
                version = (version or 0) + 1
                agreement = form.save(commit=False)
                agreement.organization = org
                agreement.version = version
                if not agreement.effective_date:
                    agreement.effective_date = date.today()
                agreement.save()
                messages.success(
                    request,
                    f"Agreement '{agreement.title}' created (version {version}).",
                )
            else:
                messages.error(request, "Please correct the errors below.")
            return redirect("/programs/settings/?tab=agreements")

        elif action == "update_agreement":
            agreement_id = request.POST.get("agreement_id")
            try:
                agreement = agreements.get(pk=agreement_id)
            except MentorAgreement.DoesNotExist:
                messages.error(request, "Agreement not found.")
                return redirect("/programs/settings/?tab=agreements")

            old_content = agreement.content
            old_doc = agreement.document
            form = MentorAgreementForm(request.POST, request.FILES, instance=agreement)
            if form.is_valid():
                new_agreement = form.save(commit=False)
                content_changed = new_agreement.content != old_content
                doc_changed = (
                    "document" in form.changed_data
                    and new_agreement.document
                    and new_agreement.document != old_doc
                )
                if content_changed or doc_changed:
                    # Create new version
                    version = (
                        agreements.filter(slug=agreement.slug)
                        .order_by("-version")
                        .values_list("version", flat=True)
                        .first()
                    )
                    new_agreement.version = (version or 0) + 1
                    new_agreement.organization = org
                    new_agreement.pk = None
                    new_agreement.created_at = None
                    new_agreement.updated_at = None
                    if not new_agreement.effective_date:
                        new_agreement.effective_date = date.today()
                    new_agreement.save()
                    messages.success(
                        request,
                        f"Agreement '{new_agreement.title}' updated as version {new_agreement.version}.",
                    )
                else:
                    # No content change — just update metadata (title, is_active, etc.)
                    form.save()
                    messages.success(
                        request,
                        f"Agreement '{agreement.title}' metadata updated.",
                    )
            else:
                messages.error(request, "Please correct the errors below.")
            return redirect("/programs/settings/?tab=agreements")

        elif action == "toggle_agreement":
            agreement_id = request.POST.get("agreement_id")
            try:
                agreement = agreements.get(pk=agreement_id)
                agreement.is_active = not agreement.is_active
                agreement.save(update_fields=["is_active"])
                state = "activated" if agreement.is_active else "deactivated"
                messages.success(request, f"Agreement '{agreement.title}' {state}.")
            except MentorAgreement.DoesNotExist:
                messages.error(request, "Agreement not found.")
            return redirect("/programs/settings/?tab=agreements")

        elif action == "delete_agreement":
            agreement_id = request.POST.get("agreement_id")
            try:
                agreement = agreements.get(pk=agreement_id)
                title = agreement.title
                from programs.models import (
                    MentorAgreementAcceptance,
                    MentorAgreementSubmission,
                )

                with transaction.atomic():
                    version_ids = list(
                        agreements.select_for_update()
                        .filter(slug=agreement.slug)
                        .values_list("pk", flat=True)
                    )
                    if agreement.pk not in version_ids:
                        raise MentorAgreement.DoesNotExist
                    versions = agreements.filter(pk__in=version_ids)
                    acceptances = MentorAgreementAcceptance.objects.filter(
                        agreement__in=versions
                    )
                    submissions = MentorAgreementSubmission.objects.filter(
                        agreement__in=versions
                    )
                    list(acceptances.select_for_update().values_list("pk", flat=True))
                    list(submissions.select_for_update().values_list("pk", flat=True))
                    if any(
                        records.exclude(
                            organization=org, adult__organization=org
                        ).exists()
                        for records in (acceptances, submissions)
                    ):
                        messages.error(
                            request,
                            "Agreement has inconsistent records and cannot be deleted. "
                            "Contact a platform administrator for review.",
                        )
                        return redirect("/programs/settings/?tab=agreements")
                    acceptance_count = acceptances.count()
                    count = len(version_ids)
                    log_deletion(
                        resource=agreement,
                        request=request,
                        before={
                            "title": title,
                            "slug": agreement.slug,
                            "version_count": count,
                            "acceptance_count": acceptance_count,
                        },
                        notes=(
                            f"Mentor agreement '{title}' and {count} version(s) deleted "
                            f"({acceptance_count} acceptance record(s) removed)."
                        ),
                    )
                    acceptances.delete()
                    versions.delete()
                messages.success(
                    request,
                    f"Agreement '{title}' and {count} version(s) deleted.",
                )
            except MentorAgreement.DoesNotExist:
                messages.error(request, "Agreement not found.")
            return redirect("/programs/settings/?tab=agreements")

        return redirect("/programs/settings/?tab=agreements")


class PortalEmailSettingsView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Handles updating organization email settings and sender identities from Portal Settings."""

    def post(self, request):
        org = getattr(request, "organization", None)
        if not org:
            messages.error(request, "No organization is selected.")
            return redirect("/programs/settings/?tab=branding")

        action = request.POST.get("action")
        email_cfg = get_organization_email_settings(org)
        email_cfg["notification_from_email"] = _stored_notification_sender(org)

        if action == "update_branding":
            branding_settings = {}
            primary_color = (
                request.POST.get("primary_color", "").strip()
                or email_cfg.get("primary_color")
                or "#334155"
            )
            secondary_color = (
                request.POST.get("secondary_color", "").strip()
                or email_cfg.get("secondary_color")
                or "#f8f9fa"
            )
            header_text_color = (
                request.POST.get("header_text_color", "").strip()
                or email_cfg.get("header_text_color")
                or "#ffffff"
            )
            organization_name = (
                request.POST.get("organization_name", "").strip()
                or email_cfg.get("organization_name")
                or org.name
            )
            address_line1 = request.POST.get("address_line1", "").strip()
            address_line2 = request.POST.get("address_line2", "").strip()
            footer_text = request.POST.get("footer_text", "").strip()
            contact_name = request.POST.get("contact_name", "").strip()
            contact_email = request.POST.get("contact_email", "").strip()

            try:
                contact_email = _validate_email_address(contact_email, "contact email")
                for role in ("logo", "wordmark", "host_logo"):
                    url_key = f"{role}_url"
                    logo_url = request.POST.get(url_key, "").strip()
                    remove_logo = request.POST.get(f"remove_{role}") in (
                        "1",
                        "true",
                        "on",
                        True,
                    )
                    logo_file = request.FILES.get(f"{role}_file")
                    if remove_logo:
                        logo_url = ""
                    elif logo_file:
                        try:
                            from django.utils.text import slugify
                            from PIL import Image

                            img = Image.open(logo_file)
                            img.verify()
                            logo_file.seek(0)

                            fmt = (getattr(img, "format", "") or "").upper()
                            allowed_formats = {
                                "PNG": ".png",
                                "JPEG": ".jpg",
                                "GIF": ".gif",
                                "WEBP": ".webp",
                            }
                            if fmt not in allowed_formats:
                                raise ValueError(
                                    f"Unsupported image format: {fmt or 'unknown'}"
                                )

                            ext = allowed_formats[fmt]
                            safe_slug = slugify(org.slug) or "org"
                            filename = f"org_logos/{safe_slug}_{role}_{uuid.uuid4().hex[:8]}{ext}"
                            saved_path = default_storage.save(filename, logo_file)
                            logo_url = default_storage.url(saved_path)
                        except Exception as exc:
                            messages.error(request, f"Invalid logo image file: {exc}")
                            return redirect("/programs/settings/?tab=branding")
                    elif url_key not in request.POST:
                        continue
                    branding_settings[url_key] = _validate_https_logo_url(
                        logo_url, request
                    )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect("/programs/settings/?tab=branding")

            branding_settings.update(
                {
                    "primary_color": primary_color,
                    "secondary_color": secondary_color,
                    "header_text_color": header_text_color,
                    "organization_name": organization_name,
                    "address_line1": address_line1,
                    "address_line2": address_line2,
                    "footer_text": footer_text,
                    "contact_name": contact_name,
                    "contact_email": contact_email,
                }
            )

            update_organization_email_settings(org, branding_settings)
            messages.success(
                request, "Email branding & template settings updated successfully."
            )
            return redirect("/programs/settings/?tab=branding")

        elif action == "update_email_settings":
            sender_display_name = request.POST.get("sender_display_name", "")
            reply_to_email = request.POST.get("reply_to_email", "")
            notification_from_email = request.POST.get("notification_from_email", "")

            custom_domain_enabled = request.POST.get("custom_domain_enabled") in (
                "on",
                "true",
                "1",
                True,
            )
            custom_domain_domain = request.POST.get("custom_domain_domain", "")
            custom_domain_from_email = request.POST.get("custom_domain_from_email", "")

            try:
                sender_display_name = _validate_sender_display_name(sender_display_name)
                reply_to_email = _validate_email_address(
                    reply_to_email, "reply-to address"
                )
                notification_from_email = _validate_sender_address(
                    notification_from_email,
                    "notification sender",
                    org,
                )
                custom_domain_domain = (
                    normalize_domain_hostname(custom_domain_domain)
                    if custom_domain_domain
                    else ""
                )
                if custom_domain_domain:
                    _validate_unique_email_domain(custom_domain_domain, org)
                if custom_domain_enabled and not custom_domain_domain:
                    raise ValidationError(
                        "Enter a custom email domain before enabling it."
                    )
                if (
                    custom_domain_enabled
                    and custom_domain_domain not in _active_sender_domains(org)
                ):
                    raise ValidationError(
                        "The custom email domain must be active and DNS-verified "
                        "for this organization before it can be enabled."
                    )
                if custom_domain_from_email and not custom_domain_domain:
                    raise ValidationError(
                        "Set the custom email domain before its sender address."
                    )
                custom_domain_from_email = _validate_sender_address(
                    custom_domain_from_email,
                    "custom-domain sender",
                    org,
                    expected_domain=custom_domain_domain or None,
                )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect("/programs/settings/?tab=email")

            update_organization_email_settings(
                org,
                {
                    "sender_display_name": sender_display_name,
                    "reply_to_email": reply_to_email,
                    "notification_from_email": notification_from_email,
                    "custom_domain": {
                        "enabled": custom_domain_enabled,
                        "domain": custom_domain_domain,
                        "from_email": custom_domain_from_email,
                    },
                },
            )
            messages.success(request, "Email settings updated successfully.")
            return redirect("/programs/settings/?tab=email")

        elif action == "update_sender_preferences":
            default_sender = request.POST.get("default_sender_account", "")
            allow_momentum = request.POST.get("allow_momentum_sender") == "on"
            if not update_organization_sender_preferences(
                org, default_sender=default_sender, allow_momentum=allow_momentum
            ):
                messages.error(request, "Choose an available sender identity.")
            else:
                messages.success(request, "Messaging sender preferences updated.")
            return redirect("/programs/settings/?tab=email")

        elif action == "add_sender_account":
            key = request.POST.get("key", "").strip().lower()
            display_name = request.POST.get("display_name", "")
            email = request.POST.get("email", "")
            reply_to = request.POST.get("reply_to", "")

            if not key or not email:
                messages.error(
                    request, "Key and email are required for sender identities."
                )
                return redirect("/programs/settings/?tab=email")

            try:
                display_name = _validate_sender_display_name(display_name)
                email = _validate_sender_address(
                    email, "sender identity", org, allow_blank=False
                )
                reply_to = _validate_email_address(
                    reply_to or email, "sender reply-to address"
                )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect("/programs/settings/?tab=email")

            added = update_organization_sender_account(
                org,
                action="add",
                key=key,
                account={
                    "key": key,
                    "display_name": display_name,
                    "email": email,
                    "reply_to": reply_to,
                },
            )
            if not added:
                messages.error(
                    request, f"Sender identity with key '{key}' already exists."
                )
                return redirect("/programs/settings/?tab=email")
            messages.success(request, f"Sender identity '{display_name or key}' added.")
            return redirect("/programs/settings/?tab=email")

        elif action == "update_sender_account":
            key = request.POST.get("key", "").strip().lower()
            display_name = request.POST.get("display_name", "")
            email = request.POST.get("email", "")
            reply_to = request.POST.get("reply_to", "")

            try:
                display_name = _validate_sender_display_name(display_name)
                email = _validate_sender_address(
                    email, "sender identity", org, allow_blank=False
                )
                reply_to = _validate_email_address(
                    reply_to or email, "sender reply-to address"
                )
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
                return redirect("/programs/settings/?tab=email")

            updated = update_organization_sender_account(
                org,
                action="update",
                key=key,
                account={
                    "display_name": display_name,
                    "email": email,
                    "reply_to": reply_to,
                },
            )
            if updated:
                messages.success(request, f"Sender identity '{key}' updated.")
            else:
                messages.error(request, f"Sender identity '{key}' not found.")
            return redirect("/programs/settings/?tab=email")

        elif action == "delete_sender_account":
            key = request.POST.get("key", "").strip().lower()
            deleted = update_organization_sender_account(org, action="delete", key=key)
            if deleted:
                messages.success(request, f"Sender identity '{key}' deleted.")
            return redirect("/programs/settings/?tab=email")

        elif action == "send_test_email":
            try:
                test_recipient = _validate_email_address(
                    request.user.email, "your account email", allow_blank=False
                )
            except ValidationError:
                messages.error(request, "Please enter a valid test recipient email.")
                return redirect("/programs/settings/?tab=email")

            from programs.utils.notifications import send_templated_notification

            try:
                sent = send_templated_notification(
                    template_name="emails/generic_notification.html",
                    context={
                        "title": "Portal Email Configuration Test",
                        "heading": "Email Configuration Test",
                        "paragraphs": [
                            (
                                "This is a test notification confirming that organization "
                                "email branding and sender identities are functioning properly."
                            ),
                            (
                                "If you are seeing this, the notification template renders "
                                "correctly with your organization settings."
                            ),
                        ],
                        "call_to_action_url": email_cfg.get("portal_url", ""),
                        "call_to_action_text": "Visit Admin Portal",
                    },
                    subject="[Test] Admin Portal Email Settings Verification",
                    recipient_list=[test_recipient],
                    organization=org,
                    track_delivery=False,
                )
                if sent:
                    messages.success(
                        request,
                        f"Test email sent successfully to {test_recipient}.",
                    )
                else:
                    messages.error(
                        request,
                        "Failed to dispatch test email. Please check delivery logs.",
                    )
            except Exception as exc:
                messages.error(request, f"Error sending test email: {exc}")

            return redirect("/programs/settings/?tab=email")

        return redirect("/programs/settings/?tab=email")


class PortalOrgAccountSettingsView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Handles updating organization account / institutional email settings from Portal Settings."""

    def post(self, request):
        from organizations.utils import (
            update_organization_settings,
        )

        org = getattr(request, "organization", None)
        if not org:
            messages.error(request, "No active organization found.")
            return redirect("/programs/settings/?tab=org_accounts")

        org_account_enabled = request.POST.get("org_account_enabled") == "on"
        org_account_name = request.POST.get("org_account_name", "").strip()
        org_email_domain = (
            request.POST.get("org_email_domain", "").strip().lower().lstrip("@")
        )
        force_mentor_org_email = request.POST.get("force_mentor_org_email") == "on"
        force_student_org_email = request.POST.get("force_student_org_email") == "on"
        force_parent_org_email = request.POST.get("force_parent_org_email") == "on"
        force_alumni_org_email = request.POST.get("force_alumni_org_email") == "on"

        try:
            org_email_domain = _validate_org_email_domain(org_email_domain)
        except ValidationError as exc:
            messages.error(request, exc.messages[0])
            return redirect("/programs/settings/?tab=org_accounts")

        new_settings = {
            "org_account_enabled": org_account_enabled,
            "org_account_name": org_account_name,
            "org_email_domain": org_email_domain,
            "force_mentor_org_email": force_mentor_org_email,
            "force_student_org_email": force_student_org_email,
            "force_parent_org_email": force_parent_org_email,
            "force_alumni_org_email": force_alumni_org_email,
        }

        update_organization_settings(org, new_settings)
        messages.success(request, "Organization account settings updated successfully.")
        return redirect("/programs/settings/?tab=org_accounts")


def _parse_cutoff_date(post_data, min_age):
    """Parses cutoff month and day (or full date) from POST data if min_age is configured."""
    if min_age is None:
        return None
    cutoff_month_raw = post_data.get("student_min_age_cutoff_month")
    cutoff_day_raw = post_data.get("student_min_age_cutoff_day")
    if cutoff_month_raw and cutoff_day_raw:
        try:
            m = max(1, min(12, int(cutoff_month_raw)))
            d = max(1, min(31, int(cutoff_day_raw)))
            return date(2000, m, d)
        except (ValueError, TypeError):
            return date(2000, 9, 1)
    cutoff_date_raw = (post_data.get("student_min_age_cutoff_date") or "").strip()
    if cutoff_date_raw:
        try:
            return datetime.strptime(cutoff_date_raw, "%Y-%m-%d").date()
        except ValueError:
            return date(2000, 9, 1)
    return date(2000, 9, 1)


class PortalMentorOnboardingStepView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Manage organization-scoped manual mentor onboarding steps."""

    def _render_batch_edit_errors(self, request, step_forms):
        request._mentor_onboarding_step_forms = step_forms
        request.GET = request.GET.copy()
        request.GET["tab"] = "onboarding"
        return PortalSettingsView().get(request)

    def post(self, request):
        organization = _request_organization(request)
        steps = MentorOnboardingStep.objects.for_organization(organization).filter(
            organization=organization
        )
        action = request.POST.get("action")

        if action == "add_step":
            form = MentorOnboardingStepForm(request.POST)
            if form.is_valid():
                step = form.save(commit=False)
                step.organization = organization
                last_display_order = (
                    steps.order_by("-display_order")
                    .values_list("display_order", flat=True)
                    .first()
                )
                step.display_order = (
                    last_display_order if last_display_order is not None else -1
                ) + 1
                step.save()
                messages.success(request, f"Onboarding step '{step.title}' created.")
            else:
                messages.error(request, "Please correct the onboarding step details.")
            return redirect("/programs/settings/?tab=onboarding")

        if action == "update_step":
            step = get_object_or_404(steps, pk=request.POST.get("step_id"))
            form = MentorOnboardingStepForm(request.POST, instance=step)
            if form.is_valid():
                form.save()
                messages.success(request, f"Onboarding step '{step.title}' updated.")
            else:
                messages.error(request, "Please correct the onboarding step details.")
            return redirect("/programs/settings/?tab=onboarding")

        if action == "update_steps":
            submitted_ids = request.POST.getlist("step_ids")
            try:
                step_ids = [int(step_id) for step_id in submitted_ids]
            except (TypeError, ValueError):
                raise Http404
            if not step_ids or len(step_ids) != len(set(step_ids)):
                raise Http404

            scoped_steps = {step.pk: step for step in steps.filter(pk__in=step_ids)}
            if len(scoped_steps) != len(step_ids):
                raise Http404

            step_forms = [
                {
                    "step": scoped_steps[step_id],
                    "form": MentorOnboardingStepForm(
                        request.POST,
                        instance=scoped_steps[step_id],
                        prefix=f"step-{step_id}",
                    ),
                }
                for step_id in step_ids
            ]
            unsubmitted_step_ids = list(
                steps.exclude(pk__in=step_ids)
                .order_by("display_order", "title", "pk")
                .values_list("pk", flat=True)
            )
            order_by_step_id = {
                step_id: index
                for index, step_id in enumerate(step_ids + unsubmitted_step_ids)
            }
            form_results = [item["form"].is_valid() for item in step_forms]
            if not all(form_results):
                return self._render_batch_edit_errors(request, step_forms)

            with transaction.atomic():
                for item in step_forms:
                    step = item["step"]
                    form = item["form"]
                    display_order = order_by_step_id[step.pk]
                    if form.has_changed() or step.display_order != display_order:
                        step = form.save(commit=False)
                        step.display_order = display_order
                        step.save()
            messages.success(request, "Onboarding steps saved.")
            return redirect("/programs/settings/?tab=onboarding")

        if action == "toggle_step":
            step = get_object_or_404(steps, pk=request.POST.get("step_id"))
            step.is_active = not step.is_active
            step.save(update_fields=["is_active"])
            state = "activated" if step.is_active else "deactivated"
            messages.success(request, f"Onboarding step '{step.title}' {state}.")
            return redirect("/programs/settings/?tab=onboarding")

        messages.error(request, "Choose a valid onboarding step action.")
        return redirect("/programs/settings/?tab=onboarding")


class PortalBackgroundCheckTypeView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Handles add / update / toggle / delete actions for BackgroundCheckTypes."""

    def post(self, request):
        action = request.POST.get("action")
        org = getattr(request, "organization", None)
        if not org:
            messages.error(request, "No organization is selected.")
            return redirect("/programs/settings/?tab=background_checks")

        if action == "add_type":
            name = request.POST.get("name", "").strip()
            if not name:
                messages.error(request, "Name is required.")
                return redirect("/programs/settings/?tab=background_checks")

            description = request.POST.get("description", "").strip()
            try:
                validity_years = int(request.POST.get("validity_years", 5))
            except (ValueError, TypeError):
                validity_years = 5

            applies_to_students = request.POST.get("applies_to_students") in (
                "on",
                "true",
                "1",
                True,
            )
            applies_to_mentors = request.POST.get("applies_to_mentors") in (
                "on",
                "true",
                "1",
                True,
            )
            applies_to_lead_mentors = request.POST.get("applies_to_lead_mentors") in (
                "on",
                "true",
                "1",
                True,
            )
            applies_to_parents = request.POST.get("applies_to_parents") in (
                "on",
                "true",
                "1",
                True,
            )
            applies_to_alumni = request.POST.get("applies_to_alumni") in (
                "on",
                "true",
                "1",
                True,
            )

            student_min_age_by_date_raw = (
                request.POST.get("student_min_age_by_date")
                or request.POST.get("student_min_age")
                or ""
            ).strip()
            student_min_age_by_date = (
                int(student_min_age_by_date_raw)
                if student_min_age_by_date_raw.isdigit()
                else None
            )

            student_min_age_cutoff_date = _parse_cutoff_date(
                request.POST, student_min_age_by_date
            )

            student_min_age_during_program_raw = request.POST.get(
                "student_min_age_during_program", ""
            ).strip()
            student_min_age_during_program = (
                int(student_min_age_during_program_raw)
                if student_min_age_during_program_raw.isdigit()
                else None
            )

            try:
                display_order = int(request.POST.get("display_order", 0))
            except (ValueError, TypeError):
                display_order = 0

            is_active = request.POST.get("is_active", "on") in (
                "on",
                "true",
                "1",
                True,
            )

            bct = BackgroundCheckType.objects.create(
                organization=org,
                name=name,
                description=description,
                validity_years=validity_years,
                applies_to_students=applies_to_students,
                applies_to_mentors=applies_to_mentors,
                applies_to_lead_mentors=applies_to_lead_mentors,
                applies_to_parents=applies_to_parents,
                applies_to_alumni=applies_to_alumni,
                student_min_age_by_date=student_min_age_by_date,
                student_min_age_cutoff_date=student_min_age_cutoff_date,
                student_min_age_during_program=student_min_age_during_program,
                display_order=display_order,
                is_active=is_active,
            )
            messages.success(request, f"Background check type '{bct.name}' created.")
            return redirect("/programs/settings/?tab=background_checks")

        elif action == "update_type":
            type_id = request.POST.get("type_id")
            bct = (
                BackgroundCheckType.objects.for_organization(org)
                .filter(id=type_id)
                .first()
            )
            if not bct:
                messages.error(request, "Background check type not found.")
                return redirect("/programs/settings/?tab=background_checks")

            name = request.POST.get("name", "").strip()
            if not name:
                messages.error(request, "Name is required.")
                return redirect("/programs/settings/?tab=background_checks")

            bct.name = name
            bct.description = request.POST.get("description", "").strip()
            try:
                bct.validity_years = int(request.POST.get("validity_years", 5))
            except (ValueError, TypeError):
                pass

            bct.applies_to_students = request.POST.get("applies_to_students") in (
                "on",
                "true",
                "1",
                True,
            )
            bct.applies_to_mentors = request.POST.get("applies_to_mentors") in (
                "on",
                "true",
                "1",
                True,
            )
            bct.applies_to_lead_mentors = request.POST.get(
                "applies_to_lead_mentors"
            ) in ("on", "true", "1", True)
            bct.applies_to_parents = request.POST.get("applies_to_parents") in (
                "on",
                "true",
                "1",
                True,
            )
            bct.applies_to_alumni = request.POST.get("applies_to_alumni") in (
                "on",
                "true",
                "1",
                True,
            )

            student_min_age_by_date_raw = (
                request.POST.get("student_min_age_by_date")
                or request.POST.get("student_min_age")
                or ""
            ).strip()
            bct.student_min_age_by_date = (
                int(student_min_age_by_date_raw)
                if student_min_age_by_date_raw.isdigit()
                else None
            )

            bct.student_min_age_cutoff_date = _parse_cutoff_date(
                request.POST, bct.student_min_age_by_date
            )

            student_min_age_during_program_raw = request.POST.get(
                "student_min_age_during_program", ""
            ).strip()
            bct.student_min_age_during_program = (
                int(student_min_age_during_program_raw)
                if student_min_age_during_program_raw.isdigit()
                else None
            )

            try:
                bct.display_order = int(request.POST.get("display_order", 0))
            except (ValueError, TypeError):
                pass

            if "is_active" in request.POST:
                bct.is_active = request.POST.get("is_active") in (
                    "on",
                    "true",
                    "1",
                    True,
                )

            bct.save()
            messages.success(request, f"Background check type '{bct.name}' updated.")
            return redirect("/programs/settings/?tab=background_checks")

        elif action == "toggle_active":
            type_id = request.POST.get("type_id")
            bct = (
                BackgroundCheckType.objects.for_organization(org)
                .filter(id=type_id)
                .first()
            )
            if bct:
                bct.is_active = not bct.is_active
                bct.save(update_fields=["is_active", "updated_at"])
                state = "activated" if bct.is_active else "deactivated"
                messages.success(request, f"Clearance type '{bct.name}' {state}.")
            else:
                messages.error(request, "Background check type not found.")
            return redirect("/programs/settings/?tab=background_checks")

        elif action == "delete_type":
            type_id = request.POST.get("type_id")
            bct = (
                BackgroundCheckType.objects.for_organization(org)
                .filter(id=type_id)
                .first()
            )
            if bct:
                if (
                    BackgroundCheck.objects.filter(check_type=bct)
                    .filter(
                        ~Q(organization=org)
                        | (Q(student__isnull=False) & ~Q(student__organization=org))
                        | (Q(adult__isnull=False) & ~Q(adult__organization=org))
                    )
                    .exists()
                ):
                    messages.error(
                        request,
                        "This clearance type has records belonging to another "
                        "organization and cannot be deleted.",
                    )
                    return redirect("/programs/settings/?tab=background_checks")
                log_deletion(
                    resource=bct,
                    request=request,
                    before={
                        "name": bct.name,
                        "validity_years": bct.validity_years,
                        "organization_id": bct.organization_id,
                    },
                    notes="Background check type deleted from Portal Settings.",
                )
                bct.delete()
                messages.success(request, "Background check type deleted.")
            else:
                messages.error(request, "Background check type not found.")
            return redirect("/programs/settings/?tab=background_checks")

        return redirect("/programs/settings/?tab=background_checks")


class PortalLeadMentorView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Handles add/remove actions for Organization Lead Mentors from Portal Settings."""

    def post(self, request):
        from django.contrib.auth import get_user_model

        from audit.events import AuditEvent
        from audit.service import log_event
        from organizations.models import (
            OrganizationInvitation,
            UserOrganizationMembership,
        )
        from organizations.services import send_invitation_email

        User = get_user_model()
        org = getattr(request, "organization", None)
        if not org:
            messages.error(request, "No organization is selected.")
            return redirect("/programs/settings/?tab=lead_mentors")
        action = request.POST.get("action")

        def report_failed_invitation(invitation, change):
            log_event(
                request=request,
                event=AuditEvent.ROLE_CHANGED,
                resource=invitation,
                notes=(
                    f"{change} Lead Mentor invitation to {invitation.email} for "
                    f"organization '{org.name}'; email not sent."
                ),
            )
            messages.error(
                request,
                f"The invitation for {invitation.email} was saved but could not be sent. "
                "Check the portal address and email settings, then retry the invitation.",
            )

        if action == "add_lead_mentor":
            user_id = request.POST.get("user_id")
            if not user_id:
                messages.error(
                    request, "Please select a user to assign as Lead Mentor."
                )
                return redirect("/programs/settings/?tab=lead_mentors")

            target_user = User.objects.filter(
                id=user_id,
                is_active=True,
                organization_memberships__organization=org,
                organization_memberships__is_active=True,
            ).first()
            if not target_user:
                messages.error(request, "Selected user was not found or is inactive.")
                return redirect("/programs/settings/?tab=lead_mentors")

            target_name = organization_user_display_name(target_user, org.pk)

            if settings.SCOPED_AUTH_ROUTES_ENABLED:
                from organizations.login_identity import find_organization_identity
                from organizations.models import AccountOwnership

                ownership = AccountOwnership.objects.filter(
                    user=target_user,
                    organization=org,
                    login_email_verified_at__isnull=False,
                ).first()
                target_email = ""
                if ownership:
                    try:
                        matched_user = find_organization_identity(
                            ownership.login_email, org
                        )
                    except ValidationError:
                        matched_user = None
                    if matched_user and matched_user.pk == target_user.pk:
                        target_email = ownership.login_email
            else:
                target_email = target_user.email
            if not target_email or "@" not in target_email:
                messages.error(
                    request,
                    (
                        f"Selected user '{target_name}' does not have a valid verified login address configured."
                        if settings.SCOPED_AUTH_ROUTES_ENABLED
                        else f"Selected user '{target_name}' does not have a valid email address configured."
                    ),
                )
                return redirect("/programs/settings/?tab=lead_mentors")

            email = target_email.strip()
            if not settings.SCOPED_AUTH_ROUTES_ENABLED:
                email = email.lower()

            # Check if this user is already an active Lead Mentor in this organization
            active_lead = UserOrganizationMembership.objects.filter(
                organization=org,
                role="LeadMentor",
                is_active=True,
                user=target_user,
            ).first()
            if active_lead:
                messages.error(
                    request,
                    f"A user with email '{email}' is already an active Lead Mentor for {org.name}.",
                )
                return redirect("/programs/settings/?tab=lead_mentors")

            # Check if there is already a pending invitation for this email
            existing_invite = OrganizationInvitation.objects.filter(
                organization=org,
                role="LeadMentor",
                email__iexact=email,
                status=OrganizationInvitation.STATUS_PENDING,
            ).first()
            if existing_invite:
                existing_invite.expires_at = timezone.now() + timedelta(days=14)
                existing_invite.invited_by = request.user
                existing_invite.save(update_fields=["expires_at", "invited_by"])
                if not send_invitation_email(existing_invite, request=request):
                    report_failed_invitation(existing_invite, "Refreshed")
                    return redirect("/programs/settings/?tab=lead_mentors")
                log_event(
                    request=request,
                    event=AuditEvent.ROLE_CHANGED,
                    resource=existing_invite,
                    notes=f"Refreshed and resent Lead Mentor invitation to {target_name} ({email}) for organization '{org.name}'.",
                )
                messages.success(
                    request,
                    f"Lead Mentor invitation sent to {target_name} ({email}). Their Lead Mentor access will be enabled once they accept the invitation (valid for 14 days).",
                )
                return redirect("/programs/settings/?tab=lead_mentors")

            invitation = OrganizationInvitation.objects.create(
                organization=org,
                email=email,
                role="LeadMentor",
                invited_by=request.user,
                expires_at=timezone.now() + timedelta(days=14),
            )
            if not send_invitation_email(invitation, request=request):
                report_failed_invitation(invitation, "Created")
                return redirect("/programs/settings/?tab=lead_mentors")
            log_event(
                request=request,
                event=AuditEvent.ROLE_CHANGED,
                resource=invitation,
                notes=f"Sent Lead Mentor invitation to {target_name} ({email}) for organization '{org.name}'.",
            )
            messages.success(
                request,
                f"Lead Mentor invitation sent to {target_name} ({email}). Their Lead Mentor access will be enabled once they accept the invitation (valid for 14 days).",
            )
            return redirect("/programs/settings/?tab=lead_mentors")

        elif action == "remove_lead_mentor":
            user_id = request.POST.get("user_id")
            if not user_id:
                messages.error(request, "Target user not specified.")
                return redirect("/programs/settings/?tab=lead_mentors")

            membership = (
                UserOrganizationMembership.objects.filter(
                    user_id=user_id,
                    organization=org,
                    role="LeadMentor",
                    is_active=True,
                )
                .select_related("user")
                .first()
            )
            if not membership:
                messages.warning(request, "User is not an active Lead Mentor.")
                return redirect("/programs/settings/?tab=lead_mentors")
            target_user = membership.user

            # Lockout protection: Cannot remove yourself if you're the sole active Lead Mentor and not superuser
            if target_user.id == request.user.id and not request.user.is_superuser:
                active_count = UserOrganizationMembership.objects.filter(
                    organization=org,
                    role="LeadMentor",
                    is_active=True,
                ).count()
                if active_count <= 1:
                    messages.error(
                        request,
                        "Cannot remove the only Lead Mentor. Assign another Lead Mentor first to prevent "
                        "organization lockout.",
                    )
                    return redirect("/programs/settings/?tab=lead_mentors")

            membership.is_active = False
            membership.save(update_fields=["is_active", "updated_at"])
            log_event(
                request=request,
                event=AuditEvent.ROLE_CHANGED,
                resource=target_user,
                notes=f"Removed Lead Mentor role for user {target_user} in organization '{org.name}'.",
            )
            target_name = organization_user_display_name(target_user, org.pk)
            messages.success(
                request,
                f"Removed Lead Mentor role from {target_name}.",
            )

            return redirect("/programs/settings/?tab=lead_mentors")

        elif action == "invite_lead_mentor":
            email = (request.POST.get("email") or "").strip()
            if not settings.SCOPED_AUTH_ROUTES_ENABLED:
                email = email.lower()
            if not email or "@" not in email:
                messages.error(request, "Please enter a valid email address.")
                return redirect("/programs/settings/?tab=lead_mentors")

            # Check if this user is already an active Lead Mentor in this organization
            active_leads = UserOrganizationMembership.objects.filter(
                organization=org,
                role="LeadMentor",
                is_active=True,
            )
            if settings.SCOPED_AUTH_ROUTES_ENABLED:
                from organizations.login_identity import normalize_login_email

                try:
                    email_key = normalize_login_email(email)
                except ValidationError:
                    messages.error(request, "Please enter a valid email address.")
                    return redirect("/programs/settings/?tab=lead_mentors")
                active_lead = active_leads.filter(
                    user__account_ownership__organization=org,
                    user__account_ownership__login_email_key=email_key,
                    user__account_ownership__login_email_verified_at__isnull=False,
                ).first()
            else:
                active_lead = active_leads.filter(user__email__iexact=email).first()
            if active_lead:
                messages.error(
                    request,
                    f"A user with email '{email}' is already an active Lead Mentor for {org.name}.",
                )
                return redirect("/programs/settings/?tab=lead_mentors")

            # Check if there is already a pending invitation for this email
            existing_invite = OrganizationInvitation.objects.filter(
                organization=org,
                role="LeadMentor",
                email__iexact=email,
                status=OrganizationInvitation.STATUS_PENDING,
            ).first()
            if existing_invite:
                existing_invite.expires_at = timezone.now() + timedelta(days=14)
                existing_invite.invited_by = request.user
                existing_invite.save(update_fields=["expires_at", "invited_by"])
                if not send_invitation_email(existing_invite, request=request):
                    report_failed_invitation(existing_invite, "Refreshed")
                    return redirect("/programs/settings/?tab=lead_mentors")
                log_event(
                    request=request,
                    event=AuditEvent.ROLE_CHANGED,
                    resource=existing_invite,
                    notes=f"Refreshed and resent Lead Mentor invitation to {email} for organization '{org.name}'.",
                )
                messages.success(
                    request,
                    f"Updated and resent Lead Mentor invitation to {email}. Valid for 14 days.",
                )
                return redirect("/programs/settings/?tab=lead_mentors")

            invitation = OrganizationInvitation.objects.create(
                organization=org,
                email=email,
                role="LeadMentor",
                invited_by=request.user,
                expires_at=timezone.now() + timedelta(days=14),
            )
            if not send_invitation_email(invitation, request=request):
                report_failed_invitation(invitation, "Created")
                return redirect("/programs/settings/?tab=lead_mentors")
            log_event(
                request=request,
                event=AuditEvent.ROLE_CHANGED,
                resource=invitation,
                notes=f"Sent Lead Mentor invitation to {email} for organization '{org.name}'.",
            )
            messages.success(
                request,
                f"Successfully sent Lead Mentor invitation to {email}. The invitation will expire in 14 days.",
            )
            return redirect("/programs/settings/?tab=lead_mentors")

        elif action == "resend_invitation":
            invitation_id = request.POST.get("invitation_id")
            if not invitation_id:
                messages.error(request, "Invitation ID not specified.")
                return redirect("/programs/settings/?tab=lead_mentors")

            invitation = OrganizationInvitation.objects.filter(
                id=invitation_id,
                organization=org,
                role="LeadMentor",
                status=OrganizationInvitation.STATUS_PENDING,
            ).first()
            if not invitation:
                messages.error(request, "Pending invitation not found.")
                return redirect("/programs/settings/?tab=lead_mentors")

            invitation.expires_at = timezone.now() + timedelta(days=14)
            invitation.save(update_fields=["expires_at"])
            if not send_invitation_email(invitation, request=request):
                report_failed_invitation(invitation, "Refreshed")
                return redirect("/programs/settings/?tab=lead_mentors")
            messages.success(
                request,
                f"Resent Lead Mentor invitation to {invitation.email}.",
            )
            return redirect("/programs/settings/?tab=lead_mentors")

        elif action == "revoke_invitation":
            invitation_id = request.POST.get("invitation_id")
            if not invitation_id:
                messages.error(request, "Invitation ID not specified.")
                return redirect("/programs/settings/?tab=lead_mentors")

            invitation = OrganizationInvitation.objects.filter(
                id=invitation_id,
                organization=org,
                role="LeadMentor",
                status=OrganizationInvitation.STATUS_PENDING,
            ).first()
            if not invitation:
                messages.error(request, "Pending invitation not found.")
                return redirect("/programs/settings/?tab=lead_mentors")

            invitation.status = OrganizationInvitation.STATUS_DECLINED
            invitation.save(update_fields=["status"])
            log_event(
                request=request,
                event=AuditEvent.ROLE_CHANGED,
                resource=invitation,
                notes=f"Revoked Lead Mentor invitation for {invitation.email} in organization '{org.name}'.",
            )
            messages.success(
                request,
                f"Revoked Lead Mentor invitation for {invitation.email}.",
            )
            return redirect("/programs/settings/?tab=lead_mentors")

        messages.error(request, "Unknown action.")
        return redirect("/programs/settings/?tab=lead_mentors")


class PortalDomainView(LoginRequiredMixin, LeadMentorRequiredMixin, View):
    """Manage custom portal-domain requests for the current organization."""

    redirect_url = "/programs/settings/?tab=portal_address"

    def post(self, request):
        organization = getattr(request, "organization", None)
        if organization is None:
            raise Http404

        action = request.POST.get("action")
        if action in ("request_recovery", "verify_recovery", "revoke_recovery"):
            try:
                if action == "request_recovery":
                    domain_recovery.request_recovery(
                        request, organization, request.POST.get("hostname", "")
                    )
                    message = (
                        "Recovery requested. Publish the separate TXT challenge below."
                    )
                elif action == "verify_recovery":
                    domain_recovery.verify_recovery(
                        request, organization, request.POST.get("recovery_id")
                    )
                    message = (
                        "DNS proof verified. Momentum support must review the recovery."
                    )
                else:
                    domain_recovery.revoke_recovery(
                        request, organization, request.POST.get("recovery_id")
                    )
                    message = "Recovery request revoked."
            except (domain_recovery.RecoveryError, ValidationError) as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, message)
            return redirect(self.redirect_url)

        if action == "request":
            form = OrganizationDomainRequestForm(
                request.POST, organization=organization
            )
            if not form.is_valid():
                messages.error(
                    request,
                    "; ".join(form.errors.get("hostname", ["Enter a valid hostname."])),
                )
                return redirect(self.redirect_url)

            domain = OrganizationDomain(
                organization=organization,
                hostname=form.cleaned_data["hostname"],
                created_by=request.user,
            )
            try:
                domain.save()
            except IntegrityError:
                messages.error(
                    request,
                    "That hostname is already registered. Contact Momentum support if you believe this is an error.",
                )
                return redirect(self.redirect_url)

            log_event(
                request=request,
                event=AuditEvent.ORGANIZATION_UPDATED,
                resource=organization,
                notes=f"Requested portal hostname {domain.hostname}.",
            )
            messages.success(
                request,
                f"Added {domain.hostname}. Add the TXT record shown below, then check it here. "
                "New addresses need Momentum support to complete setup and activate them; existing "
                "legacy addresses can continue working during the transition.",
            )
            return redirect(self.redirect_url)

        if action == "verify":
            domain = get_object_or_404(
                OrganizationDomain.objects.for_organization(organization),
                pk=request.POST.get("domain_id"),
            )
            if domain.status == OrganizationDomain.STATUS_ACTIVE:
                messages.info(request, "This domain is already active.")
                return redirect(self.redirect_url)

            if not verify_domain_txt(domain):
                messages.error(
                    request,
                    "We could not find the matching TXT record. Check the record name and value, allow time "
                    "for DNS to update, then try again.",
                )
                return redirect(self.redirect_url)

            with transaction.atomic():
                current = get_object_or_404(
                    OrganizationDomain.objects.for_organization(
                        organization
                    ).select_for_update(),
                    pk=domain.pk,
                )
                if (
                    current.hostname != domain.hostname
                    or current.verification_token != domain.verification_token
                ):
                    messages.error(
                        request, "The domain changed during verification. Try again."
                    )
                    return redirect(self.redirect_url)
                if current.status == OrganizationDomain.STATUS_ACTIVE:
                    messages.info(request, "This domain is already active.")
                    return redirect(self.redirect_url)

                current.dns_verified_at = timezone.now()
                if current.status != OrganizationDomain.STATUS_DISABLED:
                    current.status = OrganizationDomain.STATUS_DNS_VERIFIED
                current.save(update_fields=["dns_verified_at", "status", "updated_at"])
                log_event(
                    request=request,
                    event=AuditEvent.ORGANIZATION_UPDATED,
                    resource=organization,
                    notes=f"Verified DNS ownership for portal hostname {current.hostname}.",
                )

            if current.status == OrganizationDomain.STATUS_DISABLED:
                messages.success(
                    request,
                    f"DNS ownership for {current.hostname} is verified. The domain remains disabled "
                    "until a Momentum administrator activates it.",
                )
            else:
                messages.success(
                    request,
                    f"DNS ownership for {current.hostname} is verified. Registry activation still requires "
                    "Momentum support to confirm HTTPS and host routing; existing legacy routes may remain available.",
                )
            return redirect(self.redirect_url)

        messages.error(request, "Unknown domain action.")
        return redirect(self.redirect_url)
