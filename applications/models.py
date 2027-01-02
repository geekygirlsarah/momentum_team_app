"""Models for the public application wizard.

This app supersedes the previous lightweight ``StudentApplication`` model
in ``programs``. It supports a multi-step, resumable wizard for students,
parents and prospective mentors.
"""

from __future__ import annotations

import enum
import os
import secrets
import uuid

import pghistory
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from organizations.models import OrganizationManager, OrganizationQuerySet
from programs.constants import (
    APP_ID_ALPHABET,
    APP_ID_LENGTH,
    OTP_LENGTH,
    OTP_TTL_SECONDS,
    PHONE_TYPE_CHOICES,
    RELATIONSHIP_CHOICES,
    STATE_CHOICES,
    TSHIRT_SIZE_CHOICES,
)
from programs.models.fields import EncryptedTextField


def generate_application_id() -> str:
    """Return a random 8-character application id from APP_ID_ALPHABET."""
    return "".join(secrets.choice(APP_ID_ALPHABET) for _ in range(APP_ID_LENGTH))


# --- Legacy step-key migration ----------------------------------------------
#
# The wizard originally stored each step under ``step5`` / ``step6`` /
# ``step7`` / ``step8`` / ``step6_handoff`` and later renamed those keys to
# ``step5-student`` / ``step6-experience`` / ``step7-primaryparent`` /
# ``step8-secondaryparent`` / ``step7_handoff`` (without a data migration).
# Applications created before the rename therefore hold their data under the
# legacy keys, and any code that only reads the current names would silently
# lose that data. These helpers merge the legacy keys into their current names
# wherever we load, display, or convert an application's data.


LEGACY_STEP_KEY_MAP = {
    "step5": "step5-student",
    "step6": "step6-experience",
    "step7": "step7-primaryparent",
    "step8": "step8-secondaryparent",
    "step6_handoff": "step7_handoff",
}


def _is_step_value_empty(value) -> bool:
    """Whether a captured value can be treated as "no real data".

    Matches the heuristic the review edit form uses for "touched" fields:
    ``None``, empty strings, empty collections and ``False`` all count as empty
    (so legacy data that only holds default checkbox values never wins a merge).
    """
    if value in (None, "", False):
        return True
    if isinstance(value, (list, tuple, set, dict)):
        return not value
    if isinstance(value, str):
        return not value.strip()
    return False


def _step_completeness_score(step_values: dict) -> tuple:
    """A completeness score for one step's data dict.

    Returns ``(filled values, total keys)``. ``filled`` counts values that are
    not empty, ``total`` breaks ties by favouring the dict that knows about
    more fields. Used to pick the richer of two dicts for the same step.
    """
    step_values = step_values or {}
    filled = sum(1 for v in step_values.values() if not _is_step_value_empty(v))
    return filled, len(step_values)


def normalize_step_keys(data) -> dict:
    """Merge any legacy step keys in ``data`` into their current names.

    When the same step exists under both a legacy and a current key (which
    happens when the pre-fix edit page re-saved a legacy application under the
    current names), the more complete dict is kept and the other dropped;
    ties go to the current key. All non-step keys are left untouched.
    """
    normalized = dict(data or {})
    for legacy_key, current_key in LEGACY_STEP_KEY_MAP.items():
        legacy_step = normalized.pop(legacy_key, None)
        if legacy_step is None:
            continue
        if not isinstance(legacy_step, dict):
            legacy_step = {}
        current_step = normalized.get(current_key)
        if isinstance(current_step, dict):
            if _step_completeness_score(legacy_step) > _step_completeness_score(
                current_step
            ):
                normalized[current_key] = legacy_step
        else:
            normalized[current_key] = legacy_step
    return normalized


# --- OTP helpers ------------------------------------------------------------


def generate_otp_code() -> str:
    """Return a 6-digit numeric OTP as a zero-padded string."""
    return f"{secrets.randbelow(10 ** OTP_LENGTH):0{OTP_LENGTH}d}"


class OtpVerifyResult(enum.Enum):
    """Outcome of an OTP verification attempt.

    Distinct results let the caller show accurate messages instead of
    collapsing every failure into a generic "didn't match or expired".
    """

    SUCCESS = "success"
    NO_CODE = "no_code"
    EXPIRED = "expired"
    INVALID = "invalid"
    TOO_MANY_ATTEMPTS = "too_many_attempts"


# --- Application ------------------------------------------------------------


@pghistory.track()
class Application(models.Model):
    """A single in-progress or completed application to a Program."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="applications",
        help_text="Organization this application is submitted to (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    class Type(models.TextChoices):
        STUDENT = "student", "Student"
        PARENT = "parent", "Parent / Guardian"
        MENTOR = "mentor", "Mentor / Volunteer"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"  # in progress, email not yet verified
        EMAIL_VERIFIED = "email_verified", "Email verified"
        AWAITING_PARENT = "awaiting_parent", "Awaiting parent"
        SUBMITTED = "submitted", "Submitted"
        APPROVED = "approved", "App Approved"
        APPROVED_SIGNED = "approved_signed", "Approved + Signed"
        CONVERTED = "converted", "Converted to Student"
        DECLINED = "declined", "Declined"

    application_id = models.CharField(
        max_length=APP_ID_LENGTH,
        unique=True,
        db_index=True,
        editable=False,
        help_text="Public 8-character code used to resume the application.",
    )

    applicant_type = models.CharField(
        max_length=16,
        choices=Type.choices,
        blank=True,
        help_text="Who is filling out this application.",
    )

    email = models.EmailField(
        blank=True,
        help_text="Primary email used to verify and resume the application.",
    )
    email_verified_at = models.DateTimeField(blank=True, null=True)

    program = models.ForeignKey(
        "programs.Program",
        on_delete=models.PROTECT,
        related_name="applications",
        blank=True,
        null=True,
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
        db_index=True,
    )

    # Step the user is currently on (1-9). Used to redirect them back into
    # the wizard at the right point on resume.
    current_step = models.PositiveSmallIntegerField(default=1)

    applicant_progress_at = models.DateTimeField(
        blank=True,
        null=True,
        db_index=True,
        help_text="Most recent successful applicant-driven progress update.",
    )

    superseded_at = models.DateTimeField(
        blank=True,
        null=True,
        help_text="When this unfinished application was replaced by a restart.",
    )

    # Free-form bag of partial form data captured per step. Each step writes
    # its own sub-key (e.g. {"step5": {...}, "step6": {...}}). Keeping this
    # loose lets us iterate on individual steps without schema churn.
    data = models.JSONField(default=dict, blank=True)

    # OTP for email verification: hashed code + expiry.
    otp_hash = models.CharField(max_length=128, blank=True, default="")
    otp_expires_at = models.DateTimeField(blank=True, null=True)
    otp_attempts = models.PositiveSmallIntegerField(default=0)

    # Secret token for parent handoff. When a student hands off to a parent,
    # this token is included in the email and must be present to resume.
    handoff_token = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="Secret token required for parent handoff access.",
    )

    # Lead-mentor review fields
    decline_reason = models.TextField(blank=True, default="")
    reviewed_at = models.DateTimeField(blank=True, null=True)
    reviewed_by = models.ForeignKey(
        "auth.User",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="reviewed_applications",
    )

    # Set when a lead mentor converts an approved application into a real
    # Student record + Enrollment in the program.
    converted_student = models.ForeignKey(
        "programs.Student",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="source_applications",
    )
    converted_mentor_adult = models.ForeignKey(
        "programs.Adult",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="converted_mentor_applications",
        help_text="Mentor profile created or matched by this approved application.",
    )
    converted_at = models.DateTimeField(blank=True, null=True)

    profile_workflow_version = models.PositiveSmallIntegerField(
        default=0,
        db_default=0,
        help_text="0 keeps this application on the legacy JSON workflow.",
    )
    student_profile = models.ForeignKey(
        "programs.Student",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="application_progress_students",
    )
    primary_guardian_profile = models.ForeignKey(
        "programs.Adult",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="application_progress_primary_guardians",
    )
    secondary_guardian_profile = models.ForeignKey(
        "programs.Adult",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="application_progress_secondary_guardians",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    submitted_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["program", "status"], name="application_program_status_idx"
            ),
            models.Index(fields=["email"], name="application_email_idx"),
            models.Index(
                fields=["status", "submitted_at"], name="application_status_sub_idx"
            ),
            models.Index(fields=["created_at"], name="application_created_at_idx"),
        ]
        permissions = [
            (
                "review_application",
                "Can review applications (approve / decline / edit / delete)",
            ),
        ]

    def __str__(self) -> str:  # pragma: no cover - trivial
        email_label = self.email or "(no email)"
        return f"Application {self.application_id} [{self.applicant_type or '?'}] {email_label}"

    # -- Application ID -----------------------------------------------------

    def save(self, *args, **kwargs):
        if (
            self.student_profile_id
            or self.primary_guardian_profile_id
            or self.secondary_guardian_profile_id
            or self.converted_mentor_adult_id
        ):
            self._validate_profile_link_organizations()
        if self._state.adding and self.applicant_progress_at is None:
            self.applicant_progress_at = timezone.now()
        if not self.application_id:
            self.application_id = self._generate_unique_application_id()
        super().save(*args, **kwargs)

    def _validate_profile_link_organizations(self):
        from programs.models import Adult, Student

        if self.converted_mentor_adult_id and self.applicant_type != self.Type.MENTOR:
            raise ValidationError(
                {
                    "converted_mentor_adult": (
                        "Only mentor applications can link a converted mentor profile."
                    )
                }
            )

        links = (
            ("student_profile", Student, self.student_profile_id),
            ("primary_guardian_profile", Adult, self.primary_guardian_profile_id),
            ("secondary_guardian_profile", Adult, self.secondary_guardian_profile_id),
            ("converted_mentor_adult", Adult, self.converted_mentor_adult_id),
        )
        for field_name, model, profile_id in links:
            if profile_id is None:
                continue
            profile_organization_id = (
                model.all_objects.filter(pk=profile_id)
                .values_list("organization_id", flat=True)
                .first()
            )
            if profile_organization_id != self.organization_id:
                raise ValidationError(
                    {
                        field_name: (
                            "Application profile links must belong to the same organization."
                        )
                    }
                )

    @classmethod
    def _generate_unique_application_id(cls, max_attempts: int = 16) -> str:
        for _ in range(max_attempts):
            candidate = generate_application_id()
            if not cls.objects.filter(application_id=candidate).exists():
                return candidate
        # Astronomically unlikely with 31**8 ≈ 8.5e11 keyspace, but be defensive.
        raise RuntimeError(
            "Unable to allocate a unique application_id after "
            f"{max_attempts} attempts."
        )

    # -- Data normalization --------------------------------------------------

    def normalize_step_data(self, save: bool = False) -> dict:
        """Migrate legacy step keys in ``self.data`` to their current names.

        Applications started before the ``step5`` → ``step5-student`` key
        rename hold their data under the legacy keys; review / edit / convert
        code only understands the current names. This method merges the legacy
        keys (``normalize_step_keys``) into ``self.data`` and, with
        ``save=True``, persists the result so a stale legacy copy can never
        reappear next load. Returns the normalized ``data`` dict.
        """
        if save:
            using = self._state.db
            with transaction.atomic(using=using):
                current = (
                    type(self)
                    .objects.using(using)
                    .select_for_update()
                    .get(pk=self.pk, organization_id=self.organization_id)
                )
                normalized = normalize_step_keys(current.data)
                if normalized != current.data:
                    current.data = normalized
                    current.save(update_fields=["data", "updated_at"])
                self.data = normalized
            return self.data
        self.data = normalize_step_keys(self.data)
        return self.data

    # -- OTP ----------------------------------------------------------------

    def issue_otp(self) -> str:
        """Generate, hash and store a fresh OTP. Returns the plain code.

        The plain code is *only* returned here so the caller can email it;
        it is never persisted in plaintext.
        """
        code = generate_otp_code()
        self.otp_hash = make_password(code)
        self.otp_expires_at = timezone.now() + timezone.timedelta(
            seconds=OTP_TTL_SECONDS
        )
        self.otp_attempts = 0
        self.save(
            update_fields=["otp_hash", "otp_expires_at", "otp_attempts", "updated_at"]
        )
        return code

    def verify_otp(self, code: str) -> OtpVerifyResult:
        """Check ``code`` against the stored hash.

        Returns an :class:`OtpVerifyResult` describing the outcome. On success
        the OTP is cleared and the email is marked as verified.
        """
        if not self.otp_hash or not self.otp_expires_at:
            return OtpVerifyResult.NO_CODE
        if timezone.now() > self.otp_expires_at:
            return OtpVerifyResult.EXPIRED
        # Cap brute-force attempts.
        self.otp_attempts = (self.otp_attempts or 0) + 1
        if self.otp_attempts > 10:
            self.save(update_fields=["otp_attempts", "updated_at"])
            return OtpVerifyResult.TOO_MANY_ATTEMPTS
        if not check_password((code or "").strip(), self.otp_hash):
            self.save(update_fields=["otp_attempts", "updated_at"])
            return OtpVerifyResult.INVALID
        self.otp_hash = ""
        self.otp_expires_at = None
        self.otp_attempts = 0
        self.email_verified_at = timezone.now()
        if self.status == self.Status.DRAFT:
            self.status = self.Status.EMAIL_VERIFIED
        self.save(
            update_fields=[
                "otp_hash",
                "otp_expires_at",
                "otp_attempts",
                "email_verified_at",
                "status",
                "updated_at",
            ]
        )
        return OtpVerifyResult.SUCCESS

    def issue_handoff_token(self) -> str:
        """Generate and store a fresh handoff token. Returns it."""
        token = secrets.token_urlsafe(32)
        self.handoff_token = token
        self.save(update_fields=["handoff_token", "updated_at"])
        return token

    @property
    def email_is_verified(self) -> bool:
        return self.email_verified_at is not None

    @property
    def student_name(self) -> str:
        """Friendly name from the student draft, falling back to step 5 data."""
        student_draft = getattr(self, "student_draft", None)
        if student_draft:
            first = (
                student_draft.preferred_first_name
                or student_draft.legal_first_name
                or ""
            ).strip()
            last = (student_draft.last_name or "").strip()
            if first or last:
                return f"{first} {last}".strip()

        data = normalize_step_keys(self.data)
        step5 = data.get("step5-student") or {}
        # Support legacy "first_name" key (was the preferred name) and new keys
        first = (
            step5.get("preferred_first_name")
            or step5.get("first_name")
            or step5.get("legal_first_name")
            or ""
        ).strip()
        last = (step5.get("last_name") or "").strip()
        if first and last:
            return f"{first} {last}"
        return first or last or ""

    @property
    def primary_parent_name(self) -> str:
        """Friendly name of the primary parent from step 7 data."""
        data = normalize_step_keys(self.data)
        step6 = data.get("step7-primaryparent") or {}
        # Support legacy "first_name" key (was the legal name for parents) and new keys
        first = (step6.get("legal_first_name") or step6.get("first_name") or "").strip()
        last = (step6.get("last_name") or "").strip()
        if first and last:
            return f"{first} {last}"
        return first or last or ""

    @property
    def secondary_parent_name(self) -> str:
        """Friendly name of the secondary parent from step 8 data (if not skipped)."""
        data = normalize_step_keys(self.data)
        step7 = data.get("step8-secondaryparent") or {}
        if step7.get("_skipped"):
            return ""
        # Support legacy "first_name" key (was the legal name for parents) and new keys
        first = (step7.get("legal_first_name") or step7.get("first_name") or "").strip()
        last = (step7.get("last_name") or "").strip()
        if first and last:
            return f"{first} {last}"
        return first or last or ""

    @property
    def mentor_name(self) -> str:
        """Friendly name of the mentor from mentor_info data."""
        data = self.data or {}
        minfo = data.get("mentor_info") or {}
        # Support legacy "first_name" key (was the preferred name) and new keys
        first = (
            minfo.get("preferred_first_name")
            or minfo.get("first_name")
            or minfo.get("legal_first_name")
            or ""
        ).strip()
        last = (minfo.get("last_name") or "").strip()
        if first and last:
            return f"{first} {last}"
        return first or last or ""

    @property
    def is_mentor(self) -> bool:
        """``True`` if this application is for a mentor / volunteer."""
        return self.applicant_type == self.Type.MENTOR

    @property
    def applicant_name(self) -> str:
        """Friendly name of the main person applying (student or mentor)."""
        if self.is_mentor:
            return self.mentor_name
        return self.student_name

    @property
    def status_label(self) -> str:
        """Status label for display, adjusted for converted mentors."""
        if self.status == self.Status.CONVERTED and self.is_mentor:
            return "Converted to Mentor"
        return self.get_status_display()


class ApplicationReminderDelivery(models.Model):
    """Claim and outcome metadata for one application reminder trigger."""

    class Phase(models.TextChoices):
        DRAFT = "draft", "Draft"
        MISSING_DOCUMENTS = "missing_documents", "Missing documents"

    class ReminderType(models.TextChoices):
        INACTIVITY = "inactivity", "Inactivity"
        DEADLINE = "deadline", "Deadline"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        ACCEPTED = "accepted", "Accepted by transport"
        FAILED = "failed", "Confirmed pre-send failure"
        UNKNOWN = "unknown", "Unknown delivery outcome"

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="application_reminder_deliveries",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="reminder_deliveries",
    )
    phase = models.CharField(max_length=32, choices=Phase.choices)
    reminder_type = models.CharField(max_length=16, choices=ReminderType.choices)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PENDING
    )
    claimed_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    attempt_count = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("application", "phase", "reminder_type"),
                name="unique_application_reminder_phase_type",
            )
        ]
        indexes = [
            models.Index(
                fields=("organization", "status", "claimed_at"),
                name="app_reminder_org_status_idx",
            )
        ]

    def clean(self):
        super().clean()
        if (
            self.application_id
            and self.organization_id
            and self.application.organization_id != self.organization_id
        ):
            raise ValidationError(
                {
                    "organization": "The reminder and application must share an organization."
                }
            )

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return (
            f"Reminder for {self.application.application_id} "
            f"({self.phase}/{self.reminder_type})"
        )


class ApplicationDraftRevisionQuerySet(OrganizationQuerySet):
    def update(self, **kwargs):
        kwargs["revision"] = models.F("revision") + 1
        return super().update(**kwargs)


class ApplicationStudentDraft(models.Model):
    """Typed applicant-owned student details, not a live student profile."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="application_student_drafts",
    )
    objects = OrganizationManager.from_queryset(ApplicationDraftRevisionQuerySet)()
    application = models.OneToOneField(
        Application,
        on_delete=models.CASCADE,
        related_name="student_draft",
    )
    revision = models.PositiveIntegerField(default=1, db_default=1, editable=False)

    legal_first_name = models.CharField(max_length=150, blank=True, null=True)
    preferred_first_name = models.CharField(max_length=150, blank=True, null=True)
    last_name = models.CharField(max_length=150, blank=True, null=True)
    pronouns = models.CharField(max_length=50, blank=True, null=True)
    date_of_birth = models.DateField(blank=True, null=True)
    confirm_age = models.BooleanField(blank=True, null=True)

    address = models.CharField(max_length=255, blank=True, null=True)
    city = models.CharField(max_length=100, blank=True, null=True)
    state = models.CharField(
        max_length=50, choices=STATE_CHOICES, blank=True, null=True
    )
    zip_code = models.CharField(max_length=20, blank=True, null=True)
    personal_email = models.EmailField(blank=True, null=True)
    phone_number = models.CharField(max_length=30, blank=True, null=True)
    phone_type = models.CharField(
        max_length=20, choices=PHONE_TYPE_CHOICES, blank=True, null=True
    )
    can_receive_texts = models.BooleanField(blank=True, null=True)
    directory_consent = models.BooleanField(blank=True, null=True)

    nces_school = models.ForeignKey(
        "programs.NCESSchool",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="application_student_drafts",
        help_text="NCES school catalog match (shared reference data).",
    )
    school_name = models.CharField(max_length=150, blank=True, null=True)
    school_not_listed = models.BooleanField(blank=True, null=True)
    is_homeschooled = models.BooleanField(default=False)
    grade = models.PositiveSmallIntegerField(blank=True, null=True)
    confirm_grade = models.BooleanField(blank=True, null=True)
    graduation_year = models.PositiveSmallIntegerField(blank=True, null=True)
    tshirt_size = models.CharField(
        max_length=10, choices=TSHIRT_SIZE_CHOICES, blank=True, null=True
    )
    race_ethnicities = models.ManyToManyField(
        "programs.RaceEthnicity",
        through="ApplicationStudentDraftRaceEthnicity",
        related_name="application_student_drafts",
        blank=True,
    )

    allergies = EncryptedTextField(blank=True, null=True)
    allergies_answered = models.BooleanField(blank=True, null=True)
    dietary_restrictions = EncryptedTextField(blank=True, null=True)
    dietary_restrictions_answered = models.BooleanField(blank=True, null=True)
    medical_notes = EncryptedTextField(blank=True, null=True)
    medical_notes_answered = models.BooleanField(blank=True, null=True)

    def clean(self):
        super().clean()
        if self.application_id and self.organization_id:
            application_org_id = (
                Application.objects.filter(pk=self.application_id)
                .values_list("organization_id", flat=True)
                .first()
            )
            if application_org_id != self.organization_id:
                raise ValidationError(
                    {
                        "organization": (
                            "The student draft and application must share an "
                            "organization."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        self.clean()
        if self.pk is None:
            super().save(*args, **kwargs)
            return
        using = kwargs.get("using") or self._state.db or "default"
        with transaction.atomic(using=using):
            current_revision = (
                type(self)
                .objects.using(using)
                .select_for_update()
                .filter(pk=self.pk)
                .values_list("revision", flat=True)
                .first()
            )
            if current_revision is not None:
                self.revision = current_revision + 1
                update_fields = kwargs.get("update_fields")
                if update_fields is not None:
                    kwargs["update_fields"] = set(update_fields) | {"revision"}
            super().save(*args, **kwargs)

    def __str__(self):
        return f"Student draft for {self.application.application_id}"


class ApplicationStudentDraftRaceEthnicity(models.Model):
    """Tenant-owned race/ethnicity selection for a student application draft."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="application_student_draft_race_ethnicities",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    student_draft = models.ForeignKey(
        ApplicationStudentDraft,
        on_delete=models.CASCADE,
        related_name="race_ethnicity_links",
    )
    race_ethnicity = models.ForeignKey(
        "programs.RaceEthnicity",
        on_delete=models.PROTECT,
        related_name="application_student_draft_links",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("student_draft", "race_ethnicity"),
                name="unique_application_student_draft_race",
            )
        ]

    def clean(self):
        super().clean()
        if self.student_draft_id and self.organization_id:
            draft_org_id = (
                ApplicationStudentDraft.objects.filter(pk=self.student_draft_id)
                .values_list("organization_id", flat=True)
                .first()
            )
            if draft_org_id != self.organization_id:
                raise ValidationError(
                    {
                        "organization": (
                            "The race/ethnicity link and student draft must share "
                            "an organization."
                        )
                    }
                )
        if self.race_ethnicity_id and self.organization_id:
            race_org_id = (
                self.race_ethnicity.__class__.objects.filter(pk=self.race_ethnicity_id)
                .values_list("organization_id", flat=True)
                .first()
            )
            if race_org_id != self.organization_id:
                raise ValidationError(
                    {
                        "organization": (
                            "The race/ethnicity option and draft must share an "
                            "organization."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)


class ApplicationGuardianDraft(models.Model):
    """Typed contact details for one guardian slot on an application."""

    class Slot(models.TextChoices):
        PRIMARY = "primary", "Primary"
        SECONDARY = "secondary", "Secondary"

    class Presence(models.TextChoices):
        UNANSWERED = "unanswered", "Not answered"
        PRESENT = "present", "Present"
        SKIPPED = "skipped", "Skipped"

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="application_guardian_drafts",
    )
    objects = OrganizationManager.from_queryset(ApplicationDraftRevisionQuerySet)()
    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="guardian_drafts",
    )
    revision = models.PositiveIntegerField(default=1, db_default=1, editable=False)
    slot = models.CharField(max_length=16, choices=Slot.choices)
    presence = models.CharField(
        max_length=16,
        choices=Presence.choices,
        default=Presence.UNANSWERED,
    )

    legal_first_name = models.CharField(max_length=150, blank=True, null=True)
    preferred_first_name = models.CharField(max_length=150, blank=True, null=True)
    last_name = models.CharField(max_length=150, blank=True, null=True)
    pronouns = models.CharField(max_length=50, blank=True, null=True)
    relationship_to_student = models.CharField(
        max_length=20, choices=RELATIONSHIP_CHOICES, blank=True, null=True
    )
    specific_relationship = models.CharField(max_length=100, blank=True, null=True)
    email = models.EmailField(blank=True, null=True)
    address = models.CharField(max_length=255, blank=True, null=True)
    city = models.CharField(max_length=100, blank=True, null=True)
    state = models.CharField(
        max_length=50, choices=STATE_CHOICES, blank=True, null=True
    )
    zip_code = models.CharField(max_length=20, blank=True, null=True)
    phone_number = models.CharField(max_length=30, blank=True, null=True)
    phone_type = models.CharField(
        max_length=20, choices=PHONE_TYPE_CHOICES, blank=True, null=True
    )
    can_receive_texts = models.BooleanField(blank=True, null=True)
    email_updates = models.BooleanField(blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("application", "slot"),
                name="unique_application_guardian_slot",
            )
        ]

    def clean(self):
        super().clean()
        if self.application_id and self.organization_id:
            application_org_id = (
                Application.objects.filter(pk=self.application_id)
                .values_list("organization_id", flat=True)
                .first()
            )
            if application_org_id != self.organization_id:
                raise ValidationError(
                    {
                        "organization": (
                            "The guardian draft and application must share an "
                            "organization."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        self.clean()
        if self.pk is None:
            super().save(*args, **kwargs)
            return
        using = kwargs.get("using") or self._state.db or "default"
        with transaction.atomic(using=using):
            current_revision = (
                type(self)
                .objects.using(using)
                .select_for_update()
                .filter(pk=self.pk)
                .values_list("revision", flat=True)
                .first()
            )
            if current_revision is not None:
                self.revision = current_revision + 1
                update_fields = kwargs.get("update_fields")
                if update_fields is not None:
                    kwargs["update_fields"] = set(update_fields) | {"revision"}
            super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.get_slot_display()} guardian draft for {self.application.application_id}"


class ApplicationQuestionSet(models.Model):
    """Frozen question set for one application and program."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="application_question_sets",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="question_sets",
    )
    program = models.ForeignKey(
        "programs.Program",
        on_delete=models.PROTECT,
        related_name="application_question_sets",
    )
    frozen_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("application", "program"),
                name="unique_application_program_question_set",
            )
        ]

    def clean(self):
        super().clean()
        if self.application_id and self.organization_id:
            application_org_id = (
                Application.objects.filter(pk=self.application_id)
                .values_list("organization_id", flat=True)
                .first()
            )
            if application_org_id != self.organization_id:
                raise ValidationError(
                    {
                        "organization": (
                            "The question set and application must share an "
                            "organization."
                        )
                    }
                )
        if self.program_id and self.organization_id:
            program_org_id = (
                self.program.__class__.objects.filter(pk=self.program_id)
                .values_list("organization_id", flat=True)
                .first()
            )
            if program_org_id != self.organization_id:
                raise ValidationError(
                    {
                        "organization": (
                            "The question set and program must share an "
                            "organization."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Question set for {self.application.application_id} / {self.program}"


class ApplicationQuestionAnswer(models.Model):
    """One ordered, wording-preserving answer in a frozen question set."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="application_question_answers",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    question_set = models.ForeignKey(
        ApplicationQuestionSet,
        on_delete=models.CASCADE,
        related_name="answers",
    )
    position = models.PositiveIntegerField()
    question_id = models.UUIDField()
    question_text = models.TextField()
    is_required = models.BooleanField()
    answer = models.TextField(blank=True, null=True)

    class Meta:
        ordering = ["position", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=("question_set", "question_id"),
                name="unique_application_question_snapshot_id",
            ),
            models.UniqueConstraint(
                fields=("question_set", "position"),
                name="unique_application_question_snapshot_position",
            ),
        ]

    def clean(self):
        super().clean()
        if self.question_set_id and self.organization_id:
            question_set_org_id = (
                ApplicationQuestionSet.objects.filter(pk=self.question_set_id)
                .values_list("organization_id", flat=True)
                .first()
            )
            if question_set_org_id != self.organization_id:
                raise ValidationError(
                    {
                        "organization": (
                            "The question answer and set must share an " "organization."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.question_text} ({self.question_set_id})"


class ApplicationFixedAnswer(models.Model):
    """A fixed experience answer keyed by the legacy/current source location."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="application_fixed_answers",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="fixed_answers",
    )
    source_step = models.CharField(max_length=32)
    question_key = models.CharField(max_length=100)
    answer = models.TextField(blank=True, null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("application", "source_step", "question_key"),
                name="unique_application_fixed_answer_source",
            )
        ]

    def clean(self):
        super().clean()
        if self.application_id and self.organization_id:
            application_org_id = (
                Application.objects.filter(pk=self.application_id)
                .values_list("organization_id", flat=True)
                .first()
            )
            if application_org_id != self.organization_id:
                raise ValidationError(
                    {
                        "organization": (
                            "The fixed answer and application must share an "
                            "organization."
                        )
                    }
                )

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.source_step}/{self.question_key} on {self.application_id}"


# --- Step 9: post-approval signed-document uploads --------------------------


def _application_doc_upload_to(instance, filename):
    """Store signed uploads under the owning organization's private directory."""
    from programs.utils.files import build_upload_path

    aid = (
        instance.application.application_id if instance.application_id else "unassigned"
    )
    extension = os.path.splitext(filename or "")[1].lower()
    if len(extension) > 10 or not extension[1:].isalnum():
        extension = ""
    prefix = f"private/application_documents/{instance.organization_id}/{aid}"
    return build_upload_path(prefix, filename=f"{uuid.uuid4().hex}{extension}")


class ApplicationDocumentSubmission(models.Model):
    """A signed (or completed) document uploaded by an approved applicant
    in response to a :class:`programs.ProgramDocument`.

    One row per (application, program document). Re-uploading replaces the
    file on the existing row.
    """

    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="document_submissions",
    )
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="application_document_submissions",
        help_text="Organization that owns this submission (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    document = models.ForeignKey(
        "programs.ProgramDocument",
        on_delete=models.CASCADE,
        related_name="submissions",
    )
    file = models.FileField(upload_to=_application_doc_upload_to, max_length=255)
    uploaded_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("application", "document")
        ordering = ["document__display_order", "document__name"]

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"Submission for {self.document} on {self.application.application_id}"


class StudentApplicationAnswer(models.Model):
    """A question and answer associated with a particular application."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="student_application_answers",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    student = models.ForeignKey(
        "programs.Student",
        on_delete=models.CASCADE,
        related_name="application_answers",
    )
    application = models.ForeignKey(
        Application, on_delete=models.CASCADE, related_name="student_answers"
    )
    source_step = models.CharField(max_length=32)
    question_key = models.CharField(max_length=100)
    question_text = models.TextField()
    answer = models.TextField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("application", "source_step", "question_key"),
                name="unique_student_application_answer",
            )
        ]
        ordering = ["-application__created_at", "application_id", "source_step", "id"]


class ProgramApplicationQuestion(models.Model):
    """A configurable question belonging to one program and organization."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="application_questions",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    program = models.ForeignKey(
        "programs.Program",
        on_delete=models.CASCADE,
        related_name="application_questions",
    )
    question_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    text = models.TextField()
    is_required = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    display_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "pk"]

    def clean(self):
        super().clean()
        if (
            self.program_id
            and self.organization_id
            and self.program.organization_id != self.organization_id
        ):
            raise ValidationError(
                "The question and program must belong to the same organization."
            )

    def __str__(self):
        return self.text


@pghistory.track()
class ApplicationIdentityProposal(models.Model):
    """Tenant-owned identity resolution for an application person slot."""

    class SubjectSlot(models.TextChoices):
        STUDENT = "student", "Student"
        PRIMARY_GUARDIAN = "primary_guardian", "Primary guardian"
        SECONDARY_GUARDIAN = "secondary_guardian", "Secondary guardian"
        MENTOR = "mentor", "Mentor"

    class MatchState(models.TextChoices):
        NO_MATCH = "no_match", "No matching profile"
        UNIQUE = "unique", "Unique profile match"
        AMBIGUOUS = "ambiguous", "Ambiguous profile matches"

    class Decision(models.TextChoices):
        PENDING = "pending", "Pending review"
        CONFIRMED = "confirmed", "Identity confirmed"
        REJECTED = "rejected", "Identity rejected"
        NO_MATCH = "no_match", "No existing profile"

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="application_identity_proposals",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="identity_proposals",
    )
    subject_slot = models.CharField(max_length=24, choices=SubjectSlot.choices)
    match_state = models.CharField(max_length=16, choices=MatchState.choices)
    candidate_student = models.ForeignKey(
        "programs.Student",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="application_identity_candidates",
    )
    candidate_adult = models.ForeignKey(
        "programs.Adult",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="application_identity_candidates",
    )
    target_student = models.ForeignKey(
        "programs.Student",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="application_identity_targets",
    )
    target_adult = models.ForeignKey(
        "programs.Adult",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="application_identity_targets",
    )
    baseline_application_updated_at = models.DateTimeField(blank=True, null=True)
    application_profile_id = models.PositiveBigIntegerField(blank=True, null=True)
    application_profile_revision = models.PositiveIntegerField(blank=True, null=True)
    candidate_baseline_revision = models.PositiveIntegerField(blank=True, null=True)
    target_baseline_revision = models.PositiveIntegerField(blank=True, null=True)
    decision = models.CharField(
        max_length=16, choices=Decision.choices, default=Decision.PENDING
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="reviewed_application_identity_proposals",
    )
    reviewed_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("application", "subject_slot"),
                name="unique_application_identity_subject",
            ),
            models.CheckConstraint(
                condition=models.Q(candidate_student__isnull=True)
                | models.Q(candidate_adult__isnull=True),
                name="app_identity_one_candidate_type",
            ),
            models.CheckConstraint(
                condition=models.Q(target_student__isnull=True)
                | models.Q(target_adult__isnull=True),
                name="app_identity_one_target_type",
            ),
        ]

    def _capture_baselines(self):
        from programs.models import Adult, Student

        application = None
        if self.application_id and self.organization_id:
            application = (
                Application.objects.filter(
                    pk=self.application_id,
                    organization_id=self.organization_id,
                )
                .values(
                    "updated_at",
                    "student_profile_id",
                    "primary_guardian_profile_id",
                    "secondary_guardian_profile_id",
                )
                .first()
            )
            if self.baseline_application_updated_at is None and application:
                self.baseline_application_updated_at = application["updated_at"]
        if application:
            profile_field = {
                self.SubjectSlot.STUDENT: "student_profile_id",
                self.SubjectSlot.PRIMARY_GUARDIAN: "primary_guardian_profile_id",
                self.SubjectSlot.SECONDARY_GUARDIAN: "secondary_guardian_profile_id",
            }.get(self.subject_slot)
            linked_profile_id = (
                application.get(profile_field) if profile_field else None
            )
            profile_model = (
                Student if self.subject_slot == self.SubjectSlot.STUDENT else Adult
            )
            if linked_profile_id and self.application_profile_id is None:
                self.application_profile_id = linked_profile_id
                self.application_profile_revision = (
                    profile_model.all_objects.filter(
                        pk=linked_profile_id,
                        organization_id=self.organization_id,
                    )
                    .values_list("profile_revision", flat=True)
                    .first()
                )
        for field_name, model, baseline_name in (
            ("candidate_student_id", Student, "candidate_baseline_revision"),
            ("candidate_adult_id", Adult, "candidate_baseline_revision"),
            ("target_student_id", Student, "target_baseline_revision"),
            ("target_adult_id", Adult, "target_baseline_revision"),
        ):
            profile_id = getattr(self, field_name)
            if profile_id is None or getattr(self, baseline_name) is not None:
                continue
            setattr(
                self,
                baseline_name,
                model.all_objects.filter(
                    pk=profile_id,
                    organization_id=self.organization_id,
                )
                .values_list("profile_revision", flat=True)
                .first(),
            )

    def clean(self):
        super().clean()
        if self.application_id and self.organization_id:
            application_org_id = (
                Application.objects.filter(pk=self.application_id)
                .values_list("organization_id", flat=True)
                .first()
            )
            if application_org_id != self.organization_id:
                raise ValidationError(
                    {
                        "organization": "The proposal and application must share an organization."
                    }
                )

        candidate_count = int(self.candidate_student_id is not None) + int(
            self.candidate_adult_id is not None
        )
        target_count = int(self.target_student_id is not None) + int(
            self.target_adult_id is not None
        )
        if (self.match_state == self.MatchState.UNIQUE) != (candidate_count == 1):
            raise ValidationError(
                "Only a unique match may store one candidate profile."
            )
        if self.match_state != self.MatchState.UNIQUE and candidate_count:
            raise ValidationError(
                "Ambiguous and unmatched identities cannot select a candidate."
            )
        if candidate_count and self.candidate_baseline_revision is None:
            raise ValidationError("A candidate profile baseline is required.")
        if bool(self.application_profile_id) != bool(self.application_profile_revision):
            raise ValidationError("An application profile baseline is incomplete.")
        if self.subject_slot not in self.SubjectSlot.values:
            raise ValidationError(
                {"subject_slot": "Choose a valid application person slot."}
            )
        expected_profile_field = (
            "student" if self.subject_slot == self.SubjectSlot.STUDENT else "adult"
        )
        for field_name in (
            "candidate_student_id",
            "candidate_adult_id",
            "target_student_id",
            "target_adult_id",
        ):
            profile_id = getattr(self, field_name)
            if profile_id is not None and expected_profile_field not in field_name:
                raise ValidationError(
                    {
                        field_name.removesuffix(
                            "_id"
                        ): "Profile type does not match the application person slot."
                    }
                )
        if target_count > 1:
            raise ValidationError("An identity proposal can target one profile only.")
        if target_count and self.target_baseline_revision is None:
            raise ValidationError("A target profile baseline is required.")
        if self.decision == self.Decision.CONFIRMED and target_count != 1:
            raise ValidationError("A confirmed identity must have one target profile.")
        if (
            self.decision in (self.Decision.NO_MATCH, self.Decision.REJECTED)
            and target_count
        ):
            raise ValidationError(
                "Unmatched or rejected identities cannot retain a target."
            )
        if (
            self.candidate_student_id
            and self.target_student_id
            and self.candidate_student_id != self.target_student_id
        ) or (
            self.candidate_adult_id
            and self.target_adult_id
            and self.candidate_adult_id != self.target_adult_id
        ):
            raise ValidationError(
                "A unique identity must use its matching candidate profile."
            )
        if self.match_state not in self.MatchState.values:
            raise ValidationError(
                {"match_state": "Choose a valid identity match state."}
            )
        if self.decision not in self.Decision.values:
            raise ValidationError({"decision": "Choose a valid identity decision."})
        if self.decision != self.Decision.PENDING and not (
            self.reviewed_by_id and self.reviewed_at
        ):
            raise ValidationError(
                "A reviewed identity decision needs reviewer metadata."
            )

        from programs.models import Adult, Student

        profile_links = (
            ("candidate_student_id", Student),
            ("candidate_adult_id", Adult),
            ("target_student_id", Student),
            ("target_adult_id", Adult),
        )
        for field_name, model in profile_links:
            profile_id = getattr(self, field_name)
            if profile_id is None:
                continue
            profile = model.all_objects.filter(
                pk=profile_id,
                organization_id=self.organization_id,
                is_incomplete_application_profile=False,
            ).first()
            if profile is None:
                raise ValidationError(
                    {
                        field_name.removesuffix(
                            "_id"
                        ): "Profile must be active and in this organization."
                    }
                )

    def save(self, *args, **kwargs):
        if self._state.adding:
            self._capture_baselines()
        self.clean()
        super().save(*args, **kwargs)

    def set_target_profile(self, profile):
        from programs.models import Adult, Student

        if profile.organization_id != self.organization_id:
            raise ValidationError(
                "The target profile must belong to this organization."
            )
        if profile.is_incomplete_application_profile:
            raise ValidationError("An incomplete profile cannot be an identity target.")
        if isinstance(profile, Student):
            self.target_student = profile
            self.target_adult = None
        elif isinstance(profile, Adult):
            self.target_adult = profile
            self.target_student = None
        else:
            raise ValidationError(
                "Identity targets must be student or guardian profiles."
            )
        self.target_baseline_revision = profile.profile_revision

    def is_baseline_current(self):
        application = (
            Application.objects.filter(
                pk=self.application_id,
                organization_id=self.organization_id,
            )
            .values("updated_at", "superseded_at", "status")
            .first()
        )
        if (
            application is None
            or application["updated_at"] != self.baseline_application_updated_at
            or application["superseded_at"] is not None
            or application["status"]
            not in (
                Application.Status.DRAFT,
                Application.Status.EMAIL_VERIFIED,
                Application.Status.AWAITING_PARENT,
                Application.Status.SUBMITTED,
            )
        ):
            return False
        linked_profile_field = {
            self.SubjectSlot.STUDENT: "student_profile_id",
            self.SubjectSlot.PRIMARY_GUARDIAN: "primary_guardian_profile_id",
            self.SubjectSlot.SECONDARY_GUARDIAN: "secondary_guardian_profile_id",
        }.get(self.subject_slot)
        if linked_profile_field:
            application_profile_id = (
                Application.objects.filter(
                    pk=self.application_id,
                    organization_id=self.organization_id,
                )
                .values_list(linked_profile_field, flat=True)
                .first()
            )
            if application_profile_id != self.application_profile_id:
                return False
        if self.application_profile_id:
            from programs.models import Adult, Student

            profile_model = (
                Student if self.subject_slot == self.SubjectSlot.STUDENT else Adult
            )
            linked_revision = (
                profile_model.all_objects.filter(
                    pk=self.application_profile_id,
                    organization_id=self.organization_id,
                )
                .values_list("profile_revision", flat=True)
                .first()
            )
            if linked_revision != self.application_profile_revision:
                return False
        candidate_count = int(self.candidate_student_id is not None) + int(
            self.candidate_adult_id is not None
        )
        target_count = int(self.target_student_id is not None) + int(
            self.target_adult_id is not None
        )
        if self.match_state == self.MatchState.UNIQUE and candidate_count != 1:
            return False
        if candidate_count and self.candidate_baseline_revision is None:
            return False
        if not candidate_count and self.candidate_baseline_revision is not None:
            return False
        if target_count and self.target_baseline_revision is None:
            return False
        if not target_count and self.target_baseline_revision is not None:
            return False
        from programs.models import Adult, Student

        for field_name, model, baseline_name in (
            ("candidate_student_id", Student, "candidate_baseline_revision"),
            ("candidate_adult_id", Adult, "candidate_baseline_revision"),
            ("target_student_id", Student, "target_baseline_revision"),
            ("target_adult_id", Adult, "target_baseline_revision"),
        ):
            profile_id = getattr(self, field_name)
            if profile_id is None:
                continue
            current = (
                model.all_objects.filter(
                    pk=profile_id,
                    organization_id=self.organization_id,
                    is_incomplete_application_profile=False,
                )
                .values_list("profile_revision", flat=True)
                .first()
            )
            if current is None or current != getattr(self, baseline_name):
                return False
        return True

    def __str__(self):
        return f"Identity proposal for {self.application.application_id} ({self.subject_slot})"


@pghistory.track()
class ApplicationRelationshipProposal(models.Model):
    """Tenant-owned proposed relationship change; never changes live access."""

    class Action(models.TextChoices):
        ADD = "add", "Add relationship"
        REMOVE = "remove", "Remove relationship"
        REPLACE = "replace", "Replace relationship"
        SET_PRIMARY = "set_primary", "Set primary contact"

    class Decision(models.TextChoices):
        PENDING = "pending", "Pending review"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="application_relationship_proposals",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    application = models.ForeignKey(
        Application,
        on_delete=models.CASCADE,
        related_name="relationship_proposals",
    )
    action = models.CharField(max_length=16, choices=Action.choices)
    student_profile = models.ForeignKey(
        "programs.Student",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="application_relationship_proposals",
    )
    student_draft = models.ForeignKey(
        ApplicationStudentDraft,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="relationship_proposals",
    )
    guardian_profile = models.ForeignKey(
        "programs.Adult",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="application_relationship_proposals",
    )
    guardian_draft = models.ForeignKey(
        ApplicationGuardianDraft,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="relationship_proposals",
    )
    relationship_to_student = models.CharField(
        max_length=20, choices=RELATIONSHIP_CHOICES, blank=True
    )
    baseline_application_updated_at = models.DateTimeField(blank=True, null=True)
    baseline_student_draft_revision = models.PositiveIntegerField(blank=True, null=True)
    baseline_guardian_draft_revision = models.PositiveIntegerField(
        blank=True, null=True
    )
    baseline_student_revision = models.PositiveIntegerField(blank=True, null=True)
    baseline_guardian_revision = models.PositiveIntegerField(blank=True, null=True)
    baseline_application_student_revision = models.PositiveIntegerField(
        blank=True, null=True
    )
    baseline_application_guardian_revision = models.PositiveIntegerField(
        blank=True, null=True
    )
    baseline_application_student_profile_id = models.PositiveBigIntegerField(
        blank=True, null=True
    )
    baseline_application_guardian_profile_id = models.PositiveBigIntegerField(
        blank=True, null=True
    )
    baseline_relationship_id = models.PositiveBigIntegerField(blank=True, null=True)
    baseline_relationship_revision = models.PositiveIntegerField(blank=True, null=True)
    baseline_primary_relationship_id = models.PositiveBigIntegerField(
        blank=True, null=True
    )
    baseline_primary_relationship_revision = models.PositiveIntegerField(
        blank=True, null=True
    )
    decision = models.CharField(
        max_length=16, choices=Decision.choices, default=Decision.PENDING
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="reviewed_application_relationship_proposals",
    )
    reviewed_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(student_profile__isnull=True, student_draft__isnull=False)
                    | models.Q(
                        student_profile__isnull=False, student_draft__isnull=True
                    )
                ),
                name="app_relationship_one_student_source",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        guardian_profile__isnull=True, guardian_draft__isnull=False
                    )
                    | models.Q(
                        guardian_profile__isnull=False, guardian_draft__isnull=True
                    )
                ),
                name="app_relationship_one_guardian_source",
            ),
        ]

    def _capture_baselines(self):
        from programs.models import Adult, AdultStudentRelationship, Student

        application = None
        if self.application_id and self.organization_id:
            application = (
                Application.objects.filter(
                    pk=self.application_id,
                    organization_id=self.organization_id,
                )
                .values(
                    "updated_at",
                    "student_profile_id",
                    "primary_guardian_profile_id",
                    "secondary_guardian_profile_id",
                )
                .first()
            )
            if self.baseline_application_updated_at is None and application:
                self.baseline_application_updated_at = application["updated_at"]
        if application and self.student_draft_id:
            student_id = application["student_profile_id"]
            self.baseline_application_student_profile_id = student_id
            if student_id:
                self.baseline_application_student_revision = (
                    Student.all_objects.filter(
                        pk=student_id,
                        organization_id=self.organization_id,
                    )
                    .values_list("profile_revision", flat=True)
                    .first()
                )
        if application and self.guardian_draft_id:
            guardian_slot = (
                ApplicationGuardianDraft.objects.filter(
                    pk=self.guardian_draft_id,
                    organization_id=self.organization_id,
                    application_id=self.application_id,
                )
                .values_list("slot", flat=True)
                .first()
            )
            guardian_field = {
                ApplicationGuardianDraft.Slot.PRIMARY: "primary_guardian_profile_id",
                ApplicationGuardianDraft.Slot.SECONDARY: "secondary_guardian_profile_id",
            }.get(guardian_slot)
            guardian_id = application.get(guardian_field) if guardian_field else None
            self.baseline_application_guardian_profile_id = guardian_id
            if guardian_id:
                self.baseline_application_guardian_revision = (
                    Adult.all_objects.filter(
                        pk=guardian_id,
                        organization_id=self.organization_id,
                    )
                    .values_list("profile_revision", flat=True)
                    .first()
                )
        for field_name, model, baseline_name in (
            (
                "student_draft_id",
                ApplicationStudentDraft,
                "baseline_student_draft_revision",
            ),
            (
                "guardian_draft_id",
                ApplicationGuardianDraft,
                "baseline_guardian_draft_revision",
            ),
            ("student_profile_id", Student, "baseline_student_revision"),
            ("guardian_profile_id", Adult, "baseline_guardian_revision"),
        ):
            profile_id = getattr(self, field_name)
            if profile_id is None or getattr(self, baseline_name) is not None:
                continue
            manager = (
                model.objects if field_name.endswith("draft_id") else model.all_objects
            )
            setattr(
                self,
                baseline_name,
                manager.filter(
                    pk=profile_id,
                    organization_id=self.organization_id,
                )
                .values_list(
                    (
                        "revision"
                        if field_name.endswith("draft_id")
                        else "profile_revision"
                    ),
                    flat=True,
                )
                .first(),
            )
        if (
            self.baseline_relationship_id
            and self.baseline_relationship_revision is None
        ):
            self.baseline_relationship_revision = (
                AdultStudentRelationship.all_objects.filter(
                    pk=self.baseline_relationship_id,
                    organization_id=self.organization_id,
                )
                .values_list("revision", flat=True)
                .first()
            )
        if (
            self.action == self.Action.SET_PRIMARY
            and self.baseline_primary_relationship_id is None
            and self.student_profile_id
        ):
            self.baseline_primary_relationship_id = (
                Student.all_objects.filter(
                    pk=self.student_profile_id,
                    organization_id=self.organization_id,
                )
                .values_list("primary_contact_relationship_id", flat=True)
                .first()
            )
        if (
            self.baseline_primary_relationship_id
            and self.baseline_primary_relationship_revision is None
        ):
            self.baseline_primary_relationship_revision = (
                AdultStudentRelationship.all_objects.filter(
                    pk=self.baseline_primary_relationship_id,
                    organization_id=self.organization_id,
                )
                .values_list("revision", flat=True)
                .first()
            )

    def clean(self):
        super().clean()
        if self.application_id and self.organization_id:
            application_org_id = (
                Application.objects.filter(pk=self.application_id)
                .values_list("organization_id", flat=True)
                .first()
            )
            if application_org_id != self.organization_id:
                raise ValidationError(
                    {
                        "organization": "The proposal and application must share an organization."
                    }
                )

        if bool(self.student_profile_id) == bool(self.student_draft_id):
            raise ValidationError(
                "Select exactly one student profile or application draft."
            )
        if bool(self.guardian_profile_id) == bool(self.guardian_draft_id):
            raise ValidationError(
                "Select exactly one guardian profile or application draft."
            )
        if self.action not in self.Action.values:
            raise ValidationError({"action": "Choose a valid relationship action."})
        if self.decision not in self.Decision.values:
            raise ValidationError({"decision": "Choose a valid relationship decision."})
        if self.relationship_to_student and self.relationship_to_student not in dict(
            RELATIONSHIP_CHOICES
        ):
            raise ValidationError(
                {"relationship_to_student": "Choose a valid relationship type."}
            )

        from programs.models import Adult, AdultStudentRelationship, Student

        for field_name, model in (
            ("student_profile_id", Student),
            ("guardian_profile_id", Adult),
        ):
            profile_id = getattr(self, field_name)
            if (
                profile_id is not None
                and not model.all_objects.filter(
                    pk=profile_id,
                    organization_id=self.organization_id,
                    is_incomplete_application_profile=False,
                ).exists()
            ):
                raise ValidationError(
                    {
                        field_name.removesuffix(
                            "_id"
                        ): "Profile must be active and in this organization."
                    }
                )
        for field_name, model in (
            ("student_draft_id", ApplicationStudentDraft),
            ("guardian_draft_id", ApplicationGuardianDraft),
        ):
            draft_id = getattr(self, field_name)
            if (
                draft_id is not None
                and not model.objects.filter(
                    pk=draft_id,
                    application_id=self.application_id,
                    organization_id=self.organization_id,
                ).exists()
            ):
                raise ValidationError(
                    {
                        field_name.removesuffix(
                            "_id"
                        ): "Draft must belong to this application and organization."
                    }
                )

        if self.action in (self.Action.ADD, self.Action.REPLACE) and not (
            self.relationship_to_student
        ):
            raise ValidationError("A proposed relationship type is required.")
        if self.action in (self.Action.REMOVE, self.Action.REPLACE):
            if (
                not self.baseline_relationship_id
                or not self.baseline_relationship_revision
            ):
                raise ValidationError(
                    "Removing or replacing a relationship needs a baseline."
                )
            baseline = AdultStudentRelationship.all_objects.filter(
                pk=self.baseline_relationship_id,
                organization_id=self.organization_id,
            ).first()
            if baseline is None:
                raise ValidationError(
                    "The baseline relationship must belong to this organization."
                )
            if (
                self.student_profile_id
                and baseline.student_id != self.student_profile_id
            ):
                raise ValidationError(
                    "The baseline relationship must use the proposed student."
                )
            if self.action == self.Action.REMOVE and not (
                self.student_profile_id and self.guardian_profile_id
            ):
                raise ValidationError(
                    "Removing a relationship requires existing profiles."
                )
            if self.action == self.Action.REPLACE and not self.student_profile_id:
                raise ValidationError(
                    "Replacing a relationship requires an existing student."
                )
            if (
                self.action == self.Action.REMOVE
                and self.guardian_profile_id
                and baseline.adult_id != self.guardian_profile_id
            ):
                raise ValidationError(
                    "The baseline relationship must use the proposed guardian."
                )
        if self.action == self.Action.SET_PRIMARY and self.student_profile_id:
            if self.baseline_primary_relationship_id:
                baseline_primary = AdultStudentRelationship.all_objects.filter(
                    pk=self.baseline_primary_relationship_id,
                    organization_id=self.organization_id,
                    student_id=self.student_profile_id,
                )
                if not baseline_primary.exists():
                    raise ValidationError(
                        "The primary-contact baseline must belong to this student."
                    )
        if self.decision != self.Decision.PENDING and not (
            self.reviewed_by_id and self.reviewed_at
        ):
            raise ValidationError(
                "A reviewed relationship decision needs reviewer metadata."
            )

    def save(self, *args, **kwargs):
        if self._state.adding:
            self._capture_baselines()
        self.clean()
        super().save(*args, **kwargs)

    def is_baseline_current(self):
        application = (
            Application.objects.filter(
                pk=self.application_id,
                organization_id=self.organization_id,
            )
            .values(
                "updated_at",
                "superseded_at",
                "status",
                "student_profile_id",
                "primary_guardian_profile_id",
                "secondary_guardian_profile_id",
            )
            .first()
        )
        if (
            application is None
            or application["updated_at"] != self.baseline_application_updated_at
            or application["superseded_at"] is not None
            or application["status"]
            not in (
                Application.Status.DRAFT,
                Application.Status.EMAIL_VERIFIED,
                Application.Status.AWAITING_PARENT,
                Application.Status.SUBMITTED,
            )
        ):
            return False
        if bool(self.student_profile_id) == bool(self.student_draft_id):
            return False
        if bool(self.guardian_profile_id) == bool(self.guardian_draft_id):
            return False
        if (
            self.action not in self.Action.values
            or self.decision not in self.Decision.values
        ):
            return False
        for field_name, baseline_name in (
            ("student_profile_id", "baseline_student_revision"),
            ("student_draft_id", "baseline_student_draft_revision"),
            ("guardian_profile_id", "baseline_guardian_revision"),
            ("guardian_draft_id", "baseline_guardian_draft_revision"),
        ):
            if bool(getattr(self, field_name)) != bool(getattr(self, baseline_name)):
                return False

        from programs.models import Adult, AdultStudentRelationship, Student

        for field_name, model, baseline_name in (
            (
                "student_draft_id",
                ApplicationStudentDraft,
                "baseline_student_draft_revision",
            ),
            (
                "guardian_draft_id",
                ApplicationGuardianDraft,
                "baseline_guardian_draft_revision",
            ),
            ("student_profile_id", Student, "baseline_student_revision"),
            ("guardian_profile_id", Adult, "baseline_guardian_revision"),
        ):
            profile_id = getattr(self, field_name)
            if profile_id is None:
                continue
            manager = (
                model.objects if field_name.endswith("draft_id") else model.all_objects
            )
            profile_updated_at = (
                manager.filter(
                    pk=profile_id,
                    organization_id=self.organization_id,
                    **(
                        {}
                        if field_name.endswith("draft_id")
                        else {"is_incomplete_application_profile": False}
                    ),
                )
                .values_list(
                    (
                        "revision"
                        if field_name.endswith("draft_id")
                        else "profile_revision"
                    ),
                    flat=True,
                )
                .first()
            )
            if profile_updated_at is None or profile_updated_at != getattr(
                self, baseline_name
            ):
                return False
        linked_profile_checks = []
        if self.student_draft_id:
            student_id = application["student_profile_id"]
            if student_id != self.baseline_application_student_profile_id:
                return False
            linked_profile_checks.append(
                (student_id, Student, self.baseline_application_student_revision)
            )
        if self.guardian_draft_id:
            guardian_slot = (
                ApplicationGuardianDraft.objects.filter(
                    pk=self.guardian_draft_id,
                    organization_id=self.organization_id,
                    application_id=self.application_id,
                )
                .values_list("slot", flat=True)
                .first()
            )
            guardian_field = {
                ApplicationGuardianDraft.Slot.PRIMARY: "primary_guardian_profile_id",
                ApplicationGuardianDraft.Slot.SECONDARY: "secondary_guardian_profile_id",
            }.get(guardian_slot)
            guardian_id = application.get(guardian_field) if guardian_field else None
            if guardian_id != self.baseline_application_guardian_profile_id:
                return False
            linked_profile_checks.append(
                (guardian_id, Adult, self.baseline_application_guardian_revision)
            )
        for profile_id, model, baseline_revision in linked_profile_checks:
            if bool(profile_id) != bool(baseline_revision):
                return False
            if profile_id:
                current_revision = (
                    model.all_objects.filter(
                        pk=profile_id,
                        organization_id=self.organization_id,
                    )
                    .values_list("profile_revision", flat=True)
                    .first()
                )
                if current_revision != baseline_revision:
                    return False

        if self.baseline_relationship_id:
            relationship_revision = (
                AdultStudentRelationship.all_objects.filter(
                    pk=self.baseline_relationship_id,
                    organization_id=self.organization_id,
                )
                .values_list("revision", flat=True)
                .first()
            )
            if relationship_revision != self.baseline_relationship_revision:
                return False
        elif (
            self.action == self.Action.ADD
            and self.student_profile_id
            and self.guardian_profile_id
            and AdultStudentRelationship.all_objects.filter(
                organization_id=self.organization_id,
                student_id=self.student_profile_id,
                adult_id=self.guardian_profile_id,
            ).exists()
        ):
            return False

        if self.action == self.Action.SET_PRIMARY and self.student_profile_id:
            current_primary_id = (
                Student.all_objects.filter(
                    pk=self.student_profile_id,
                    organization_id=self.organization_id,
                )
                .values_list("primary_contact_relationship_id", flat=True)
                .first()
            )
            if current_primary_id != self.baseline_primary_relationship_id:
                return False
            if self.baseline_primary_relationship_id:
                current_primary_revision = (
                    AdultStudentRelationship.all_objects.filter(
                        pk=self.baseline_primary_relationship_id,
                        organization_id=self.organization_id,
                        student_id=self.student_profile_id,
                    )
                    .values_list("revision", flat=True)
                    .first()
                )
                if (
                    current_primary_revision
                    != self.baseline_primary_relationship_revision
                ):
                    return False
        return True

    def __str__(self):
        return f"Relationship proposal for {self.application.application_id} ({self.action})"
