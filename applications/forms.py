"""Forms for the public application wizard (Steps 1-8)."""

from __future__ import annotations

from datetime import date

from django import forms
from django.conf import settings
from django.utils import timezone

from programs.constants import (
    APP_ID_ALPHABET,
    APP_ID_LENGTH,
    GRADE_CHOICES,
    PHONE_TYPE_CHOICES,
    RELATIONSHIP_CHOICES,
    STATE_CHOICES,
    TSHIRT_SIZE_CHOICES,
)
from programs.models import Program, ProgramDocument, RaceEthnicity, Student
from programs.utils import calculate_graduation_year, get_academic_year_ending
from programs.utils.uploads import validate_upload
from programs.validators import validate_phone_number, validate_zip_code

from .models import Application

# Sentinel value used when an applicant can't find their school in the list.
NOT_LISTED_SCHOOL = "__not_listed__"
HOMESCHOOLED = "__homeschool__"


class ResumeApplicationForm(forms.Form):
    """Step 1: enter an existing application ID to resume."""

    application_id = forms.CharField(
        label="Application ID",
        min_length=APP_ID_LENGTH,
        max_length=APP_ID_LENGTH,
        widget=forms.TextInput(
            attrs={
                "class": "form-control text-uppercase",
                "autocomplete": "off",
                "placeholder": "e.g. AB23CDEF",
                "aria-describedby": "application_id_help",
            }
        ),
        help_text=(
            "If you've already started an application, enter your 8-character "
            "Application ID to pick up where you left off."
        ),
    )

    def __init__(self, *args, organization=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.organization = organization

    def clean_application_id(self):
        raw = (self.cleaned_data["application_id"] or "").strip().upper()
        if len(raw) != APP_ID_LENGTH:
            raise forms.ValidationError(
                f"Application IDs are exactly {APP_ID_LENGTH} characters long."
            )
        invalid = [c for c in raw if c not in APP_ID_ALPHABET]
        if invalid:
            raise forms.ValidationError(
                "Application IDs only contain letters and digits "
                "(no 0, O, 1, I or L). "
                f"Unexpected characters: {''.join(sorted(set(invalid)))}"
            )
        if (
            self.organization is None
            or not Application.objects.for_organization(self.organization)
            .filter(application_id=raw, superseded_at__isnull=True)
            .exists()
        ):
            raise forms.ValidationError(
                "We couldn't find an application with that ID. "
                "Please double-check, or start a new application."
            )
        return raw


class ApplicantTypeForm(forms.Form):
    """Step 2: who are you, and what's your email?"""

    applicant_type = forms.ChoiceField(
        label="I am applying as a…",
        choices=Application.Type.choices,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    email = forms.EmailField(
        label="Email address",
        required=False,
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "autocomplete": "email",
                "placeholder": "you@example.com",
            }
        ),
        help_text=(
            "Students: if you don't have your own email, leave this blank "
            "and a parent/guardian should fill out this application instead."
        ),
    )

    def clean(self):
        cleaned = super().clean()
        applicant_type = cleaned.get("applicant_type")
        email = cleaned.get("email")
        # Parents and mentors must have an email; students may not.
        if (
            applicant_type in (Application.Type.PARENT, Application.Type.MENTOR)
            and not email
        ):
            self.add_error(
                "email",
                "An email address is required for parents and mentors.",
            )
        if applicant_type == Application.Type.STUDENT and not email:
            # Not an error, but signal up to the view that the parent
            # should be the applicant.
            cleaned["needs_parent"] = True
        return cleaned


class ProgramSelectForm(forms.Form):
    """Step 3: pick an upcoming (future) program to apply to."""

    program = forms.ModelChoiceField(
        label="Program",
        queryset=Program.objects.none(),
        empty_label=None,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
        help_text=(
            "Pick the upcoming program you'd like to apply to. Programs "
            "that are already in session are no longer accepting new "
            "applications."
        ),
    )

    def __init__(self, *args, future_programs=None, **kwargs):
        super().__init__(*args, **kwargs)
        if future_programs is not None:
            self.fields["program"].queryset = future_programs


class OtpVerifyForm(forms.Form):
    """Step 4: enter the 6-digit code emailed to the applicant."""

    code = forms.CharField(
        label="Verification code",
        min_length=6,
        max_length=6,
        help_text="The code expires in 15 minutes.",
        widget=forms.TextInput(
            attrs={
                "class": "form-control form-control-lg text-center",
                "autocomplete": "one-time-code",
                "inputmode": "numeric",
                "pattern": "[0-9]*",
                "placeholder": "123456",
            }
        ),
    )

    def clean_code(self):
        code = (self.cleaned_data["code"] or "").strip()
        if not code.isdigit():
            raise forms.ValidationError("The code is 6 digits.")
        return code


# ---------------------------------------------------------------------------
# Step 5: student information
# ---------------------------------------------------------------------------


_text_attrs = {"class": "form-control"}
_select_attrs = {"class": "form-select"}


class ChooseExistingStudentForm(forms.Form):
    """Optional sub-form shown to a parent who has multiple existing children
    on file. Lets them pick which student this application is for.
    """

    student = forms.ModelChoiceField(
        label="Which student is this application for?",
        queryset=Student.objects.none(),
        empty_label="— Apply for a new student —",
        required=False,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )

    def __init__(self, *args, students=None, **kwargs):
        super().__init__(*args, **kwargs)
        if students is not None:
            self.fields["student"].queryset = students


class StudentInfoForm(forms.Form):
    """Step 5: blank or prefilled student information."""

    legal_first_name = forms.CharField(
        label="Student's legal first name",
        max_length=150,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    preferred_first_name = forms.CharField(
        label="Student's preferred first name (if different)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    last_name = forms.CharField(
        label="Student's last name",
        max_length=150,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    pronouns = forms.CharField(
        label="Student's pronouns",
        max_length=50,
        required=False,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    date_of_birth = forms.DateField(
        label="Student's date of birth",
        required=True,
        widget=forms.DateInput(attrs={**_text_attrs, "type": "date"}),
    )
    confirm_age = forms.BooleanField(
        label="I confirm this birthdate is correct",
        required=False,
    )

    def clean_date_of_birth(self):
        dob = self.cleaned_data.get("date_of_birth")
        if not dob:
            raise forms.ValidationError("This field is required.")
        if dob > timezone.localdate():
            raise forms.ValidationError("Date of birth cannot be in the future.")

        today = timezone.localdate()
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        if age >= 19:
            raise forms.ValidationError(
                "The student must be 18 or younger to enroll in our programs."
            )
        return dob

    address = forms.CharField(
        label="Student's street address",
        max_length=255,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    city = forms.CharField(
        label="City",
        max_length=100,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    state = forms.ChoiceField(
        label="State",
        choices=[("", "---")] + STATE_CHOICES,
        widget=forms.Select(attrs=_select_attrs),
        initial="PA",
    )
    zip_code = forms.CharField(
        label="Zip code",
        max_length=20,
        widget=forms.TextInput(attrs=_text_attrs),
        validators=[validate_zip_code],
    )
    personal_email = forms.EmailField(
        label="Student's personal email (optional)",
        required=False,
        help_text=(
            "This is the student's own email address, not a parent's. "
            "Students under 13 do not need to provide one."
        ),
        widget=forms.EmailInput(attrs=_text_attrs),
    )
    phone_number = forms.CharField(
        label="Student's phone number",
        max_length=30,
        required=False,
        validators=[validate_phone_number],
        widget=forms.TextInput(attrs=_text_attrs),
    )
    phone_type = forms.ChoiceField(
        label="Phone type",
        choices=PHONE_TYPE_CHOICES,
        initial="cell",
        required=False,
        widget=forms.Select(attrs=_select_attrs),
    )
    can_receive_texts = forms.BooleanField(
        label="Can receive texts?",
        required=False,
        initial=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    directory_consent = forms.BooleanField(
        label="OK to share the student's name, address, and phone for the student directory and carpool map",
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    school_name = forms.ChoiceField(
        label="Student's school",
        required=True,
        widget=forms.Select(attrs=_select_attrs),
        help_text="Search the national school database, or choose homeschooled or unlisted.",
    )
    school_name_other = forms.CharField(
        label="School name (if not listed)",
        max_length=150,
        required=False,
        widget=forms.TextInput(
            attrs={**_text_attrs, "placeholder": "Type your school name"}
        ),
    )
    grade = forms.ChoiceField(
        label="Grade (K–12)",
        choices=[("", "—")] + [(str(v), label) for v, label in GRADE_CHOICES],
        required=True,
    )
    confirm_grade = forms.BooleanField(
        label="I confirm this grade is correct",
        required=False,
    )
    race_ethnicities = forms.ModelMultipleChoiceField(
        label="Race / Ethnicity",
        queryset=RaceEthnicity.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        help_text="Optional. We use aggregated stats for grants and to ensure we're meeting our own diversity goals.",
    )

    def clean(self):
        cleaned = super().clean()

        if not cleaned.get("grade"):
            self.add_error("grade", "Please select a grade.")
        elif self.derive_graduation_year:
            year = calculate_graduation_year(cleaned["grade"], self.program_start_date)
            try:
                cleaned["graduation_year"] = self.fields["graduation_year"].clean(year)
            except forms.ValidationError as exc:
                self.add_error("grade", exc)

        school_value = (cleaned.get("school_name") or "").strip()
        other_name = (cleaned.get("school_name_other") or "").strip()
        cleaned["school_name_other"] = other_name
        if not school_value:
            self.add_error("school_name", "Please select a school.")
        elif school_value == HOMESCHOOLED:
            cleaned["school_catalog_id"] = None
            cleaned["school_not_listed"] = False
            cleaned["is_homeschooled"] = True
            cleaned["school_name_other"] = ""
        elif school_value == NOT_LISTED_SCHOOL:
            if not other_name:
                self.add_error(
                    "school_name_other",
                    "Please enter the school name when it is not listed.",
                )
            cleaned["school_catalog_id"] = None
            cleaned["school_not_listed"] = True
            cleaned["is_homeschooled"] = False
        else:
            from programs.models import NCESSchool

            nces_school = NCESSchool.objects.filter(pk=school_value).first()
            if nces_school is None:
                self.add_error("school_name", "Select a valid school from the list.")
            else:
                cleaned["school_catalog_id"] = nces_school.catalog_id
                cleaned["school_nces_name"] = str(nces_school)
            cleaned["school_not_listed"] = False
            cleaned["is_homeschooled"] = False
            # Keep unlisted text empty unless explicitly selected as not listed.
            cleaned["school_name_other"] = ""

        if self.tshirt_enabled and not cleaned.get("tshirt_size"):
            self.add_error("tshirt_size", "Please select a T-shirt size.")

        return cleaned

    def __init__(
        self,
        *args,
        program_start_date=None,
        tshirt_enabled=True,
        derive_graduation_year=False,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.program_start_date = program_start_date
        self.derive_graduation_year = derive_graduation_year
        if derive_graduation_year:
            self.fields["graduation_year"].disabled = True
        self.tshirt_enabled = tshirt_enabled
        if not tshirt_enabled:
            self.fields.pop("tshirt_size", None)
        if program_start_date:
            # Grades are keyed to the school year, which rolls over on July 1.
            # Reference the July 1 that defines the school year the student is
            # going into (e.g. a January-start program in the 2026-27 school
            # year shows "as of July 1, 2026"), so rising grades are marked
            # correctly for full-year programs.
            july_1 = date(get_academic_year_ending(program_start_date) - 1, 7, 1)
            self.fields["grade"].label = (
                f"Grade going into the program as of July 1, {july_1.year}"
            )

        # Bounded NCES selector: keep options small (selected value + not-listed).
        # The UI loads matches via the NCES search endpoint; server-side clean()
        # validates the submitted NCESSCH exists.
        initial_school = ""
        if self.is_bound:
            initial_school = (
                self.data.get(self.add_prefix("school_name")) or ""
            ).strip()
        else:
            initial = self.initial.get("school_name") or ""
            initial_school = str(initial).strip()
        choices = [("", "---")]
        if initial_school and initial_school not in (NOT_LISTED_SCHOOL, HOMESCHOOLED):
            from programs.models import NCESSchool

            school = NCESSchool.objects.filter(pk=initial_school).first()
            if school is not None:
                choices.append((school.catalog_id, str(school)))
            else:
                # Preserve submitted value so clean() can return a clear error.
                choices.append((initial_school, initial_school))
        choices.append((HOMESCHOOLED, "Homeschooled"))
        choices.append((NOT_LISTED_SCHOOL, "My school isn't listed"))
        self.fields["school_name"].choices = choices

        self.fields["race_ethnicities"].queryset = RaceEthnicity.objects.all().order_by(
            "name"
        )
        current_year = timezone.now().year
        self.fields["graduation_year"].min_value = current_year
        # Also update the MinValueValidator limit to ensure the error message is correct
        for validator in self.fields["graduation_year"].validators:
            if hasattr(validator, "limit_value") and not hasattr(
                validator, "max_value"
            ):
                # MaxValueValidator usually doesn't have min_value attribute, but they both have limit_value.
                # In Django, MinValueValidator and MaxValueValidator are subclasses of BaseValidator.
                # MinValueValidator has code 'min_value'
                # MaxValueValidator has code 'max_value'
                if getattr(validator, "code", None) == "min_value":
                    validator.limit_value = current_year

    graduation_year = forms.IntegerField(
        label="Expected graduation year",
        required=False,
        min_value=2000,
        max_value=2100,
        widget=forms.HiddenInput(),
    )
    tshirt_size = forms.ChoiceField(
        label="T-shirt size",
        choices=[("", "---")] + TSHIRT_SIZE_CHOICES,
        widget=forms.Select(attrs=_select_attrs),
        required=False,
    )
    allergies = forms.CharField(
        label="Allergies",
        required=False,
        widget=forms.Textarea(attrs={**_text_attrs, "rows": 2}),
        help_text="List any food, drug, environmental, or other allergies. Include severity and typical reactions if known.",
    )
    dietary_restrictions = forms.CharField(
        label="Dietary restrictions",
        required=False,
        widget=forms.Textarea(attrs={**_text_attrs, "rows": 2}),
        help_text="Dietary needs or restrictions (e.g., vegetarian, halal, no pork, no nuts).",
    )
    medical_notes = forms.CharField(
        label="Other medical notes",
        required=False,
        widget=forms.Textarea(attrs={**_text_attrs, "rows": 2}),
        help_text="Other health information staff should know (e.g., asthma, seizures, physical limitations).",
    )


class CustomApplicationQuestionsForm(forms.Form):
    """Render a frozen set of free-text application questions."""

    def __init__(self, *args, snapshot, **kwargs):
        from .answers import validate_custom_question_snapshot

        validate_custom_question_snapshot(snapshot)
        self.snapshot = snapshot
        super().__init__(*args, **kwargs)
        for item in snapshot:
            self.fields[f"question_{item['question_id']}"] = forms.CharField(
                label=item["question_text"],
                required=item["required"],
                initial=item["answer"],
                widget=forms.Textarea(attrs={**_text_attrs, "rows": 5}),
            )

    def answered_snapshot(self):
        return [
            {**item, "answer": self.cleaned_data[f"question_{item['question_id']}"]}
            for item in self.snapshot
        ]


class StudentExperienceForm(CustomApplicationQuestionsForm):
    """New Step 6: qualitative questions about student interest/experience."""

    experience_version = forms.CharField(required=False, widget=forms.HiddenInput)

    interest_reason = forms.CharField(
        label="Why are you interested in participating in this program this season?",
        required=False,
        widget=forms.Textarea(attrs={**_text_attrs, "rows": 5}),
    )
    hoped_gains = forms.CharField(
        label="What do you hope to gain from the experience?",
        required=False,
        widget=forms.Textarea(attrs={**_text_attrs, "rows": 5}),
    )
    prior_robotics_experience = forms.CharField(
        label="What prior robotics experience do you have?",
        help_text="No experience is necessary to be a part of the program.",
        required=False,
        widget=forms.Textarea(attrs={**_text_attrs, "rows": 5}),
    )
    referral_source = forms.CharField(
        label="How did you hear about this program?",
        required=False,
        widget=forms.Textarea(attrs={**_text_attrs, "rows": 5}),
    )

    def __init__(self, *args, applicant_type=None, snapshot=None, **kwargs):
        super().__init__(*args, snapshot=snapshot or [], **kwargs)
        if applicant_type == Application.Type.PARENT:
            self.fields["interest_reason"].label = (
                "Why is your child interested in participating in this program this season?"
            )
            self.fields["hoped_gains"].label = (
                "What does your child hope to gain from the experience?"
            )
            self.fields["prior_robotics_experience"].label = (
                "What prior robotics experience does your child have?"
            )


# ---------------------------------------------------------------------------
# Steps 6 & 7: parent / guardian information
# ---------------------------------------------------------------------------


def _email_comparison_key(email):
    return email.strip().lower() if isinstance(email, str) else ""


class ParentInfoForm(forms.Form):
    """Step 6 (primary) and Step 7 (secondary) parent/guardian info."""

    DUPLICATE_PARENT_EMAIL_ERROR = (
        "This email address is already used by the other parent or guardian."
    )

    legal_first_name = forms.CharField(
        label="Adult's legal first name",
        max_length=150,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    preferred_first_name = forms.CharField(
        label="Adult's preferred first name (if different)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    last_name = forms.CharField(
        label="Adult's last name",
        max_length=150,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    pronouns = forms.CharField(
        label="Adult's pronouns",
        max_length=50,
        required=False,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    relationship_to_student = forms.ChoiceField(
        label="Relationship to student",
        choices=[("", "---")] + RELATIONSHIP_CHOICES,
        required=True,
        widget=forms.Select(attrs=_select_attrs),
    )
    specific_relationship = forms.CharField(
        label="Specific relationship",
        max_length=100,
        required=False,
        help_text="e.g. father, stepmom, foster parent, etc.",
        widget=forms.TextInput(attrs=_text_attrs),
    )
    email = forms.EmailField(
        label="Adult's email address",
        help_text="This is the primary adult contact's own email, not the student's.",
        widget=forms.EmailInput(attrs=_text_attrs),
    )
    address = forms.CharField(
        label="Adult's street address",
        max_length=255,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    city = forms.CharField(
        label="City",
        max_length=100,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    state = forms.ChoiceField(
        label="State",
        choices=[("", "---")] + STATE_CHOICES,
        widget=forms.Select(attrs=_select_attrs),
        initial="PA",
    )
    zip_code = forms.CharField(
        label="Zip code",
        max_length=20,
        widget=forms.TextInput(attrs=_text_attrs),
        validators=[validate_zip_code],
    )
    phone_number = forms.CharField(
        label="Adult's phone number",
        max_length=30,
        validators=[validate_phone_number],
        widget=forms.TextInput(attrs=_text_attrs),
    )
    phone_type = forms.ChoiceField(
        label="Phone type",
        choices=PHONE_TYPE_CHOICES,
        initial="cell",
        widget=forms.Select(attrs=_select_attrs),
    )
    can_receive_texts = forms.BooleanField(
        label="Can receive texts?",
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    email_updates = forms.BooleanField(
        label="Receive email updates",
        required=False,
        initial=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        help_text="If checked, you will receive email updates about the program.",
    )

    def __init__(
        self,
        *args,
        require_email=True,
        require_address=True,
        student_emails=None,
        other_parent_email=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        # Store student emails in lower case but NOT normalized (keep +tags)
        # so we can distinguish between base@ and base+tag@.
        self.student_emails = [e.strip().lower() for e in (student_emails or []) if e]
        self.other_parent_email = _email_comparison_key(other_parent_email)
        if not require_email:
            self.fields["email"].required = False
        if not require_address:
            self.fields["address"].required = False
            self.fields["city"].required = False
            self.fields["state"].required = False
            self.fields["zip_code"].required = False

    def clean(self):
        cleaned_data = super().clean()
        email_updates = cleaned_data.get("email_updates")
        email = cleaned_data.get("email")

        if email_updates and not email:
            self.add_error(
                "email",
                "Email address is required if you have selected to receive email updates.",
            )

        return cleaned_data

    def clean_email(self):
        email = self.cleaned_data.get("email")
        if not email:
            return email
        # Only block exact (case-insensitive) matches with the student's email.
        # Do NOT strip subaddressing (+tag). name@email.com != name+tag@email.com
        raw_email = email.strip().lower()
        if raw_email in self.student_emails:
            raise forms.ValidationError(
                "This email address is already used by the student."
            )
        if _email_comparison_key(email) == self.other_parent_email:
            raise forms.ValidationError(self.DUPLICATE_PARENT_EMAIL_ERROR)
        return email

    def email_matches_other_parent(self, other_parent_email):
        email = self.cleaned_data.get("email")
        return bool(
            email
            and _email_comparison_key(email)
            == _email_comparison_key(other_parent_email)
        )


class ParentHandoffForm(forms.Form):
    """When a student started the application, prompt them for a parent
    email to hand the rest of the wizard off to (used if no primary parent
    is on file yet).
    """

    parent_email = forms.EmailField(
        label="Parent / guardian email",
        help_text=(
            "We'll email this address with your application ID so a "
            "parent or guardian can finish the rest of the application."
        ),
        widget=forms.EmailInput(attrs=_text_attrs),
    )

    def __init__(self, *args, student_emails=None, other_parent_email=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.student_emails = [e.strip().lower() for e in (student_emails or []) if e]
        self.other_parent_email = _email_comparison_key(other_parent_email)

    def clean_parent_email(self):
        email = self.cleaned_data.get("parent_email")
        if not email:
            return email
        # Only block exact (case-insensitive) matches with the student's email.
        raw_email = email.strip().lower()
        if raw_email in self.student_emails:
            raise forms.ValidationError(
                "You cannot use your own email address for your parent/guardian."
            )
        if _email_comparison_key(email) == self.other_parent_email:
            raise forms.ValidationError(ParentInfoForm.DUPLICATE_PARENT_EMAIL_ERROR)
        return email


# ---------------------------------------------------------------------------
# Step 8: final confirmation
# ---------------------------------------------------------------------------


class ConfirmSubmitForm(forms.Form):
    """Step 8: explicit confirmation checkbox before submitting."""

    confirm = forms.BooleanField(
        label=(
            "I confirm that the information above is accurate to the best "
            "of my knowledge."
        ),
        required=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )


# ---------------------------------------------------------------------------
# Step 9: post-approval signed-document upload
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Mentor branch forms
# ---------------------------------------------------------------------------


class MentorInfoForm(forms.Form):
    """Mentor application: basic mentor information."""

    legal_first_name = forms.CharField(
        label="Legal first name",
        max_length=150,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    preferred_first_name = forms.CharField(
        label="Preferred first name (if different)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    last_name = forms.CharField(
        label="Last name",
        max_length=150,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    pronouns = forms.CharField(
        label="Pronouns",
        max_length=50,
        required=False,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    phone_number = forms.CharField(
        label="Phone number",
        max_length=30,
        required=False,
        validators=[validate_phone_number],
        widget=forms.TextInput(attrs=_text_attrs),
    )
    phone_type = forms.ChoiceField(
        label="Phone type",
        choices=PHONE_TYPE_CHOICES,
        initial="cell",
        required=False,
        widget=forms.Select(attrs=_select_attrs),
    )
    can_receive_texts = forms.BooleanField(
        label="Can receive texts?",
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    andrew_id = forms.CharField(
        label="Organization account ID (if you have one)",
        max_length=50,
        required=False,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    employer = forms.CharField(
        label="Employer / affiliation",
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs=_text_attrs),
    )
    notes = forms.CharField(
        label="Why are you interested in volunteering with this organization?",
        required=False,
        widget=forms.Textarea(attrs={**_text_attrs, "rows": 4}),
    )


class MentorClearanceInterestForm(forms.Form):
    """Are you interested in getting PA child-protection clearances?"""

    INTEREST_CHOICES = [
        ("yes", "Yes, I want to start / complete clearances."),
        ("no", "No, not at this time."),
    ]
    interested = forms.ChoiceField(
        label="Are you interested in obtaining PA child-protection clearances?",
        choices=INTEREST_CHOICES,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
        help_text=(
            "Pennsylvania law requires anyone working directly with children "
            "to have three background-check clearances on file (Child abuse (PACA), "
            "Criminal History (PATCH), and FBI fingerprint check). Are you interested "
            "in obtaining (or providing copies of) these clearances so you can work "
            "directly with our students?"
        ),
    )


class MentorClearanceDetailForm(forms.Form):
    """For each PA clearance, indicate whether you have it or still need it."""

    STATUS_CHOICES = [
        ("have", "I already have this clearance."),
        ("need", "I don't have this yet — I'll need to get it."),
    ]
    paca = forms.ChoiceField(
        label="PA Child Abuse Clearance (PACA)",
        choices=STATUS_CHOICES,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    patch = forms.ChoiceField(
        label="PA Criminal Record Clearance (PATCH)",
        choices=STATUS_CHOICES,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    fbi = forms.ChoiceField(
        label="FBI criminal fingerprint check",
        choices=STATUS_CHOICES,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )


class DocumentSubmissionForm(forms.Form):
    """Upload a single signed document for an approved application."""

    file = forms.FileField(
        label="Signed file",
        widget=forms.ClearableFileInput(
            attrs={"class": "form-control", "accept": ".pdf,.png,.jpg,.jpeg"}
        ),
        help_text="PDF preferred. Images (PNG/JPEG) are also accepted.",
    )

    def clean_file(self):
        uploaded_file = self.files.get("file")
        if uploaded_file:
            validate_upload(
                uploaded_file,
                allowed_types=("application/pdf", "image/png", "image/jpeg"),
                max_bytes=settings.MAX_DOCUMENT_UPLOAD_BYTES,
            )
        return self.cleaned_data.get("file")


class StaffDocumentUploadForm(forms.Form):
    """Lead-mentor form to upload a signed document on behalf of an applicant."""

    document = forms.ModelChoiceField(
        label="Document",
        queryset=ProgramDocument.objects.none(),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    file = forms.FileField(
        label="Scanned file",
        widget=forms.ClearableFileInput(
            attrs={
                "class": "form-control form-control-sm",
                "accept": ".pdf,.png,.jpg,.jpeg",
            }
        ),
        help_text="PDF preferred. Images (PNG/JPEG) are also accepted.",
    )

    def __init__(self, *args, program=None, **kwargs):
        super().__init__(*args, **kwargs)
        if program is not None:
            self.fields["document"].queryset = ProgramDocument.objects.filter(
                program=program, is_active=True
            ).order_by("display_order", "name")

    def clean_file(self):
        uploaded_file = self.files.get("file")
        if uploaded_file:
            validate_upload(
                uploaded_file,
                allowed_types=("application/pdf", "image/png", "image/jpeg"),
                max_bytes=settings.MAX_DOCUMENT_UPLOAD_BYTES,
            )
        return self.cleaned_data.get("file")
