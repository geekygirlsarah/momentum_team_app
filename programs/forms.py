import datetime
from decimal import Decimal
from zoneinfo import available_timezones

from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.db.models import Value
from django.db.models.functions import Coalesce, Lower, NullIf

from organizations.forms import (
    OrganizationFormMixin,
    limit_choices_to_organization,
)
from organizations.utils import validate_iana_timezone
from programs.utils import (
    GroupedProgramChoiceField,
    active_students,
    active_students_in_program,
    format_grade,
    get_academic_year_ending,
)
from programs.utils.email_coordination import claim_profile_instance_emails
from programs.utils.profile_rate_limit import (
    PROFILE_RATE_LIMIT_COUNT_CHOICES,
    PROFILE_RATE_LIMIT_WINDOW_CHOICES,
)

from .models import (
    Adult,
    BackgroundCheck,
    BackgroundCheckType,
    Fee,
    FeeAssignment,
    Group,
    MentorOnboardingStep,
    Payment,
    Program,
    School,
    SchoolDistrict,
    SlidingScale,
    Student,
    Team,
)
from .widgets import DualListboxWidget


class StudentForm(forms.ModelForm):
    clear_legacy_school_on_selection = True

    # Expose reverse M2M to Adults so edits on Student reflect on Adult.students
    parents = forms.ModelMultipleChoiceField(
        queryset=Adult.objects.none(),
        required=False,
        help_text="Select the parents/guardians for this student.",
        widget=DualListboxWidget(
            available_label="Available Parents",
            selected_label="Selected Parents",
        ),
    )
    # Primary/secondary contacts are now relationship-row pointers on the
    # model; expose them as Adult pickers for backwards compatibility. The
    # model's property setters keep the through row and pointer in sync.
    primary_contact = forms.ModelChoiceField(
        queryset=Adult.objects.none(),
        required=False,
        label="Primary contact",
        help_text="Primary parent/guardian, e.g. the one to contact first.",
    )
    secondary_contact = forms.ModelChoiceField(
        queryset=Adult.objects.none(),
        required=False,
        label="Secondary contact",
        help_text="Secondary parent/guardian.",
    )
    # Non-model field used to pick K–12 and auto-calc graduation year
    GRADE_CHOICES = [(0, "K")] + [(i, str(i)) for i in range(1, 13)]
    grade_selector = forms.ChoiceField(
        choices=[("", "—")] + [(str(v), label) for v, label in GRADE_CHOICES],
        required=False,
        label="Grade (K–12)",
    )

    class Meta:
        model = Student
        # Include all model fields except system-managed ones, M2M-through,
        # and the relationship-row pointers (rendered as Adult pickers above).
        fields = "__all__"
        exclude = [
            "programs",
            "created_at",
            "updated_at",
            "primary_contact_relationship",
            "secondary_contact_relationship",
            # Legacy org-owned school link; kept during NCES transition.
            "school",
            # Multi-tenant org scoping is system-managed for now (the portal
            # hardcodes the single organization), not a mentor-editable field.
            "organization",
        ]
        widgets = {
            "date_of_birth": forms.DateInput(attrs={"type": "date"}),
            "org_email_expiration": forms.DateInput(attrs={"type": "date"}),
            # Render as clear, clickable checkboxes (fixes empty button appearance)
            "race_ethnicities": forms.CheckboxSelectMultiple(),
            "directory_consent": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            ),
        }
        labels = {
            "nces_school": "School (national database)",
            "school_name_other": "School name (if not listed)",
        }
        help_texts = {
            "nces_school": "Search the national school database and select your school.",
            "school_name_other": "Use only when the school is not in the catalog.",
        }

    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user", None)
        include_user = kwargs.pop("include_user", False)
        organization = kwargs.pop("organization", None)
        super().__init__(*args, **kwargs)

        # Protect parents and primary/secondary contacts from being edited/removed
        # by non-Lead Mentors/Admins (e.g., Students editing own profile).
        # Only apply protection if user is explicitly provided (e.g. from portal views).
        if user is not None:
            from .permission_views import (
                can_user_read,
                can_user_write,
                user_is_lead_mentor,
            )

            is_privileged = user_is_lead_mentor(user, org=organization)
            if not is_privileged:
                for field in ["parents", "primary_contact", "secondary_contact"]:
                    if field in self.fields:
                        del self.fields[field]
            if not can_user_read(
                user, "school", org=organization
            ) or not can_user_write(user, "school", self.instance, org=organization):
                self.fields["is_homeschooled"].disabled = True

        # The 'user' field is a system-managed account link. The portal never
        # renders it, so leaving the field on the form makes a privileged
        # editor's save bind the missing value to None and silently NULL-out
        # the link on every save. Strip it for every portal request; only
        # callers that explicitly opt in (Django admin via AdminStudentForm)
        # keep it.
        if not include_user and "user" in self.fields:
            del self.fields["user"]

        # Ensure sorted dropdowns for adult-related fields; limit to Adults marked as parents
        qs_adults = Adult.objects.none()
        if organization is not None:
            qs_adults = Adult.objects.for_organization(organization).filter(
                is_parent=True
            )
        qs_adults = qs_adults.order_by(
            Lower(
                Coalesce(NullIf("preferred_first_name", Value("")), "legal_first_name")
            ),
            Lower("last_name"),
        )
        # Parents (multi-select used for custom picker)
        if "parents" in self.fields:
            self.fields["parents"].queryset = qs_adults
        # Primary/Secondary contact fields (FKs)
        if "primary_contact" in self.fields:
            self.fields["primary_contact"].queryset = qs_adults
        if "secondary_contact" in self.fields:
            self.fields["secondary_contact"].queryset = qs_adults

        # Sort Org Email / Andrew ID sponsor by first name (Preferred, then legal if no preferred),
        # and limit to Mentors only.
        if "org_email_sponsor" in self.fields:
            sponsor_qs = Adult.objects.none()
            if organization is not None:
                sponsor_qs = Adult.objects.for_organization(organization).filter(
                    is_mentor=True
                )
            self.fields["org_email_sponsor"].queryset = sponsor_qs.order_by(
                Lower(
                    Coalesce(
                        NullIf("preferred_first_name", Value("")), "legal_first_name"
                    )
                ),
                Lower("last_name"),
            )
        elif "andrew_id_sponsor" in self.fields:
            sponsor_qs = Adult.objects.none()
            if organization is not None:
                sponsor_qs = Adult.objects.for_organization(organization).filter(
                    is_mentor=True
                )
            self.fields["andrew_id_sponsor"].queryset = sponsor_qs.order_by(
                Lower(
                    Coalesce(
                        NullIf("preferred_first_name", Value("")), "legal_first_name"
                    )
                ),
                Lower("last_name"),
            )

        # When editing, pre-populate parents from the reverse relation
        instance = getattr(self, "instance", None)
        if instance and instance.pk and "parents" in self.fields:
            # Start with existing adults
            initial_set = set(instance.adults.all())
            # ALSO include primary/secondary in the initial parents
            if instance.primary_contact:
                initial_set.add(instance.primary_contact)
            if instance.secondary_contact:
                initial_set.add(instance.secondary_contact)
            self.fields["parents"].initial = list(initial_set)
        # Initialize grade_selector from graduation_year if available
        gy = self.instance.graduation_year if instance else None
        if gy:
            # infer grade from graduation year based on current academic year
            today = datetime.date.today()
            end_year = today.year + (1 if today.month >= 7 else 0)
            # years remaining from current school year end to graduation
            years_remaining = gy - end_year
            # Map back to grade: 12 - years_remaining; for K we consider 13 remaining
            if years_remaining == 13:
                grade_str = "0"
            else:
                grade = 12 - years_remaining
                if 0 <= grade <= 12:
                    grade_str = str(grade)
                else:
                    grade_str = ""
            if grade_str:
                self.fields["grade_selector"].initial = grade_str
        # Add help text to graduation_year
        if "graduation_year" in self.fields:
            self.fields["graduation_year"].help_text = (
                "Auto-calculated from Grade, but you may override if needed."
            )

        # NCES school selector: bounded list (selected value only) + search endpoint.
        if "nces_school" in self.fields:
            from .models import NCESSchool

            selected = None
            if self.is_bound:
                selected = (self.data.get(self.add_prefix("nces_school")) or "").strip()
            elif getattr(self.instance, "nces_school_id", None):
                selected = self.instance.nces_school_id
            elif self.initial.get("nces_school"):
                selected = str(self.initial.get("nces_school")).strip()
            qs = NCESSchool.objects.none()
            if selected:
                qs = NCESSchool.objects.filter(pk=selected)
            self.fields["nces_school"].queryset = qs.order_by("name", "state", "city")
            self.fields["nces_school"].widget.attrs.setdefault("class", "form-select")
            self.fields["nces_school"].widget.attrs.setdefault(
                "data-nces-school-search", "1"
            )
            self.fields["nces_school"].required = False
        if "school_name_other" in self.fields:
            self.fields["school_name_other"].required = False
        if "school_name_other" in self.fields:
            self.fields["school_name_other"].widget.attrs.setdefault(
                "class", "form-control"
            )
            self.fields["school_name_other"].widget.attrs.setdefault(
                "placeholder", "Type school name if not listed"
            )

    def clean(self):
        cleaned = super().clean()
        p = cleaned.get("primary_contact")
        s = cleaned.get("secondary_contact")
        if p and s and p == s:
            self.add_error(
                "secondary_contact",
                "Secondary contact must be different from Primary contact.",
            )

        # School fields: NCES catalog selection takes precedence; free text is
        # only for schools not in the catalog. Never create org-owned School rows.
        nces_school = cleaned.get("nces_school")
        other = (cleaned.get("school_name_other") or "").strip()
        homeschooled = cleaned.get("is_homeschooled")
        if nces_school and other:
            self.add_error(
                "school_name_other",
                "Clear the unlisted school name when a school from the national database is selected.",
            )
        if homeschooled and (nces_school or other):
            self.add_error(
                "school_name_other",
                "Clear the school selection and name when homeschooled is selected.",
            )
        cleaned["school_name_other"] = "" if nces_school else (other or None)
        return cleaned

    def _clean_fields(self):
        # The 'user' field is a system-managed account link with no model
        # default. Django constructs the instance at validation time
        # (_post_clean -> construct_instance) and writes cleaned_data['user']
        # for any bound field, so an unsubmitted select silently NULLs the
        # link. Drop the value here, before construction, whenever the field
        # exists but the submitted data omitted it. A deliberately submitted
        # empty value is still honoured as an explicit unlink.
        super()._clean_fields()
        user_field = self.fields.get("user")
        if (
            user_field is not None
            and hasattr(self, "cleaned_data")
            and "user" in self.cleaned_data
            and user_field.widget.value_omitted_from_data(
                self.data, self.files, self.add_prefix("user")
            )
        ):
            self.cleaned_data.pop("user", None)

    def save(self, commit=True):
        # Compute graduation_year from grade_selector when provided
        grade_val = (
            self.cleaned_data.get("grade_selector")
            if hasattr(self, "cleaned_data")
            else None
        )
        if grade_val not in (None, "", "None"):
            try:
                g = int(grade_val)

                self.instance.graduation_year = get_academic_year_ending() + (12 - g)
            except (ValueError, TypeError):
                pass
        # Save base fields first
        instance = super().save(commit=False)
        # Wire primary/secondary contacts (declared form fields, not model
        # fields) onto the instance; the model setters keep the through row
        # and relationship pointer in sync.
        if hasattr(self, "cleaned_data"):
            if "primary_contact" in self.fields:
                instance.primary_contact = self.cleaned_data.get("primary_contact")
            if "secondary_contact" in self.fields:
                instance.secondary_contact = self.cleaned_data.get("secondary_contact")
            if self.clear_legacy_school_on_selection and (
                self.cleaned_data.get("nces_school")
                or self.cleaned_data.get("school_name_other")
                or self.cleaned_data.get("is_homeschooled")
            ):
                instance.school = None
        # Coordinate with other profile-email writers (the application
        # wizard, imports, alumni conversion, merges) before writing, so a
        # concurrent writer for the same organization/email can't interleave
        # with this save. Pure serialization: it does not change which
        # emails are accepted, only when a conflicting write may proceed.
        using = instance._state.db or "default"
        with transaction.atomic(using=using):
            claim_profile_instance_emails(instance, using=using)
            if commit:
                instance.save()
            # After instance exists, sync the reverse M2M to Parents ensuring Primary/Secondary are included
            if hasattr(self, "cleaned_data") and "parents" in self.cleaned_data:
                selected = set(self.cleaned_data.get("parents", []))
                for p in (instance.primary_contact, instance.secondary_contact):
                    if p:
                        selected.add(p)
                # Ensure instance has a PK in case commit=False was used
                if not instance.pk:
                    instance.save()
                instance.adults.set(selected)
        # Return the instance
        return instance


class AdminStudentForm(StudentForm):
    """Admin form with explicit control of account and legacy school links."""

    # These pickers are not rendered in admin and must not clear relationships.
    parents = None
    primary_contact = None
    secondary_contact = None
    clear_legacy_school_on_selection = False

    class Meta(StudentForm.Meta):
        exclude = [field for field in StudentForm.Meta.exclude if field != "school"]
        labels = {**StudentForm.Meta.labels, "school": "Legacy school"}
        help_texts = {
            **StudentForm.Meta.help_texts,
            "school": (
                "For reconciliation, clear both the national database school selection and the "
                "unlisted school name."
            ),
        }

    def __init__(self, *args, **kwargs):
        kwargs.pop("user", None)
        kwargs.setdefault("include_user", True)
        super().__init__(*args, **kwargs)
        if "school" in self.fields:
            organization = (
                self.instance.organization
                if self.instance.pk and self.instance.organization_id
                else None
            )
            self.fields["school"].queryset = (
                School.objects.for_organization(organization)
                if organization
                else School.objects.none()
            )

    def _clean_fields(self):
        super()._clean_fields()
        for name in ("school", "nces_school", "school_name_other"):
            field = self.fields.get(name)
            if field and field.widget.value_omitted_from_data(
                self.data, self.files, self.add_prefix(name)
            ):
                self.cleaned_data[name] = getattr(self.instance, name)


class AddExistingStudentToProgramForm(forms.Form):
    student = forms.ModelChoiceField(
        queryset=Student.objects.all(),
        required=True,
        label="Select student to add",
    )

    def __init__(self, *args, program: Program, **kwargs):
        super().__init__(*args, **kwargs)
        # Exclude students already enrolled in this program, and keep inactive
        # (graduated) students out of the dropdown.
        # Also sort by first name (coalescing legal name) then last name
        self.fields["student"].queryset = (
            active_students(program.organization)
            .exclude(id__in=program.students.values_list("id", flat=True))
            .order_by(
                Lower(
                    Coalesce(
                        NullIf("preferred_first_name", Value("")), "legal_first_name"
                    )
                ),
                Lower("last_name"),
            )
        )


class QuickCreateStudentForm(forms.ModelForm):
    class Meta:
        model = Student
        fields = ["preferred_first_name", "last_name"]


class AdultForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        user = kwargs.pop("user", None)
        organization = kwargs.pop("organization", None)
        super().__init__(*args, **kwargs)

        # Protect role flags, active status, and students list from non-Lead Mentors/Admins
        # Only apply protection if user is explicitly provided (e.g. from portal views)
        if user is not None:
            from .permission_views import user_is_lead_mentor

            is_privileged = user_is_lead_mentor(user, org=organization)

            if not is_privileged:
                protected_fields = [
                    "is_parent",
                    "is_mentor",
                    "is_alumni",
                    "login_enabled",
                    "mentor_active",
                    "students",
                ]
                for field in protected_fields:
                    if field in self.fields:
                        del self.fields[field]

        # Sort students by first name (Preferred, then legal if no preferred),
        # and exclude inactive (graduated) students.
        if "students" in self.fields:
            students = Student.objects.none()
            if organization is not None:
                students = Student.objects.for_organization(organization).filter(
                    graduated=False
                )
            self.fields["students"].queryset = students.order_by(
                Lower(
                    Coalesce(
                        NullIf("preferred_first_name", Value("")), "legal_first_name"
                    )
                ),
                Lower("last_name"),
            )

        # Sort Org Email / Andrew ID sponsor by first name (Preferred, then legal if no preferred),
        # and limit to Mentors only.
        if "org_email_sponsor" in self.fields:
            sponsors = Adult.objects.none()
            if organization is not None:
                sponsors = Adult.objects.for_organization(organization).filter(
                    is_mentor=True
                )
            self.fields["org_email_sponsor"].queryset = sponsors.order_by(
                Lower(
                    Coalesce(
                        NullIf("preferred_first_name", Value("")), "legal_first_name"
                    )
                ),
                Lower("last_name"),
            )
        elif "andrew_id_sponsor" in self.fields:
            sponsors = Adult.objects.none()
            if organization is not None:
                sponsors = Adult.objects.for_organization(organization).filter(
                    is_mentor=True
                )
            self.fields["andrew_id_sponsor"].queryset = sponsors.order_by(
                Lower(
                    Coalesce(
                        NullIf("preferred_first_name", Value("")), "legal_first_name"
                    )
                ),
                Lower("last_name"),
            )

    def validate_unique(self):
        # personal_email is intentionally non-unique (two adults may share one
        # email, e.g. a mother and father). Skip the email uniqueness check.
        exclude = self._get_validation_exclusions()
        exclude.add("personal_email")
        try:
            self.instance.validate_unique(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)

    def save(self, commit=True):
        # Coordinate with other profile-email writers (the application
        # wizard, imports, alumni conversion, merges) before writing, so a
        # concurrent writer for the same organization/email can't interleave
        # with this save. Pure serialization: it does not change which
        # emails are accepted, only when a conflicting write may proceed.
        instance = super().save(commit=False)
        using = instance._state.db or "default"
        with transaction.atomic(using=using):
            claim_profile_instance_emails(instance, using=using)
            if commit:
                instance.save()
                self.save_m2m()
        return instance

    class Meta:
        model = Adult
        fields = [
            "legal_first_name",
            "preferred_first_name",
            "last_name",
            "pronouns",
            "personal_email",
            "phone_number",
            "phone_type",
            "can_receive_texts",
            "address",
            "city",
            "state",
            "zip_code",
            "email_updates",
            "is_parent",
            "is_mentor",
            "is_alumni",
            "students",
            "login_enabled",
            "mentor_active",
            # Mentor-specific
            "start_year",
            "photo",
            "emergency_contact_name",
            "emergency_contact_phone",
            "on_discord",
            "discord_username",
            "has_cmu_id_card",
            "has_cmu_building_access",
            # Organization / Institutional account
            "org_account_id",
            "org_email",
            "org_email_expiration",
            "org_email_sponsor",
            # Alumni-specific
            "college",
            "field_of_study",
            "employer",
            "job_title",
            "ok_to_contact",
            "notes",
        ]
        widgets = {
            "org_email_expiration": forms.DateInput(attrs={"type": "date"}),
            "students": DualListboxWidget(
                available_label="Available Students",
                selected_label="Selected Students",
            ),
        }


class PaymentForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = [
            "student",
            "amount",
            "paid_on",
            "paid_via",
            "check_number",
            "camp_hours",
            "notes",
        ]
        widgets = {
            "paid_on": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, program: Program, **kwargs):
        super().__init__(*args, **kwargs)
        # Restrict student choices to those actively enrolled in this program
        # (excludes inactive enrollments and graduated students)
        qs = active_students_in_program(program, organization=program.organization)
        if self.instance and self.instance.pk and self.instance.student_id:
            student_ids = list(qs.values_list("pk", flat=True))
            if self.instance.student_id not in student_ids:
                student_ids.append(self.instance.student_id)
            qs = Student.objects.for_organization(program.organization).filter(
                pk__in=student_ids
            )
        self.fields["student"].queryset = qs.order_by(
            Lower(
                Coalesce(NullIf("preferred_first_name", Value("")), "legal_first_name")
            ),
            Lower("last_name"),
        )
        # Store program for use in the view when saving
        self._program = program


class SlidingScaleForm(forms.ModelForm):
    class Meta:
        model = SlidingScale
        fields = [
            "student",
            "family_size",
            "adjusted_gross_income",
            "percent",
            "date",
            "expiration_date",
            "notes",
        ]
        labels = {
            "family_size": "Household Size",
            "adjusted_gross_income": "Adjusted Gross Income (AGI)",
            "percent": "Discount percent",
            "date": "Effective date",
            "expiration_date": "Expiration date",
        }
        help_texts = {
            "family_size": "Total number of people in the student's household.",
            "adjusted_gross_income": "The household's adjusted gross income (AGI), as reported on their most recent tax return.",
            "percent": "Enter a value between 0 and 100. This percent will discount applicable fees across all of the student's programs.",
            "date": "Only fees on or after this date will be discounted. Leave blank to apply to all fees.",
            "expiration_date": "The discount stops applying after this date. Leave blank for no expiration.",
        }
        widgets = {
            "family_size": forms.NumberInput(attrs={"min": "1"}),
            "adjusted_gross_income": forms.NumberInput(
                attrs={"step": "0.01", "min": "0"}
            ),
            "date": forms.DateInput(attrs={"type": "date"}),
            "expiration_date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, program=None, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Restrict to students in the program when reached from a specific
        # program's page; otherwise list all students (the sliding scale
        # itself applies across all of the student's programs). Inactive
        # (graduated) students are always excluded.
        if organization is None:
            students = Student.objects.none()
        elif program is not None and program.organization_id == organization.pk:
            students = active_students_in_program(program, organization=organization)
        elif program is not None:
            students = Student.objects.none()
        else:
            students = active_students(organization=organization)
        self.fields["student"].queryset = students.order_by(
            Lower(
                Coalesce(NullIf("preferred_first_name", Value("")), "legal_first_name")
            ),
            Lower("last_name"),
        )

    def clean_percent(self):
        p = self.cleaned_data.get("percent")
        if p is None:
            return p
        if p < 0 or p > 100:
            raise forms.ValidationError("Percent must be between 0 and 100.")
        return p


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    """A FileField that accepts multiple files, following Django's documented
    pattern for multi-file uploads (single ClearableFileInput doesn't support
    the `multiple` HTML attribute)."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput())
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        single_file_clean = super().clean
        if isinstance(data, (list, tuple)):
            return [single_file_clean(d, initial) for d in data]
        return single_file_clean(data, initial)


class SlidingScaleApplicationForm(forms.Form):
    """Parent-facing questionnaire used to apply for the sliding scale."""

    family_size = forms.IntegerField(
        min_value=1,
        label="Household Size",
        help_text="Total number of people in your household.",
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    adjusted_gross_income = forms.DecimalField(
        min_value=Decimal("0"),
        max_digits=10,
        decimal_places=2,
        label="Adjusted Gross Income",
        help_text="Your household's adjusted gross income (AGI), as reported on your most recent tax return.",
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )
    documents = MultipleFileField(
        required=False,
        widget=MultipleFileInput(attrs={"multiple": True, "class": "form-control"}),
        help_text="Upload tax forms or other income documentation. We recommend the first page of the IRS 1040 form but can take other forms. Please block out social security numbers and birthdates. Uploads are kept private and encrypted, and are permanently deleted once your application is processed.",
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "class": "form-control"}),
        label="Additional Notes (optional)",
    )


class SchoolForm(OrganizationFormMixin, forms.ModelForm):
    class Meta:
        model = School
        fields = ["name", "district", "street_address", "city", "state", "zip_code"]


class SchoolDistrictForm(forms.ModelForm):
    class Meta:
        model = SchoolDistrict
        fields = ["name"]


class SchoolMergeForm(OrganizationFormMixin, forms.Form):
    """Merge one school into another.

    ``keep`` is the canonical school that survives. ``source`` is the school
    to fold into ``keep`` and delete. Both are chosen via radio buttons on a
    single table of schools so it's easy to tell which is which.
    """

    keep = forms.ModelChoiceField(
        queryset=School.objects.all(),
        widget=forms.RadioSelect,
    )
    source = forms.ModelChoiceField(
        queryset=School.objects.all(),
        widget=forms.RadioSelect,
    )

    def clean(self):
        cleaned = super().clean()
        keep = cleaned.get("keep")
        source = cleaned.get("source")
        if keep and source and keep.pk == source.pk:
            self.add_error("source", "Choose a different school to merge in.")
        elif keep and source and keep.organization_id != source.organization_id:
            self.add_error("source", "Choose schools from the same organization.")
        return cleaned


class _RecordMergeConfirmationForm(forms.Form):
    """Two-step merge: choosing records shows a preview; confirming merges.

    The preview carries each record's ``profile_revision`` so the merge is
    refused if either record changed after it was reviewed.
    """

    confirmed = forms.BooleanField(required=False)
    keep_revision = forms.IntegerField(
        required=False, min_value=0, widget=forms.HiddenInput
    )
    source_revision = forms.IntegerField(
        required=False, min_value=0, widget=forms.HiddenInput
    )

    def clean(self):
        from programs.utils.merges import MERGE_LOGIN_CONFLICT, MERGE_STALE

        cleaned = super().clean()
        keep = cleaned.get("keep")
        source = cleaned.get("source")
        if keep and source and keep.pk != source.pk:
            if keep.user_id and source.user_id:
                raise forms.ValidationError(MERGE_LOGIN_CONFLICT)
            if cleaned.get("confirmed") and (
                cleaned.get("keep_revision") is None
                or cleaned.get("source_revision") is None
            ):
                raise forms.ValidationError(MERGE_STALE)
        return cleaned

    @property
    def expected_revisions(self):
        return (
            self.cleaned_data["keep_revision"],
            self.cleaned_data["source_revision"],
        )


class ParentMergeForm(_RecordMergeConfirmationForm):
    """Merge two parent/adult records that represent the same person.

    ``keep`` is the surviving parent. ``source`` is the parent to fold into
    ``keep`` and delete. Both are chosen via radio buttons.
    """

    keep = forms.ModelChoiceField(
        queryset=Adult.objects.none(),
        widget=forms.RadioSelect,
    )
    source = forms.ModelChoiceField(
        queryset=Adult.objects.none(),
        widget=forms.RadioSelect,
    )

    def __init__(self, *args, **kwargs):
        organization = kwargs.pop("organization", None)
        super().__init__(*args, **kwargs)
        qs_adults = Adult.objects.none()
        if organization is not None:
            qs_adults = Adult.objects.for_organization(organization).filter(
                is_parent=True
            )
        qs_adults = qs_adults.order_by(
            Lower(
                Coalesce(NullIf("preferred_first_name", Value("")), "legal_first_name")
            ),
            Lower("last_name"),
        )
        self.fields["keep"].queryset = qs_adults
        self.fields["source"].queryset = qs_adults

    def clean(self):
        cleaned = super().clean()
        keep = cleaned.get("keep")
        source = cleaned.get("source")
        if keep and source and keep.pk == source.pk:
            self.add_error("source", "Choose a different parent to merge in.")
        return cleaned


class StudentMergeForm(_RecordMergeConfirmationForm):
    """Merge two student records that represent the same person.

    ``keep`` is the surviving student. ``source`` is the student to fold into
    ``keep`` and delete. Both are chosen via radio buttons.
    """

    keep = forms.ModelChoiceField(
        queryset=Student.objects.none(),
        widget=forms.RadioSelect,
    )
    source = forms.ModelChoiceField(
        queryset=Student.objects.none(),
        widget=forms.RadioSelect,
    )

    def __init__(self, *args, **kwargs):
        organization = kwargs.pop("organization", None)
        super().__init__(*args, **kwargs)
        qs_students = Student.objects.none()
        if organization is not None:
            qs_students = Student.objects.for_organization(organization)
        qs_students = qs_students.order_by(
            Lower(
                Coalesce(NullIf("preferred_first_name", Value("")), "legal_first_name")
            ),
            Lower("last_name"),
        )
        self.fields["keep"].queryset = qs_students
        self.fields["source"].queryset = qs_students

    def clean(self):
        cleaned = super().clean()
        keep = cleaned.get("keep")
        source = cleaned.get("source")
        if keep and source and keep.pk == source.pk:
            self.add_error("source", "Choose a different student to merge in.")
        return cleaned


class ProgramForm(OrganizationFormMixin, forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.organization is None:
            self.fields["features"].queryset = self.fields["features"].queryset.none()

    class Meta:
        model = Program
        fields = [
            "name",
            "description",
            "start_date",
            "end_date",
            "applications_open",
            "applications_close",
            "grade_range_start",
            "grade_range_end",
            "cost",
            "active",
            "features",
        ]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "applications_open": forms.DateInput(attrs={"type": "date"}),
            "applications_close": forms.DateInput(attrs={"type": "date"}),
            "grade_range_start": forms.Select(
                choices=[("", "---")] + [(i, format_grade(i)) for i in range(13)]
            ),
            "grade_range_end": forms.Select(
                choices=[("", "---")] + [(i, format_grade(i)) for i in range(13)]
            ),
            "features": forms.CheckboxSelectMultiple(),
        }


class ProgramEmailForm(forms.Form):
    program = GroupedProgramChoiceField(
        queryset=Program.objects.all(),
        required=False,
        empty_label="--- Select a Program ---",
        widget=forms.Select(attrs={"class": "form-select", "id": "id_program"}),
        help_text="Select the program whose contacts you want to email.",
    )
    recipient_groups = forms.MultipleChoiceField(
        required=False,
        choices=[
            ("students", "Students"),
            ("parents", "Parents/Guardians"),
            ("mentors", "Mentors"),
        ],
        widget=forms.CheckboxSelectMultiple(),
        help_text="Choose one or more groups to email.",
    )
    teams = forms.ModelMultipleChoiceField(
        queryset=Team.objects.all(),
        required=False,
        widget=forms.CheckboxSelectMultiple(),
        help_text="Optionally limit to students on specific teams.",
    )
    groups = forms.ModelMultipleChoiceField(
        queryset=Group.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple(),
        help_text=(
            "No groups selected means no group restriction. When multiple groups "
            "are checked, include students assigned to ANY of them."
        ),
    )
    subject = forms.CharField(max_length=255)
    body = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 12}),
        help_text="Rich text is supported. Paste content or use the editor.",
    )
    test_email = forms.EmailField(
        required=False, help_text="Optional: send only to this address for testing."
    )

    def __init__(self, *args, **kwargs):
        # Allow passing a fixed program via kwarg program or filtering by user
        program = kwargs.pop("program", None)
        user = kwargs.pop("user", None)
        organization = kwargs.pop("organization", None)
        super().__init__(*args, **kwargs)
        programs = (
            Program.objects.for_organization(organization)
            if organization
            else Program.objects.none()
        )

        if user:
            from .permission_views import can_user_read, get_user_role

            role = get_user_role(user, org=organization) if organization else None
            if role == "LeadMentor":
                self.fields["program"].queryset = programs.order_by("-active", "name")
            elif role == "Mentor":
                accessible = [
                    p.pk
                    for p in programs.filter(active=True)
                    if can_user_read(user, "programs", p, org=organization)
                ]
                self.fields["program"].queryset = programs.filter(
                    pk__in=accessible
                ).order_by("name")
            else:
                self.fields["program"].queryset = Program.objects.none()
        else:
            self.fields["program"].queryset = programs.order_by("-active", "name")

        if organization:
            self.fields["teams"].queryset = Team.objects.for_organization(
                organization
            ).order_by("team_type", "number")
        else:
            self.fields["teams"].queryset = Team.objects.none()

        selected_program_id = (
            self.data.get(self.add_prefix("program")) if self.is_bound else None
        ) or (program.pk if program and not self.is_bound else None)
        if organization and selected_program_id:
            try:
                selected_program = (
                    self.fields["program"]
                    .queryset.filter(pk=selected_program_id)
                    .first()
                )
            except (TypeError, ValueError, ValidationError):
                selected_program = None
            if selected_program:
                self.fields["groups"].queryset = Group.objects.for_organization(
                    organization
                ).filter(program=selected_program, program__organization=organization)

        from organizations.utils import get_organization_email_settings
        from programs.utils.notifications import get_messaging_sender_choices

        org_cfg = get_organization_email_settings(organization) if organization else {}
        choices, initial_value = get_messaging_sender_choices(org_cfg)
        self.fields["from_account"] = forms.ChoiceField(
            choices=choices,
            initial=initial_value,
            label="Sender identity",
            help_text="Select the sender identity and reply-to address.",
        )
        if (
            program is not None
            and self.fields["program"].queryset.filter(pk=program.pk).exists()
        ):
            self.fields["program"].initial = program

    def clean(self):
        cleaned = super().clean()
        program = cleaned.get("program")
        test_email = cleaned.get("test_email")
        groups = cleaned.get("recipient_groups")

        if not test_email:
            if not program:
                self.add_error(
                    "program", "Program is required when sending a broadcast."
                )
            if not groups:
                self.add_error(
                    "recipient_groups",
                    "Please select at least one recipient group when sending a broadcast.",
                )
        return cleaned


class StudentBalanceModelChoiceField(forms.ModelChoiceField):
    def __init__(self, *args, **kwargs):
        self.program = kwargs.pop("program", None)
        self.statement_calculator = None
        self.can_view_sliding = True
        super().__init__(*args, **kwargs)

    def label_from_instance(self, student):
        from .utils.balances import (
            InconsistentBalanceStatementError,
            TenantBalanceStatementCalculator,
        )

        program = self.program
        name = f"{student.preferred_first_name or student.legal_first_name} {student.last_name}"
        if program is None:
            return f"{name} (balance unavailable)"
        calculator = self.statement_calculator or TenantBalanceStatementCalculator(
            program.organization, [student], [program]
        )
        try:
            balance = calculator.get_balance_data(
                student, program, can_view_sliding=self.can_view_sliding
            )["balance"]
        except InconsistentBalanceStatementError:
            return f"{name} (balance unavailable)"
        return f"{name} (${balance:,.2f})"


class ProgramEmailBalancesForm(forms.Form):
    program = GroupedProgramChoiceField(
        queryset=Program.objects.none(),
        required=False,
        empty_label="--- Select a Program ---",
    )
    subject = forms.CharField(
        max_length=255, help_text="Subject for the email to each family/student."
    )
    default_message = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 6}),
        help_text="Optional message that will appear above the balance sheet.",
    )
    recipient_filter = forms.ChoiceField(
        choices=[
            ("all", "Send to everyone (in the program)"),
            ("non_zero", "Send to everyone with a non-zero balance"),
            ("positive", "Send to everyone with a positive non-zero balance"),
            ("past_due", "Send to everyone with a past due balance"),
            ("individual", "Send to an individual:"),
        ],
        initial="all",
        label="Recipient Filter",
        widget=forms.Select(attrs={"id": "id_recipient_filter"}),
    )
    student = StudentBalanceModelChoiceField(
        queryset=Student.objects.none(),
        required=False,
        label="Student",
        help_text="Only used if 'Send to an individual' is selected.",
        widget=forms.Select(attrs={"id": "id_student"}),
    )
    test_email = forms.EmailField(
        required=False, help_text="Optional: send a single sample to this address."
    )

    def __init__(self, *args, **kwargs):
        program = kwargs.pop("program", None)
        organization = kwargs.pop("organization", None)
        can_view_sliding = kwargs.pop("can_view_sliding", True)
        super().__init__(*args, **kwargs)
        self.organization = organization
        self.statement_calculator = None
        if organization is not None:
            programs = Program.objects.for_organization(organization)
            if program is not None:
                programs = programs.filter(pk=program.pk)
            self.fields["program"].queryset = programs
        from .utils.balance_email import get_balance_email_settings
        from .utils.notifications import get_messaging_sender_choices

        org_cfg = get_balance_email_settings(organization) if organization else {}
        choices, initial_value = get_messaging_sender_choices(org_cfg)
        self.fields["from_account"] = forms.ChoiceField(
            choices=choices,
            initial=initial_value,
            label="Sender identity",
            help_text="Select the sender identity and reply-to address.",
        )
        if program is not None:
            self.fields["program"].initial = program
            self.fields["program"].widget = forms.HiddenInput()
            self.fields["program"].required = True
        if (
            program is not None
            and organization is not None
            and program.organization_id == organization.pk
        ):
            from .utils.balances import TenantBalanceStatementCalculator

            students = (
                Student.objects.for_organization(organization)
                .filter(
                    enrollment__program=program,
                    enrollment__organization=organization,
                    enrollment__active=True,
                    graduated=False,
                )
                .order_by(
                    Lower(
                        Coalesce(
                            NullIf("preferred_first_name", Value("")),
                            "legal_first_name",
                        )
                    ),
                    Lower("last_name"),
                )
            )
            self.fields["student"].program = program
            self.fields["student"].can_view_sliding = can_view_sliding
            self.fields["student"].queryset = students
            self.statement_calculator = TenantBalanceStatementCalculator(
                organization, list(students), [program]
            )
            self.fields["student"].statement_calculator = self.statement_calculator

    def clean(self):
        cleaned = super().clean()
        if self.organization is None:
            raise forms.ValidationError("Organization context is required.")
        program = cleaned.get("program")
        if self.fields["program"].widget.__class__ is forms.HiddenInput and not program:
            raise forms.ValidationError("Program is required.")
        if (
            cleaned.get("recipient_filter") == "individual"
            and not cleaned.get("student")
            and "student" not in self.errors
        ):
            self.add_error("student", "Select a student for an individual statement.")
        return cleaned


def _save_fee_assignments(fee, students_queryset, selected_students):
    """Reconcile a fee's student assignments against a selection.

    ``students_queryset`` is the set of selectable students (usually active,
    program-enrolled students). Assignments are only added/removed for those
    selectable students; existing assignments to students outside the selection
    set (e.g. graduated/dropped ones) are preserved. An empty selection means
    the fee applies to everyone, so all assignments are cleared.
    """
    organization_id = fee.organization_id
    if not organization_id or fee.program.organization_id != organization_id:
        raise ValidationError("Fee ownership does not match its program.")

    selectable_ids = list(students_queryset.values_list("id", flat=True))
    if any(
        student.organization_id != organization_id or student.pk not in selectable_ids
        for student in selected_students
    ):
        raise ValidationError(
            "Selected students must belong to this program's organization."
        )

    assignments = FeeAssignment.objects.filter(fee=fee)
    if assignments.exclude(
        organization_id=organization_id,
        student__organization_id=organization_id,
    ).exists():
        raise ValidationError("Fee assignments need review before they can be changed.")

    FeeAssignment.objects.filter(
        fee=fee,
        organization_id=organization_id,
        student__organization_id=organization_id,
        student_id__in=selectable_ids,
    ).exclude(student__in=selected_students).delete()
    for student in selected_students:
        FeeAssignment.objects.get_or_create(
            fee=fee,
            student=student,
            defaults={"organization_id": organization_id},
        )
    return fee


class FeeAssignmentEditForm(forms.Form):
    students = forms.ModelMultipleChoiceField(
        queryset=Student.objects.none(),
        required=False,
        help_text="Choose which students this fee applies to. Leave empty to apply to every student in the program.",
        widget=forms.SelectMultiple(attrs={"size": 15}),
    )

    def __init__(self, *args, program: Program, fee: Fee, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.program = program
        self.fee = fee
        self.organization = organization or getattr(program, "organization", None)
        # Limit to actively enrolled students in the program, sorted by display
        # name then last name (case-insensitive; uses legal_first_name as
        # fallback). Inactive (graduated/dropped) students are excluded.
        self.fields["students"].queryset = self._students_queryset()
        # Preselect currently assigned students (if any)
        if self.organization and fee.organization_id == self.organization.pk:
            self.fields["students"].initial = FeeAssignment.objects.filter(
                fee=fee,
                organization=self.organization,
                student__organization=self.organization,
            ).values_list("student_id", flat=True)

    def clean(self):
        cleaned = super().clean()
        if (
            not self.organization
            or self.program.organization_id != self.organization.pk
            or self.fee.organization_id != self.organization.pk
            or self.fee.program_id != self.program.pk
        ):
            raise forms.ValidationError("Organization context is required.")
        if (
            FeeAssignment.objects.filter(fee=self.fee)
            .exclude(
                organization=self.organization,
                student__organization=self.organization,
            )
            .exists()
        ):
            raise forms.ValidationError(
                "Fee assignments need review before they can be changed."
            )
        return cleaned

    def _students_queryset(self):
        if (
            not self.organization
            or self.program.organization_id != self.organization.pk
            or self.fee.organization_id != self.organization.pk
        ):
            return Student.objects.none()
        return (
            active_students_in_program(self.program, organization=self.organization)
            .filter(
                enrollment__organization=self.organization,
                enrollment__program__organization=self.organization,
            )
            .distinct()
            .order_by(
                Lower(
                    Coalesce(
                        NullIf("preferred_first_name", Value("")), "legal_first_name"
                    )
                ),
                Lower("last_name"),
            )
        )

    def save(self):
        selected_students = list(self.cleaned_data.get("students", []))
        return _save_fee_assignments(
            self.fee, self.fields["students"].queryset, selected_students
        )


# ProgramApplySelectForm and StudentApplicationForm removed; the public
# application flow now lives in the `applications` app.


class FeeForm(forms.ModelForm):
    students = forms.ModelMultipleChoiceField(
        queryset=Student.objects.none(),
        required=False,
        label="Applies to",
        help_text="Choose which students this fee applies to. Leave empty to apply to every student in the program.",
        widget=DualListboxWidget(
            available_label="Available Students",
            selected_label="Applying to",
        ),
    )

    class Meta:
        model = Fee
        fields = ["program", "name", "amount", "effective_date", "due_date"]
        widgets = {
            "program": forms.HiddenInput(),
            "effective_date": forms.DateInput(attrs={"type": "date"}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, program: Program = None, **kwargs):
        super().__init__(*args, **kwargs)
        if program is not None:
            self.fields["program"].initial = program
            self.fields["program"].required = True
        program = (
            self.instance.program if self.instance and self.instance.pk else program
        )
        if program is not None:
            self.fields["program"].queryset = Program.objects.for_organization(
                program.organization
            ).filter(pk=program.pk)
            self.fields["students"].queryset = (
                active_students_in_program(program, organization=program.organization)
                .filter(
                    enrollment__organization=program.organization,
                    enrollment__program__organization=program.organization,
                )
                .distinct()
                .order_by(
                    Lower(
                        Coalesce(
                            NullIf("preferred_first_name", Value("")),
                            "legal_first_name",
                        )
                    ),
                    Lower("last_name"),
                )
            )
            if self.instance and self.instance.pk:
                self.fields["students"].initial = FeeAssignment.objects.filter(
                    fee=self.instance,
                    organization=program.organization,
                    student__organization=program.organization,
                ).values_list("student_id", flat=True)

    def clean(self):
        cleaned = super().clean()
        program = cleaned.get("program")
        if self.instance and self.instance.pk and program:
            if (
                FeeAssignment.objects.filter(fee=self.instance)
                .exclude(
                    organization=program.organization,
                    student__organization=program.organization,
                )
                .exists()
            ):
                raise forms.ValidationError(
                    "Fee assignments need review before they can be changed."
                )
        return cleaned

    def _save_m2m(self):
        selected_students = list(self.cleaned_data.get("students", []))
        _save_fee_assignments(
            self.instance, self.fields["students"].queryset, selected_students
        )

    def save(self, commit=True):
        fee = super().save(commit=commit)
        if commit:
            self._save_m2m()
        return fee


class ProgramApplicationQuestionForm(forms.ModelForm):
    class Meta:
        from applications.models import ProgramApplicationQuestion

        model = ProgramApplicationQuestion
        fields = ["text", "is_required", "is_active", "display_order"]
        labels = {
            "text": "Question",
            "is_required": "Required",
            "is_active": "Active",
            "display_order": "Display order",
        }
        widgets = {
            "text": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "is_required": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "display_order": forms.NumberInput(
                attrs={"class": "form-control", "min": 0}
            ),
        }


class ProgramDocumentForm(forms.ModelForm):
    """Form for adding/editing a blank document attached to a Program.

    Used on the Program detail/settings page to let lead mentors manage the
    list of forms approved applicants must download, sign, and re-upload
    (Step 9 of the application wizard).
    """

    class Meta:
        from .models import ProgramDocument as _PD

        model = _PD
        fields = [
            "program",
            "name",
            "description",
            "file",
            "is_required",
            "display_order",
            "is_active",
        ]
        widgets = {
            "program": forms.HiddenInput(),
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "file": forms.ClearableFileInput(attrs={"class": "form-control"}),
            "is_required": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "display_order": forms.NumberInput(
                attrs={"class": "form-control", "min": 0}
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, program: Program = None, **kwargs):
        super().__init__(*args, **kwargs)
        if program is not None:
            self.fields["program"].initial = program
            self.fields["program"].required = True


class MentorOnboardingStepForm(forms.ModelForm):
    class Meta:
        model = MentorOnboardingStep
        fields = [
            "title",
            "description",
            "is_required",
            "mentor_can_complete",
            "is_active",
        ]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "is_required": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "mentor_can_complete": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }


class BackgroundCheckTypeForm(forms.ModelForm):
    """Form for creating / editing a BackgroundCheckType from Portal Settings."""

    MONTH_CHOICES = [
        (1, "January"),
        (2, "February"),
        (3, "March"),
        (4, "April"),
        (5, "May"),
        (6, "June"),
        (7, "July"),
        (8, "August"),
        (9, "September"),
        (10, "October"),
        (11, "November"),
        (12, "December"),
    ]
    DAY_CHOICES = [(d, str(d)) for d in range(1, 32)]

    student_min_age_cutoff_month = forms.TypedChoiceField(
        choices=MONTH_CHOICES,
        coerce=int,
        required=False,
        initial=9,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    student_min_age_cutoff_day = forms.TypedChoiceField(
        choices=DAY_CHOICES,
        coerce=int,
        required=False,
        initial=1,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    class Meta:
        model = BackgroundCheckType
        fields = [
            "name",
            "description",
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
        ]
        widgets = {
            "name": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "e.g. PA State Police Criminal History",
                }
            ),
            "description": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Instructions or details for obtaining this clearance...",
                }
            ),
            "validity_years": forms.NumberInput(
                attrs={"class": "form-control", "min": 0}
            ),
            "student_min_age_by_date": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 0,
                    "placeholder": "e.g. 17",
                }
            ),
            "student_min_age_cutoff_date": forms.DateInput(
                attrs={"type": "date", "class": "form-control"}
            ),
            "student_min_age_during_program": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 0,
                    "placeholder": "e.g. 18",
                }
            ),
            "display_order": forms.NumberInput(
                attrs={"class": "form-control", "min": 0}
            ),
            "applies_to_students": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            ),
            "applies_to_mentors": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            ),
            "applies_to_lead_mentors": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            ),
            "applies_to_parents": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            ),
            "applies_to_alumni": forms.CheckboxInput(
                attrs={"class": "form-check-input"}
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if (
            self.instance
            and self.instance.pk
            and self.instance.student_min_age_cutoff_date
        ):
            self.fields["student_min_age_cutoff_month"].initial = (
                self.instance.student_min_age_cutoff_date.month
            )
            self.fields["student_min_age_cutoff_day"].initial = (
                self.instance.student_min_age_cutoff_date.day
            )

    def clean(self):
        cleaned_data = super().clean()
        min_age_by_date = cleaned_data.get("student_min_age_by_date")
        if min_age_by_date is not None:
            if not cleaned_data.get("student_min_age_cutoff_date"):
                month = cleaned_data.get("student_min_age_cutoff_month") or 9
                day = cleaned_data.get("student_min_age_cutoff_day") or 1
                try:
                    cleaned_data["student_min_age_cutoff_date"] = datetime.date(
                        2000, int(month), int(day)
                    )
                except (ValueError, TypeError):
                    cleaned_data["student_min_age_cutoff_date"] = datetime.date(
                        2000, 9, 1
                    )
        else:
            cleaned_data["student_min_age_cutoff_date"] = None
        return cleaned_data


class BackgroundChecksForm(forms.Form):
    """Inline editor for a holder's background clearances.

    Presents one row per active clearance type (``cleared_<id>`` checkbox and
    ``obtained_<id>`` date). Saving creates/updates/deletes the matching
    ``BackgroundCheck`` rows for exactly one student or adult.
    """

    def __init__(self, *args, organization=None, holder=None, **kwargs):
        super().__init__(*args, **kwargs)
        org = organization
        if org is None and holder is not None:
            org = getattr(holder, "organization", None)

        self.check_types = list(
            BackgroundCheckType.objects.for_organization(org)
            .filter(is_active=True)
            .order_by("display_order", "name")
        )
        for ct in self.check_types:
            self.fields[f"cleared_{ct.id}"] = forms.BooleanField(
                required=False,
                label="Cleared",
                widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
            )
            self.fields[f"obtained_{ct.id}"] = forms.DateField(
                required=False,
                label="Obtained",
                widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            )

    @property
    def rows(self):
        """Return per-type (label, cleared_field, obtained_field) tuples."""
        return [
            (
                ct.name,
                self[f"cleared_{ct.id}"],
                self[f"obtained_{ct.id}"],
            )
            for ct in self.check_types
        ]

    def _existing_rows(self, student, adult):
        holder = student or adult
        organization = getattr(holder, "organization", None)
        if organization is None:
            return {}
        return {
            bc.check_type_id: bc
            for bc in BackgroundCheck.objects.filter(
                organization=organization,
                check_type__organization=organization,
                student=student if student else None,
                adult=adult if adult else None,
            ).select_related("check_type")
        }

    def initial_from_holder(self, student=None, adult=None):
        """Pre-populate the form from a holder's existing clearances."""
        for check_type_id, check in self._existing_rows(student, adult).items():
            if f"cleared_{check_type_id}" in self.fields:
                self.fields[f"cleared_{check_type_id}"].initial = check.cleared
            if f"obtained_{check_type_id}" in self.fields:
                self.fields[f"obtained_{check_type_id}"].initial = check.obtained_date

    def save(self, student=None, adult=None):
        if bool(student) == bool(adult):
            raise ValueError(
                "A background check form must target exactly one student or adult."
            )
        if not self.is_valid():
            raise ValueError("Cannot save an invalid background check form.")

        existing = self._existing_rows(student, adult)
        cleaned = self.cleaned_data
        holder = student or adult
        org = getattr(holder, "organization", None)

        for ct in self.check_types:
            cleared = cleaned.get(f"cleared_{ct.id}")
            obtained = cleaned.get(f"obtained_{ct.id}")
            row = existing.get(ct.id)
            if not cleared:
                if row is not None:
                    row.delete()
                continue
            if row is None:
                row = BackgroundCheck(
                    student=student if student else None,
                    adult=adult if adult else None,
                    check_type=ct,
                    organization=org,
                )
            row.cleared = True
            row.obtained_date = obtained
            if org and not row.organization_id:
                row.organization = org
            row.save()


class MentorAgreementForm(forms.ModelForm):
    """Form for creating / editing a Mentor Agreement from Portal Settings.

    Supports both markdown content and document (PDF) uploads.  When editing an
    existing agreement the version is auto-incremented in the view; the form
    does **not** manage version numbers directly.
    """

    class Meta:
        from .models import MentorAgreement as _MA

        model = _MA
        fields = [
            "slug",
            "title",
            "content",
            "document",
            "effective_date",
            "is_active",
        ]
        widgets = {
            "slug": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "e.g. data-access-policy",
                }
            ),
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "content": forms.Textarea(attrs={"class": "form-control", "rows": 10}),
            "document": forms.ClearableFileInput(attrs={"class": "form-control"}),
            "effective_date": forms.DateInput(
                attrs={"class": "form-control", "type": "date"}
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }


class PaymentInstructionsForm(forms.Form):
    payment_instructions = forms.CharField(
        required=False,
        max_length=5000,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 6}),
    )
    online_payment_url = forms.CharField(
        required=False,
        max_length=2048,
        widget=forms.URLInput(
            attrs={"class": "form-control", "placeholder": "https://..."}
        ),
    )

    def clean_online_payment_url(self):
        value = self.cleaned_data["online_payment_url"]
        if value:
            URLValidator(schemes=["http", "https"])(value)
        return value


class OrganizationTimeZoneForm(forms.Form):
    auto_id = "organization_%s"

    time_zone = forms.ChoiceField(
        choices=[(zone, zone) for zone in sorted(available_timezones())],
        error_messages={
            "invalid_choice": "Enter a valid IANA time zone.",
        },
        widget=forms.Select(
            attrs={"class": "form-select", "id": "organization_time_zone"}
        ),
    )

    def clean_time_zone(self):
        return validate_iana_timezone(self.cleaned_data.get("time_zone"))


class ProfileRateLimitSettingsForm(forms.Form):
    profile_rate_limit_count = forms.ChoiceField(
        choices=[
            (str(value), str(value)) for value in PROFILE_RATE_LIMIT_COUNT_CHOICES
        ],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    profile_rate_limit_window_seconds = forms.ChoiceField(
        choices=[
            (str(value), f"{value} seconds")
            for value in PROFILE_RATE_LIMIT_WINDOW_CHOICES
        ],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
