import secrets
import uuid
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models.functions import Lower, Trim
from django.utils import timezone

DEFAULT_ORGANIZATION_SETTINGS = {
    "champion_label": "Champion",
    "helper_label": "Helper",
    "lead_mentor_label": "Lead Mentor",
    "mentor_label": "Mentor",
    "parent_label": "Parent",
    "student_label": "Student",
    "clearance_types": [],
    "sliding_scale": {
        "base_amount": "10150.00",
        "additional_member_amount": "5500.00",
        "low_multiplier": "1.50",
        "high_multiplier": "4.00",
    },
    "sliding_scale_base_amount": "10150.00",
    "sliding_scale_additional_member_amount": "5500.00",
    "sliding_scale_low_multiplier": "1.50",
    "sliding_scale_high_multiplier": "4.00",
    "feature_flags": {
        "outreach": True,
        "orders": True,
        "travel": True,
        "badges": True,
        "signout-sheet": True,
    },
    "email_settings": {},
    "portal_title": "",
    "footer_tagline": "",
    "org_account_enabled": False,
    "org_account_name": "",
    "org_email_domain": "",
    "force_mentor_org_email": False,
    "force_student_org_email": False,
    "force_parent_org_email": False,
    "force_alumni_org_email": False,
}

SHARED_ORGANIZATION_SETTING_KEYS = (
    "portal_title",
    "footer_tagline",
    "contact_email",
    "phone",
    "time_zone",
    "theme_color",
    "allowed_domains",
    "org_account_enabled",
    "org_account_name",
    "org_email_domain",
    "force_mentor_org_email",
    "force_student_org_email",
    "force_parent_org_email",
    "force_alumni_org_email",
)


def generate_domain_verification_token():
    return secrets.token_urlsafe(32)


class SettingsDict(dict):
    """Dictionary wrapper for organization settings with default fallback and dot-attribute access."""

    def __init__(self, data=None, defaults=None, **kwargs):
        self._defaults = (
            defaults if defaults is not None else DEFAULT_ORGANIZATION_SETTINGS
        )
        base = dict(data or {})
        base.update(kwargs)
        super().__init__(base)

    def __getitem__(self, key):
        if dict.__contains__(self, key):
            return super().__getitem__(key)
        if key in self._defaults:
            return self._defaults[key]
        raise KeyError(key)

    def get(self, key, default=None):
        if dict.__contains__(self, key):
            val = super().get(key)
            if val is not None:
                return val
        if key in self._defaults:
            return self._defaults[key]
        return default

    def __getattr__(self, name):
        if name.startswith("_"):
            return super().__getattribute__(name)
        if dict.__contains__(self, name):
            return self[name]
        if name in self._defaults:
            return self._defaults[name]
        raise AttributeError(f"'SettingsDict' object has no attribute '{name}'")

    def __contains__(self, key):
        return dict.__contains__(self, key) or key in self._defaults


class OrganizationQuerySet(models.QuerySet):
    """Queryset helpers for organization (multi-tenant) scoping.

    ``for_organization`` returns only rows belonging to the given organization.
    Unscoped rows (organization__isnull=True) are not visible to any tenant;
    migration 0006 backfills them to the GoS org. ``organization=None``
    (superuser / root-domain requests) returns all records.
    """

    def for_organization(self, organization):
        if organization is None:
            return self
        return self.filter(organization=organization)


class OrganizationManager(models.Manager.from_queryset(OrganizationQuerySet)):
    """Manager providing multi-tenant organization scoping."""

    pass


class Organization(models.Model):
    """A tenant that owns portal data and organization-specific settings."""

    name = models.CharField(
        max_length=200,
        help_text="Display name of the organization.",
    )
    slug = models.SlugField(
        max_length=100,
        unique=True,
        help_text="URL-safe identifier for this organization (e.g. 'robotics-club').",
    )
    subdomain = models.SlugField(
        max_length=100,
        unique=True,
        null=True,
        blank=True,
        help_text="Optional subdomain this organization is served under (reserved for future routing).",
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Inactive organizations are hidden from routing once scoping is enabled.",
    )
    settings = models.JSONField(
        default=dict,
        blank=True,
        help_text="Free-form key/value settings for this organization.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not isinstance(self.settings, SettingsDict):
            self.settings = SettingsDict(self.settings)

    @classmethod
    def from_db(cls, db, field_names, values, **kwargs):
        instance = super().from_db(db, field_names, values, **kwargs)
        if not isinstance(instance.settings, SettingsDict):
            instance.settings = SettingsDict(instance.settings)
        return instance

    def refresh_from_db(self, using=None, fields=None, **kwargs):
        super().refresh_from_db(using=using, fields=fields, **kwargs)
        if not isinstance(self.settings, SettingsDict):
            self.settings = SettingsDict(self.settings)

    def __str__(self):
        return self.name

    def get_setting(self, key, default=None):
        """Retrieve a setting for this organization, falling back to defaults."""
        return self.settings.get(key, default)

    def set_setting(self, key, value, save=True):
        """Set a setting value on this organization and optionally save."""
        if save and self.pk and key in SHARED_ORGANIZATION_SETTING_KEYS:
            locked_org, _ = _save_shared_organization_setting(self, key, value)
            self.settings = locked_org.settings
            self.updated_at = locked_org.updated_at
            return
        self.settings[key] = value
        if save:
            self.save(update_fields=["settings", "updated_at"])

    def is_org_email(self, email: str) -> bool:
        """Check if the given email belongs to this organization's institutional domain."""
        if not email or "@" not in email:
            return False
        if not self.get_setting("org_account_enabled", False):
            return False
        domain_setting = self.get_setting("org_email_domain", "") or ""
        if not domain_setting:
            return False
        email_domain = email.lower().split("@")[-1].strip()
        allowed_domains = [
            d.strip().lower().lstrip("@")
            for d in domain_setting.replace(";", ",").split(",")
            if d.strip()
        ]
        return any(
            email_domain == d or email_domain.endswith(f".{d}") for d in allowed_domains
        )

    def is_role_forced_org_email(self, role: str) -> bool:
        """Check if members of a specific role are required to use their org email."""
        if not self.get_setting("org_account_enabled", False):
            return False
        if not self.get_setting("org_email_domain", ""):
            return False
        role_lower = (role or "").strip().lower()
        if role_lower in ("mentor", "lead_mentor", "lead mentor"):
            return bool(self.get_setting("force_mentor_org_email", False))
        elif role_lower == "student":
            return bool(self.get_setting("force_student_org_email", False))
        elif role_lower == "parent":
            return bool(self.get_setting("force_parent_org_email", False))
        elif role_lower == "alumni":
            return bool(self.get_setting("force_alumni_org_email", False))
        return False


class OrganizationSettings(models.Model):
    """Structured settings scoped to an organization.

    ``Organization.settings`` is good for quick free-form keys; this model is
    reserved for typed settings as multi-tenancy grows (branding, defaults,
    feature flags, etc.). Phase 1 ships a OneToOne row per organization.
    """

    organization = models.OneToOneField(
        Organization,
        on_delete=models.CASCADE,
        related_name="organization_settings",
    )
    data = models.JSONField(
        default=dict,
        blank=True,
        help_text="Key/value settings for the organization.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Organization Settings"
        verbose_name_plural = "Organization Settings"

    def __str__(self):
        return f"{self.organization} settings"

    def get_setting(self, key, default=None):
        """Retrieve setting from data, or organization.settings, or DEFAULT_ORGANIZATION_SETTINGS."""
        if key in SHARED_ORGANIZATION_SETTING_KEYS and self.organization:
            organization_settings = self.organization.settings
            if dict.__contains__(organization_settings, key):
                return dict.__getitem__(organization_settings, key)
        if isinstance(self.data, dict) and key in self.data:
            return self.data[key]
        if self.organization:
            val = self.organization.settings.get(key, None)
            if val is not None:
                return val
        return DEFAULT_ORGANIZATION_SETTINGS.get(key, default)

    def set_setting(self, key, value, save=True):
        """Set a setting in self.data and optionally save."""
        if save and self.organization_id and key in SHARED_ORGANIZATION_SETTING_KEYS:
            locked_org, settings_obj = _save_shared_organization_setting(
                self.organization, key, value
            )
            self.organization = locked_org
            self.data = settings_obj.data
            self.updated_at = settings_obj.updated_at
            return
        if not isinstance(self.data, dict):
            self.data = {}
        self.data[key] = value
        if save:
            self.save(update_fields=["data", "updated_at"])

    @property
    def champion_label(self):
        return self.get_setting("champion_label", "Champion")

    @property
    def helper_label(self):
        return self.get_setting("helper_label", "Helper")

    @property
    def lead_mentor_label(self):
        return self.get_setting("lead_mentor_label", "Lead Mentor")

    @property
    def mentor_label(self):
        return self.get_setting("mentor_label", "Mentor")

    @property
    def parent_label(self):
        return self.get_setting("parent_label", "Parent")

    @property
    def student_label(self):
        return self.get_setting("student_label", "Student")

    @property
    def clearance_types(self):
        return self.get_setting(
            "clearance_types", DEFAULT_ORGANIZATION_SETTINGS["clearance_types"]
        )

    @property
    def feature_flags(self):
        return self.get_setting(
            "feature_flags", DEFAULT_ORGANIZATION_SETTINGS["feature_flags"]
        )

    @property
    def sliding_scale_config(self):
        return self.get_setting(
            "sliding_scale", DEFAULT_ORGANIZATION_SETTINGS["sliding_scale"]
        )

    @property
    def sliding_scale_base_amount(self):
        cfg = self.sliding_scale_config
        val = (
            cfg.get("base_amount")
            if isinstance(cfg, dict)
            else self.get_setting("sliding_scale_base_amount")
        )
        return Decimal(str(val)) if val is not None else Decimal("10150.00")

    @property
    def sliding_scale_additional_member_amount(self):
        cfg = self.sliding_scale_config
        val = (
            cfg.get("additional_member_amount")
            if isinstance(cfg, dict)
            else self.get_setting("sliding_scale_additional_member_amount")
        )
        return Decimal(str(val)) if val is not None else Decimal("5500.00")

    @property
    def sliding_scale_low_multiplier(self):
        cfg = self.sliding_scale_config
        val = (
            cfg.get("low_multiplier")
            if isinstance(cfg, dict)
            else self.get_setting("sliding_scale_low_multiplier")
        )
        return Decimal(str(val)) if val is not None else Decimal("1.50")

    @property
    def sliding_scale_high_multiplier(self):
        cfg = self.sliding_scale_config
        val = (
            cfg.get("high_multiplier")
            if isinstance(cfg, dict)
            else self.get_setting("sliding_scale_high_multiplier")
        )
        return Decimal(str(val)) if val is not None else Decimal("4.00")

    @property
    def email_settings(self):
        return self.get_setting("email_settings", {})


def _save_shared_organization_setting(organization, key, value):
    """Update a shared setting in both stores without replacing either document."""
    with transaction.atomic():
        locked_org = Organization.objects.select_for_update().get(pk=organization.pk)
        organization_data = (
            dict(locked_org.settings) if isinstance(locked_org.settings, dict) else {}
        )
        organization_data[key] = value
        locked_org.settings = organization_data
        locked_org.save(update_fields=["settings", "updated_at"])

        (
            settings_obj,
            _,
        ) = OrganizationSettings.objects.select_for_update().get_or_create(
            organization=locked_org
        )
        settings_data = (
            dict(settings_obj.data) if isinstance(settings_obj.data, dict) else {}
        )
        settings_data[key] = value
        settings_obj.data = settings_data
        settings_obj.save(update_fields=["data", "updated_at"])
    return locked_org, settings_obj


def organization_user_display_name(user, organization_id):
    """Prefer a profile name only when that profile belongs to the organization."""
    has_foreign_profile = False
    for profile_attr in ("adult_profile", "student_profile"):
        profile = getattr(user, profile_attr, None)
        if profile:
            if profile.organization_id == organization_id:
                return profile.display_name
            has_foreign_profile = True
    if has_foreign_profile:
        return user.email or user.username
    return user.get_full_name() or user.email or user.username


class AccountOwnership(models.Model):
    """Explicit account owner; a null organization denotes the platform."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="account_ownership",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="owned_accounts",
    )
    login_email = models.EmailField(null=True, blank=True)
    login_email_key = models.CharField(max_length=254, null=True, blank=True)
    login_email_verified_at = models.DateTimeField(null=True, blank=True)
    organization_claim = models.ForeignKey(
        "OrganizationLoginIdentityClaim",
        on_delete=models.PROTECT,
        null=True,
        editable=False,
        related_name="+",
    )
    platform_claim = models.ForeignKey(
        "PlatformLoginIdentityClaim",
        on_delete=models.PROTECT,
        null=True,
        editable=False,
        related_name="+",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(login_email_verified_at__isnull=True)
                    | (
                        models.Q(login_email__isnull=False)
                        & models.Q(login_email_key__isnull=False)
                    )
                ),
                name="account_login_verification_has_address",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(login_email__isnull=True, login_email_key__isnull=True)
                    | (
                        ~models.Q(login_email="")
                        & models.Q(login_email__isnull=False)
                        & models.Q(login_email_key__isnull=False)
                        & ~models.Q(login_email_key="")
                        & models.Q(login_email_key=Lower(Trim("login_email_key")))
                    )
                ),
                name="account_login_email_canonical",
            ),
            models.UniqueConstraint(
                fields=("organization", "login_email_key"),
                condition=models.Q(
                    organization__isnull=False, login_email_key__isnull=False
                ),
                name="account_org_login_email_unique",
            ),
            models.UniqueConstraint(
                fields=("login_email_key",),
                condition=models.Q(
                    organization__isnull=True, login_email_key__isnull=False
                ),
                name="account_platform_login_email_unique",
            ),
        ]


class ScopedLoginAddress(models.Model):
    """Unconnected reservation for a future scoped login identity."""

    PERSONAL = "personal"
    ORGANIZATION = "organization"
    KIND_CHOICES = [(PERSONAL, "Personal"), (ORGANIZATION, "Organization")]

    ownership = models.ForeignKey(
        AccountOwnership, on_delete=models.CASCADE, related_name="login_addresses"
    )
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, null=True, blank=True
    )
    kind = models.CharField(max_length=12, choices=KIND_CHOICES)
    email = models.EmailField()
    email_key = models.CharField(max_length=254)
    is_replacement = models.BooleanField(default=False)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    organization_claim = models.ForeignKey(
        "OrganizationLoginIdentityClaim",
        on_delete=models.PROTECT,
        null=True,
        editable=False,
        related_name="+",
    )
    platform_claim = models.ForeignKey(
        "PlatformLoginIdentityClaim",
        on_delete=models.PROTECT,
        null=True,
        editable=False,
        related_name="+",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    ~models.Q(email="")
                    & ~models.Q(email_key="")
                    & models.Q(email_key=Lower(Trim("email_key")))
                    & models.Q(kind__in=["personal", "organization"])
                    & (
                        models.Q(is_replacement=False)
                        | models.Q(verified_at__isnull=True)
                    )
                ),
                name="scoped_address_valid_fields",
            ),
            models.UniqueConstraint(
                fields=("organization", "email_key"),
                condition=models.Q(organization__isnull=False),
                name="scoped_address_org_unique",
            ),
            models.UniqueConstraint(
                fields=("email_key",),
                condition=models.Q(organization__isnull=True),
                name="scoped_address_platform_unique",
            ),
            models.UniqueConstraint(
                fields=("ownership", "kind", "is_replacement"),
                name="scoped_address_slot_unique",
            ),
        ]


class OrganizationLoginIdentityClaim(models.Model):
    """Database-maintained uniqueness claim for a tenant login identity."""

    source = models.CharField(
        max_length=8, choices=[("legacy", "Legacy"), ("reserved", "Reserved")]
    )
    source_id = models.PositiveBigIntegerField()
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    email_key = models.CharField(max_length=254)

    objects = OrganizationManager()

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=models.Q(source__in=["legacy", "reserved"]),
                name="org_login_claim_valid_source",
            ),
            models.UniqueConstraint(
                fields=("source", "source_id"), name="org_login_claim_source_unique"
            ),
            models.UniqueConstraint(
                fields=("organization", "email_key"),
                name="org_login_claim_key_unique",
            ),
        ]


class PlatformLoginIdentityClaim(models.Model):
    """Database-maintained uniqueness claim for a platform login identity."""

    source = models.CharField(
        max_length=8, choices=[("legacy", "Legacy"), ("reserved", "Reserved")]
    )
    source_id = models.PositiveBigIntegerField()
    email_key = models.CharField(max_length=254)

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=models.Q(source__in=["legacy", "reserved"]),
                name="platform_login_claim_valid_source",
            ),
            models.UniqueConstraint(
                fields=("source", "source_id"), name="platform_claim_source_unique"
            ),
            models.UniqueConstraint(
                fields=("email_key",), name="platform_login_claim_key_unique"
            ),
        ]


class ScopedLoginChallenge(models.Model):
    """Staged login-code state; never stores a plaintext code or session key."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ownership = models.ForeignKey(
        AccountOwnership, null=True, on_delete=models.SET_NULL
    )
    organization_id_snapshot = models.PositiveBigIntegerField(null=True)
    host = models.CharField(max_length=255)
    session_digest = models.CharField(max_length=64)
    identity_digest = models.CharField(max_length=64)
    code_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True)


class ReservedLoginChallenge(models.Model):
    """Unconnected challenge issuance for a reserved login address."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    address = models.ForeignKey(
        ScopedLoginAddress, null=True, on_delete=models.SET_NULL
    )
    organization_id_snapshot = models.PositiveBigIntegerField(null=True)
    host = models.CharField(max_length=255)
    session_digest = models.CharField(max_length=64)
    identity_digest = models.CharField(max_length=64)
    code_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True)


class LoginEmailChangeRequest(models.Model):
    """Staged self-service or independently reviewed login-email change."""

    SELF_SERVICE = "self_service"
    STAFF_ASSISTED = "staff_assisted"
    MODE_CHOICES = [
        (SELF_SERVICE, "Self-service"),
        (STAFF_ASSISTED, "Staff-assisted recovery"),
    ]

    PENDING_REVIEW = "pending_review"
    PENDING_VERIFICATION = "pending_verification"
    COMPLETED = "completed"
    REJECTED = "rejected"
    EXPIRED = "expired"
    STATUS_CHOICES = [
        (PENDING_REVIEW, "Pending review"),
        (PENDING_VERIFICATION, "Pending address verification"),
        (COMPLETED, "Completed"),
        (REJECTED, "Rejected"),
        (EXPIRED, "Expired"),
    ]

    ownership = models.ForeignKey(
        AccountOwnership, on_delete=models.CASCADE, related_name="login_email_changes"
    )
    organization_id_snapshot = models.PositiveBigIntegerField(null=True)
    mode = models.CharField(max_length=16, choices=MODE_CHOICES)
    status = models.CharField(
        max_length=24, choices=STATUS_CHOICES, default=PENDING_REVIEW
    )
    new_email = models.EmailField()
    new_email_key = models.CharField(max_length=254)
    old_identity_digest = models.CharField(max_length=64)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requested_login_email_changes",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_login_email_changes",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()

    class Meta:
        default_permissions = ()
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    status__in=[
                        "pending_review",
                        "pending_verification",
                        "completed",
                        "rejected",
                        "expired",
                    ]
                ),
                name="login_email_change_valid_status",
            ),
            models.CheckConstraint(
                condition=models.Q(mode__in=["self_service", "staff_assisted"]),
                name="login_email_change_valid_mode",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(new_email="")
                    & ~models.Q(new_email_key="")
                    & models.Q(new_email_key=Lower(Trim("new_email_key")))
                ),
                name="login_email_change_valid_address",
            ),
            models.UniqueConstraint(
                fields=("ownership",),
                condition=models.Q(
                    status__in=["pending_review", "pending_verification"]
                ),
                name="login_email_change_owner_active_unique",
            ),
            models.UniqueConstraint(
                fields=("organization_id_snapshot", "new_email_key"),
                condition=models.Q(
                    organization_id_snapshot__isnull=False,
                    status__in=["pending_review", "pending_verification"],
                ),
                name="login_email_change_org_address_unique",
            ),
            models.UniqueConstraint(
                fields=("new_email_key",),
                condition=models.Q(
                    organization_id_snapshot__isnull=True,
                    status__in=["pending_review", "pending_verification"],
                ),
                name="login_email_change_platform_address_unique",
            ),
        ]


class LoginEmailRecoveryChallenge(models.Model):
    """Hashed, host- and session-bound proof for a proposed login address."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recovery = models.ForeignKey(
        LoginEmailChangeRequest,
        on_delete=models.CASCADE,
        related_name="challenges",
    )
    organization_id_snapshot = models.PositiveBigIntegerField(null=True)
    host = models.CharField(max_length=255)
    session_digest = models.CharField(max_length=64)
    identity_digest = models.CharField(max_length=64)
    code_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(
                fields=("recovery",),
                condition=models.Q(consumed_at__isnull=True),
                name="login_email_recovery_active_challenge_unique",
            )
        ]


class LoginIssueRateLimit(models.Model):
    """Fixed-window issuance counter keyed by a secret-derived digest."""

    key_digest = models.CharField(max_length=64)
    window_start = models.PositiveBigIntegerField()
    expires_at = models.DateTimeField(db_index=True)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("key_digest", "window_start"), name="login_issue_window_unique"
            )
        ]


class UserOrganizationMembership(models.Model):
    """Association linking a User to an Organization with a specific Role."""

    ROLE_CHOICES = [
        ("LeadMentor", "Lead Mentor"),
        ("Mentor", "Mentor"),
        ("Parent", "Parent"),
        ("Student", "Student"),
        ("Alumni", "Alumni"),
        ("Staff", "Staff"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="organization_memberships",
        help_text="User belonging to the organization.",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="memberships",
        help_text="Organization the user is a member of.",
    )
    role = models.CharField(
        max_length=50,
        choices=ROLE_CHOICES,
        default="Student",
        help_text="User's role within this organization.",
    )
    is_active = models.BooleanField(
        default=True,
        help_text="Whether this membership is currently active.",
    )
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invited_memberships",
        help_text="User who invited or created this membership.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    class Meta:
        unique_together = ("user", "organization", "role")
        verbose_name = "User Organization Membership"
        verbose_name_plural = "User Organization Memberships"
        ordering = ["organization", "user", "role"]

    def __str__(self):
        return f"{self.user} - {self.organization} ({self.get_role_display()})"

    @property
    def user_display_name(self):
        """Return the user's display name without exposing another tenant's profile."""
        if not self.user:
            return ""
        return organization_user_display_name(self.user, self.organization_id)


class SupportImpersonationHandoff(models.Model):
    """One-use, short-lived bridge from a platform session to a tenant session."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="support_impersonation_handoffs_initiated",
    )
    initiator_session_hash = models.CharField(max_length=64)
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="support_impersonation_handoffs_received",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.SET_NULL,
        null=True,
        related_name="support_impersonation_handoffs",
    )
    tenant_hostname = models.CharField(max_length=253)
    token_hash = models.CharField(max_length=64, unique=True)
    tenant_session_hash = models.CharField(max_length=64, blank=True)
    tenant_challenge_hash = models.CharField(max_length=64, blank=True)
    platform_token_hash = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    redeemed_at = models.DateTimeField(null=True, blank=True)
    platform_confirmed_at = models.DateTimeField(null=True, blank=True)
    platform_returned_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["expires_at", "redeemed_at"])]


class OrganizationInvitation(models.Model):
    """Invitation for a user to join an organization with a pre-assigned role."""

    STATUS_PENDING = "pending"
    STATUS_ACCEPTED = "accepted"
    STATUS_DECLINED = "declined"
    STATUS_EXPIRED = "expired"

    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_ACCEPTED, "Accepted"),
        (STATUS_DECLINED, "Declined"),
        (STATUS_EXPIRED, "Expired"),
    ]

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="invitations",
        help_text="Organization the user is invited to.",
    )
    email = models.EmailField(
        help_text="Email address of the invited user.",
    )
    role = models.CharField(
        max_length=50,
        choices=UserOrganizationMembership.ROLE_CHOICES,
        default="Mentor",
        help_text="Role to be granted upon accepting the invitation.",
    )
    token = models.CharField(
        max_length=64,
        unique=True,
        editable=False,
        help_text="Unique secret token used to accept the invitation.",
    )
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sent_organization_invitations",
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(
        help_text="Date and time when this invitation expires.",
    )
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="accepted_organization_invitations",
    )

    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    class Meta:
        verbose_name = "Organization Invitation"
        verbose_name_plural = "Organization Invitations"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Invitation for {self.email} to {self.organization} ({self.role})"

    def save(self, *args, **kwargs):
        if not self.token:
            self.token = secrets.token_urlsafe(32)
        if not self.expires_at:
            self.expires_at = timezone.now() + timezone.timedelta(days=14)
        super().save(*args, **kwargs)

    def is_valid(self):
        if self.status != self.STATUS_PENDING:
            return False
        return timezone.now() <= self.expires_at

    def matches_user(self, user):
        """Check for a verified login identity in the invitation's organization."""
        return self._matches_verified_login_identity(user)

    def _matches_verified_login_identity(self, user, *, lock=False):
        if (
            not user
            or not getattr(user, "is_authenticated", False)
            or not getattr(user, "is_active", False)
        ):
            return False

        from organizations.login_identity import normalize_login_email

        try:
            target_key = normalize_login_email(self.email)
        except ValidationError:
            return False

        ownerships = AccountOwnership.objects.filter(
            user_id=user.pk,
            organization_id=self.organization_id,
            login_email_verified_at__isnull=False,
        )
        if lock:
            ownerships = ownerships.select_for_update()
        ownership = ownerships.first()
        if ownership is None:
            return False

        try:
            owner_key = normalize_login_email(ownership.login_email)
        except ValidationError:
            return False
        return ownership.login_email_key == owner_key == target_key

    def accept(self, user):
        with transaction.atomic():
            invitation = (
                type(self).objects.select_for_update().filter(pk=self.pk).first()
            )
            if invitation is None or not invitation.is_valid():
                raise ValueError("Invitation is no longer valid or has expired.")
            if not invitation._matches_verified_login_identity(user, lock=True):
                raise ValueError(
                    "This invitation requires a verified login identity for this organization."
                )
            membership, _ = UserOrganizationMembership.objects.get_or_create(
                user=user,
                organization=invitation.organization,
                role=invitation.role,
                defaults={"is_active": True, "invited_by": invitation.invited_by},
            )
            if not membership.is_active:
                membership.is_active = True
                membership.invited_by = invitation.invited_by
                membership.save(update_fields=["is_active", "invited_by", "updated_at"])
            if (
                invitation.role == "LeadMentor"
                and hasattr(user, "adult_profile")
                and user.adult_profile
                and user.adult_profile.organization_id == invitation.organization_id
            ):
                adult = user.adult_profile
                if not adult.is_mentor:
                    adult.is_mentor = True
                    adult.save(update_fields=["is_mentor"])
            invitation.status = self.STATUS_ACCEPTED
            invitation.accepted_at = timezone.now()
            invitation.accepted_by = user
            invitation.save(update_fields=["status", "accepted_at", "accepted_by"])
            self.status = invitation.status
            self.accepted_at = invitation.accepted_at
            self.accepted_by = invitation.accepted_by
            return membership


class InvitationVerificationChallenge(models.Model):
    """One-use verification for a tenant Lead Mentor invitation."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    invitation = models.ForeignKey(OrganizationInvitation, on_delete=models.CASCADE)
    host = models.CharField(max_length=255)
    session_digest = models.CharField(max_length=64)
    invitation_digest = models.CharField(max_length=64)
    code_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(null=True)


class OrganizationEmailDomain(models.Model):
    """A manually reviewed sending-domain claim, separate from portal routing."""

    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_DISABLED = "disabled"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_DISABLED, "Disabled"),
    ]

    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="email_domains"
    )
    hostname = models.CharField(max_length=253)
    status = models.CharField(
        max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requested_email_domains",
    )
    requested_at = models.DateTimeField(auto_now_add=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_email_domains",
    )
    approved_at = models.DateTimeField(null=True, blank=True)

    objects = OrganizationManager()

    class Meta:
        ordering = ["hostname"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "hostname"],
                name="org_email_domain_org_host_uniq",
            ),
            models.UniqueConstraint(
                fields=["hostname"],
                condition=models.Q(status="approved"),
                name="org_email_domain_approved_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(hostname=Lower(Trim("hostname")))
                & ~models.Q(hostname__endswith="."),
                name="org_email_domain_host_canonical",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "approved", "disabled"]),
                name="org_email_domain_valid_status",
            ),
            models.CheckConstraint(
                condition=~models.Q(status="approved")
                | models.Q(approved_at__isnull=False),
                name="org_email_domain_approval_time",
            ),
        ]

    def clean(self):
        from organizations.domain_utils import normalize_domain_hostname

        self.hostname = normalize_domain_hostname(self.hostname)
        if self.pk:
            identity = (
                type(self)
                .objects.filter(pk=self.pk)
                .values_list("organization_id", "hostname")
                .first()
            )
            if identity and identity != (self.organization_id, self.hostname):
                raise ValidationError(
                    "A sending domain's organization and hostname cannot be changed."
                )
        if self.status == self.STATUS_APPROVED and not (
            self.approved_at and self.approved_by_id
        ):
            raise ValidationError("Approval requires an operator and timestamp.")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return self.hostname


class OrganizationDomain(models.Model):
    """A tenant-owned hostname with explicit DNS and operator activation states."""

    STATUS_PENDING_VERIFICATION = "pending_verification"
    STATUS_DNS_VERIFIED = "dns_verified"
    STATUS_ACTIVE = "active"
    STATUS_DISABLED = "disabled"
    STATUS_CHOICES = [
        (STATUS_PENDING_VERIFICATION, "Waiting for DNS verification"),
        (STATUS_DNS_VERIFIED, "DNS verified; waiting for setup"),
        (STATUS_ACTIVE, "Active"),
        (STATUS_DISABLED, "Disabled"),
    ]

    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="domains",
    )
    hostname = models.CharField(max_length=253, unique=True)
    verification_token = models.CharField(
        max_length=64,
        default=generate_domain_verification_token,
        editable=False,
    )
    status = models.CharField(
        max_length=32,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING_VERIFICATION,
    )
    dns_verified_at = models.DateTimeField(null=True, blank=True)
    activated_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requested_organization_domains",
    )
    activated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="activated_organization_domains",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OrganizationManager()

    class Meta:
        ordering = ["hostname"]
        constraints = [
            models.UniqueConstraint(
                Lower("hostname"), name="org_domain_hostname_ci_unique"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(hostname=Lower(Trim("hostname")))
                    & ~models.Q(hostname__endswith=".")
                ),
                name="org_domain_hostname_canonical",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(status="active") | models.Q(dns_verified_at__isnull=False)
                ),
                name="org_domain_active_requires_dns",
            ),
        ]

    def clean(self):
        from organizations.domain_utils import (
            LEGACY_ORGANIZATION_HOSTNAMES,
            get_legacy_custom_hostname,
            is_momentum_hostname,
            normalize_domain_hostname,
        )

        errors = {}
        try:
            self.hostname = normalize_domain_hostname(self.hostname)
        except ValidationError as exc:
            errors["hostname"] = exc.messages
        else:
            previous_identity = (
                OrganizationDomain.objects.filter(pk=self.pk)
                .values_list("hostname", "organization_id")
                .first()
                if self.pk
                else None
            )
            if previous_identity and previous_identity != (
                self.hostname,
                self.organization_id,
            ):
                errors["hostname"] = (
                    "A domain's hostname and organization cannot be changed after it is requested."
                )
            elif previous_identity is None:
                if is_momentum_hostname(self.hostname):
                    errors["hostname"] = (
                        "Use the assigned Momentum address, not a subdomain."
                    )
                elif self.hostname in LEGACY_ORGANIZATION_HOSTNAMES and not (
                    self.organization_id and self.organization.slug.lower() == "gos"
                ):
                    errors["hostname"] = (
                        "This hostname is reserved for an existing portal."
                    )
                elif self.organization_id:
                    for organization in Organization.objects.exclude(
                        pk=self.organization_id
                    ).only("id", "settings"):
                        if (
                            get_legacy_custom_hostname(organization.settings)
                            == self.hostname
                        ):
                            errors["hostname"] = (
                                "This hostname is already configured for another organization."
                            )
                            break

        if self.status == self.STATUS_ACTIVE and not self.dns_verified_at:
            errors["status"] = "A domain must pass DNS verification before activation."
        elif self.status == self.STATUS_ACTIVE and (
            not self.activated_at or not self.activated_by_id
        ):
            errors["status"] = "An operator must confirm activation of a domain."
        if self.status == self.STATUS_DNS_VERIFIED and not self.dns_verified_at:
            errors["status"] = "A domain must pass DNS verification first."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    @property
    def verification_txt_name(self):
        from organizations.domain_utils import DOMAIN_TXT_PREFIX

        return f"{DOMAIN_TXT_PREFIX}.{self.hostname}"

    @property
    def verification_txt_value(self):
        return f"momentum-domain-verification={self.verification_token}"

    def __str__(self):
        return self.hostname


class OrganizationDomainRecovery(models.Model):
    STATUS_PENDING = "pending"
    STATUS_REVOKED = "revoked"
    STATUS_APPROVED = "approved"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_REVOKED, "Revoked"),
        (STATUS_APPROVED, "Approved"),
    ]

    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="domain_recoveries"
    )
    domain = models.ForeignKey(
        OrganizationDomain, on_delete=models.PROTECT, related_name="recoveries"
    )
    original_organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="original_domain_recoveries",
    )
    hostname = models.CharField(max_length=253)
    original_token_digest = models.CharField(max_length=64, editable=False)
    verification_token = models.CharField(
        max_length=64, default=generate_domain_verification_token, editable=False
    )
    status = models.CharField(
        max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING
    )
    dns_verified_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="requested_domain_recoveries",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_domain_recoveries",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OrganizationManager()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "domain"],
                condition=models.Q(status="pending"),
                name="org_domain_recovery_pending_unique",
            )
        ]

    @property
    def verification_txt_name(self):
        from organizations.domain_utils import DOMAIN_TXT_PREFIX

        return f"{DOMAIN_TXT_PREFIX}.{self.hostname}"

    @property
    def verification_txt_value(self):
        return f"momentum-domain-verification={self.verification_token}"

    def __str__(self):
        return self.hostname


from contextlib import suppress

from django.core.cache import cache
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver


@receiver([post_save, post_delete], sender=Organization)
def clear_organization_cache(sender, **kwargs):
    with suppress(Exception):
        from GoSAdminPortal.middleware import _default_organization

        _default_organization.cache_clear()
    with suppress(Exception):
        cache.clear()
