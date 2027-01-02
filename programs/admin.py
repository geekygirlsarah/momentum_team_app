from django import forms
from django.contrib import admin

from momentum.admin import SuperuserOnlyAdminMixin
from organizations.models import Organization

from .forms import AdminStudentForm, AdultForm
from .models import (
    AddressGeocode,
    Adult,
    AdultStudentRelationship,
    BackgroundCheck,
    BackgroundCheckType,
    EmailDeliveryEvent,
    Enrollment,
    Fee,
    MentorAgreement,
    MentorAgreementAcceptance,
    MentorAgreementSubmission,
    MentorOnboardingStep,
    NCESSchool,
    Payment,
    Program,
    ProgramDocument,
    ProgramFeature,
    RaceEthnicity,
    RolePermission,
    School,
    SchoolDistrict,
    SlidingScale,
    SlidingScaleSettings,
    Student,
    StudentDocument,
    Team,
)


class OrganizationFixedOnChangeAdminMixin:
    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        return (*fields, "organization") if obj is not None else fields


class ConfigurationAdminMixin(OrganizationFixedOnChangeAdminMixin):
    def has_delete_permission(self, request, obj=None):
        return False


class ProgramAdminForm(forms.ModelForm):
    class Meta:
        model = Program
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        organization = None
        if self.instance.pk and self.instance.organization_id:
            organization = self.instance.organization
        elif self.is_bound:
            value = self.data.get(self.add_prefix("organization"))
            try:
                organization_id = int(value)
            except (TypeError, ValueError):
                organization_id = None
            if organization_id and 0 < organization_id <= 9223372036854775807:
                organization = Organization.objects.filter(pk=organization_id).first()
        if "features" in self.fields:
            self.fields["features"].queryset = (
                ProgramFeature.objects.for_organization(organization)
                if organization
                else ProgramFeature.objects.none()
            )
            if not organization:
                self.fields["features"].help_text = (
                    "Save the program with an organization before selecting features."
                )


@admin.register(Team)
class TeamAdmin(ConfigurationAdminMixin, SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("team_type", "number", "name", "organization")
    list_filter = ("organization", "team_type")
    search_fields = ("name", "number", "organization__name")


@admin.register(RaceEthnicity)
class RaceEthnicityAdmin(
    ConfigurationAdminMixin, SuperuserOnlyAdminMixin, admin.ModelAdmin
):
    list_display = ("name", "key", "organization", "display_order")
    list_filter = ("organization",)
    search_fields = ("name", "key", "organization__name")


@admin.register(MentorOnboardingStep)
class MentorOnboardingStepAdmin(
    ConfigurationAdminMixin, SuperuserOnlyAdminMixin, admin.ModelAdmin
):
    list_display = (
        "title",
        "organization",
        "is_required",
        "is_active",
        "display_order",
    )
    list_filter = ("organization", "is_required", "is_active")
    search_fields = ("title", "organization__name")


@admin.register(AddressGeocode)
class AddressGeocodeAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("address", "latitude", "longitude", "found", "updated_at")
    list_filter = ("found",)
    search_fields = ("address",)


@admin.register(ProgramFeature)
class ProgramFeatureAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("name", "key", "display_order")
    search_fields = ("name", "key")


@admin.register(ProgramDocument)
class ProgramDocumentAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "name",
        "program",
        "is_required",
        "is_active",
        "display_order",
        "updated_at",
    )
    list_filter = ("program", "is_required", "is_active")
    search_fields = ("name", "program__name")
    autocomplete_fields = ("program",)


@admin.register(BackgroundCheckType)
class BackgroundCheckTypeAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "name",
        "organization",
        "validity_years",
        "applies_to_students",
        "applies_to_mentors",
        "applies_to_lead_mentors",
        "applies_to_parents",
        "applies_to_alumni",
        "student_min_age_by_date",
        "student_min_age_cutoff_date",
        "student_min_age_during_program",
        "is_active",
        "display_order",
    )
    list_filter = (
        "is_active",
        "applies_to_students",
        "applies_to_mentors",
        "applies_to_lead_mentors",
        "applies_to_parents",
        "applies_to_alumni",
    )
    search_fields = ("name", "description")


@admin.register(BackgroundCheck)
class BackgroundCheckAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "check_type",
        "student",
        "adult",
        "cleared",
        "expiration_date",
        "obtained_date",
    )
    list_filter = ("check_type", "cleared")
    search_fields = (
        "student__preferred_first_name",
        "student__last_name",
        "adult__legal_first_name",
        "adult__last_name",
    )


@admin.register(RolePermission)
class RolePermissionAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("organization", "role", "section", "can_read", "can_write")
    list_filter = ("organization", "role", "section")
    list_editable = ("can_read", "can_write")


@admin.register(Program)
class ProgramAdmin(
    OrganizationFixedOnChangeAdminMixin, SuperuserOnlyAdminMixin, admin.ModelAdmin
):
    form = ProgramAdminForm
    list_display = (
        "name",
        "year_display",
        "start_date",
        "end_date",
        "cost",
        "active",
        "updated_at",
    )
    search_fields = ("name",)
    list_filter = ("active", "start_date", "end_date")
    filter_horizontal = ("features",)
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "organization",
                    "name",
                    "description",
                    "active",
                    "start_date",
                    "end_date",
                    "applications_open",
                    "applications_close",
                    "grade_range_start",
                    "grade_range_end",
                    "cost",
                )
            },
        ),
        (
            "Features",
            {
                "fields": ("features",),
                "description": "Enable optional capabilities for this program.",
            },
        ),
        ("System", {"fields": ("created_at", "updated_at")}),
    )
    readonly_fields = ("created_at", "updated_at")


@admin.register(Fee)
class FeeAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "program",
        "name",
        "amount",
        "effective_date",
        "due_date",
        "updated_at",
    )
    list_filter = ("program", "effective_date", "due_date")
    search_fields = ("name", "program__name")


@admin.register(Payment)
class PaymentAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "student",
        "program",
        "amount",
        "paid_on",
        "paid_via",
        "check_number",
        "created_at",
    )
    list_filter = ("program", "paid_on", "paid_via")
    search_fields = (
        "student__preferred_first_name",
        "student__last_name",
        "program__name",
    )
    autocomplete_fields = ("student", "program")


class EnrollmentInline(SuperuserOnlyAdminMixin, admin.TabularInline):
    model = Enrollment
    extra = 1
    fields = (
        "program",
        "team",
        "groups",
        "active",
        "first_has_account",
        "first_attached_to_parent_account",
        "first_signed_cr",
        "first_registered_teams",
    )


class StudentDocumentInline(SuperuserOnlyAdminMixin, admin.TabularInline):
    model = StudentDocument
    extra = 0
    readonly_fields = ("uploaded_at",)


class AdultStudentRelationshipInline(SuperuserOnlyAdminMixin, admin.TabularInline):
    model = AdultStudentRelationship
    extra = 1
    autocomplete_fields = ("student",)


class BackgroundCheckInline(SuperuserOnlyAdminMixin, admin.TabularInline):
    model = BackgroundCheck
    extra = 1
    fields = ("check_type", "cleared", "obtained_date")


@admin.register(School)
class SchoolAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("name", "district", "street_address", "city", "state", "zip_code")
    search_fields = (
        "name",
        "district__name",
        "street_address",
        "city",
        "state",
        "zip_code",
    )


@admin.register(NCESSchool)
class NCESSchoolAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("name", "city", "state", "school_type", "catalog_id")
    list_filter = ("school_type", "state")
    search_fields = ("name", "city", "state", "catalog_id", "ncessch", "ppin")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SchoolDistrict)
class SchoolDistrictAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)


@admin.register(Student)
class StudentAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    form = AdminStudentForm
    autocomplete_fields = ("nces_school",)
    list_display = (
        "preferred_first_name",
        "legal_first_name",
        "last_name",
        "pronouns",
        "graduation_year",
        "org_account_id",
        "on_discord",
        "graduated",
        "updated_at",
    )
    list_filter = ("graduated", "on_discord", "seen_once", "graduation_year")
    search_fields = (
        "preferred_first_name",
        "legal_first_name",
        "last_name",
        "pronouns",
        "user__username",
        "user__email",
        "personal_email",
        "org_account_id",
        "org_email",
        "discord_handle",
        "school__name",
        "city",
        "state",
    )
    readonly_fields = ("created_at", "updated_at")
    fieldsets = (
        (
            "Identity",
            {
                "fields": (
                    "preferred_first_name",
                    "legal_first_name",
                    "last_name",
                    "pronouns",
                    "date_of_birth",
                )
            },
        ),
        (
            "Contact",
            {
                "fields": (
                    "address",
                    "city",
                    "state",
                    "zip_code",
                    "phone_number",
                    "phone_type",
                    "can_receive_texts",
                    "personal_email",
                )
            },
        ),
        (
            "Organization Account",
            {
                "fields": (
                    "org_account_id",
                    "org_email",
                    "org_email_expiration",
                    "org_email_sponsor",
                )
            },
        ),
        (
            "School",
            {
                "fields": (
                    "school",
                    "nces_school",
                    "school_name_other",
                    "is_homeschooled",
                    "graduation_year",
                )
            },
        ),
        (
            "Experience",
            {
                "fields": (
                    "interest_reason",
                    "hoped_gains",
                    "prior_robotics_experience",
                    "referral_source",
                )
            },
        ),
        (
            "Other",
            {
                "fields": (
                    "race_ethnicities",
                    "tshirt_size",
                    "seen_once",
                    "on_discord",
                    "discord_handle",
                )
            },
        ),
        (
            "System",
            {
                "fields": (
                    "graduated",
                    "created_at",
                    "updated_at",
                    "user",
                )
            },
        ),
    )
    inlines = [EnrollmentInline, StudentDocumentInline, BackgroundCheckInline]

    actions = ["convert_to_alumni", "remove_alumni_flag"]

    def convert_to_alumni(self, request, queryset):
        """Create or update Adult records flagged as alumni for selected students.

        Marks the students as graduated and inactive.
        """
        from .utils import convert_student_to_alumni

        created = 0
        existed = 0
        marked_graduated = 0
        for student in queryset:
            _adult, was_created, was_marked = convert_student_to_alumni(student)
            if was_created:
                created += 1
            else:
                existed += 1
            if was_marked:
                marked_graduated += 1

        self.message_user(
            request,
            f"Adults created as Alumni: {created}, existing/updated: {existed}. "
            f"Selected students marked as graduated/inactive: {marked_graduated}.",
        )

    convert_to_alumni.short_description = (
        "Convert to Alumni (mark/create Adult and mark students graduated/inactive)"
    )

    def remove_alumni_flag(self, request, queryset):
        """Unset the is_alumni flag on matching Adult records for selected students (undo)."""
        from .utils import find_matching_alumni_adult

        unset = 0
        for student in queryset:
            adult = find_matching_alumni_adult(student)
            if adult and adult.is_alumni:
                adult.is_alumni = False
                adult.save(update_fields=["is_alumni", "updated_at"])
                unset += 1
        self.message_user(request, f"Adults unmarked as alumni: {unset}.")

    remove_alumni_flag.short_description = "Unmark matching Adults as Alumni (undo)"


@admin.register(Adult)
class ParentAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    form = AdultForm
    list_display = (
        "legal_first_name",
        "preferred_first_name",
        "last_name",
        "is_parent",
        "is_mentor",
        "is_alumni",
        "student_record",
        "personal_email",
        "phone_number",
        "phone_type",
        "email_updates",
    )
    list_filter = (
        "email_updates",
        "is_parent",
        "is_mentor",
        "is_alumni",
        "login_enabled",
        "mentor_active",
    )
    search_fields = (
        "legal_first_name",
        "preferred_first_name",
        "last_name",
        "personal_email",
        "org_email",
        "org_account_id",
        "phone_number",
    )
    inlines = [AdultStudentRelationshipInline, BackgroundCheckInline]
    fieldsets = (
        (
            "Name",
            {
                "fields": (
                    "legal_first_name",
                    "preferred_first_name",
                    "last_name",
                    "pronouns",
                )
            },
        ),
        (
            "Contact",
            {
                "fields": (
                    "personal_email",
                    "address",
                    "city",
                    "state",
                    "zip_code",
                    "phone_number",
                    "phone_type",
                    "can_receive_texts",
                    "email_updates",
                )
            },
        ),
        (
            "Roles",
            {
                "fields": (
                    "is_parent",
                    "is_mentor",
                    "is_alumni",
                    "login_enabled",
                    "mentor_active",
                )
            },
        ),
        (
            "Mentor Details",
            {
                "classes": ("collapse",),
                "fields": (
                    "start_year",
                    "photo",
                    "emergency_contact_name",
                    "emergency_contact_phone",
                ),
            },
        ),
        (
            "Access & Platforms",
            {
                "classes": ("collapse",),
                "fields": (
                    "on_discord",
                    "discord_username",
                    "has_cmu_id_card",
                    "has_cmu_building_access",
                    "has_google_team_drive_access",
                    "has_google_mentor_drive_access",
                    "has_google_admin_drive_access",
                    "on_first_website",
                    "signed_first_consent_form",
                    "on_canvas",
                    "has_zoom_account",
                    "in_onshape_classroom",
                    "on_canva",
                    "on_google_mentor_group",
                    "on_google_field_crew_group",
                ),
            },
        ),
        (
            "Organization Account (Mentors/Staff)",
            {
                "classes": ("collapse",),
                "fields": (
                    "org_account_id",
                    "org_email",
                    "org_email_expiration",
                    "org_email_sponsor",
                ),
            },
        ),
        (
            "Alumni Details",
            {
                "classes": ("collapse",),
                "fields": (
                    "college",
                    "field_of_study",
                    "employer",
                    "job_title",
                    "ok_to_contact",
                ),
            },
        ),
        (
            "Notes",
            {
                "fields": ("notes",),
            },
        ),
    )


@admin.register(SlidingScale)
class SlidingScaleAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "student",
        "percent",
        "status",
        "date",
        "expiration_date",
        "updated_at",
    )
    list_filter = ("status",)
    search_fields = ("student__preferred_first_name", "student__last_name")
    autocomplete_fields = ("student", "applied_by")


@admin.register(SlidingScaleSettings)
class SlidingScaleSettingsAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "base_amount",
        "additional_member_amount",
        "low_multiplier",
        "high_multiplier",
        "updated_at",
    )


# StudentApplication admin removed; replaced by the `applications` app.


@admin.register(MentorAgreement)
class MentorAgreementAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "slug",
        "version",
        "title",
        "effective_date",
        "is_active",
        "created_at",
    )
    list_filter = ("is_active", "slug")
    search_fields = ("title", "slug")
    readonly_fields = ("created_at", "updated_at")


@admin.register(MentorAgreementAcceptance)
class MentorAgreementAcceptanceAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("adult", "agreement", "accepted_at", "ip_address")
    list_filter = ("agreement",)
    search_fields = ("adult__legal_first_name", "adult__last_name")
    autocomplete_fields = ("adult", "agreement")
    readonly_fields = ("accepted_at",)


@admin.register(MentorAgreementSubmission)
class MentorAgreementSubmissionAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("adult", "agreement", "uploaded_at")
    list_filter = ("agreement",)
    search_fields = ("adult__legal_first_name", "adult__last_name")
    autocomplete_fields = ("adult", "agreement")
    readonly_fields = ("uploaded_at",)


@admin.register(EmailDeliveryEvent)
class EmailDeliveryEventAdmin(admin.ModelAdmin):
    list_display = (
        "recipient_email",
        "event_type",
        "bounce_type",
        "student",
        "adult",
        "resolved",
        "created_at",
    )
    list_filter = ("event_type", "bounce_type", "resolved", "created_at")
    search_fields = (
        "recipient_email",
        "message_id",
        "reason",
        "student__preferred_first_name",
        "student__legal_first_name",
        "student__last_name",
        "adult__preferred_first_name",
        "adult__legal_first_name",
        "adult__last_name",
    )
    autocomplete_fields = ("student", "adult", "resolved_by")
    readonly_fields = ("created_at",)

    def _platform_superuser_request(self, request):
        if not (
            request.user.is_authenticated
            and request.user.is_active
            and request.user.is_superuser
        ):
            return False
        from organizations.platform_views import SuperuserRequiredMixin

        return not SuperuserRequiredMixin.is_tenant_request(request)

    def get_queryset(self, request):
        return super().get_queryset(request).verified()

    def has_module_permission(self, request):
        return self._platform_superuser_request(request)

    def has_view_permission(self, request, obj=None):
        return self._platform_superuser_request(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
