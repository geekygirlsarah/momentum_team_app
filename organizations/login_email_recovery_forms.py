from django import forms
from django.core.exceptions import ValidationError

from organizations.login_identity import normalize_login_email


class RecoveryAddressForm(forms.Form):
    new_email = forms.CharField(
        label="Replacement email address",
        max_length=254,
        strip=True,
        widget=forms.EmailInput(
            attrs={"autocomplete": "email", "class": "form-control"}
        ),
    )

    def clean_new_email(self):
        try:
            return normalize_login_email(self.cleaned_data["new_email"])
        except ValidationError:
            raise ValidationError("Enter a valid email address.") from None


class SelfServiceRecoveryForm(RecoveryAddressForm):
    current_code = forms.CharField(
        label="Code sent to your current login address",
        min_length=6,
        max_length=6,
        strip=True,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "one-time-code",
                "class": "form-control",
                "inputmode": "numeric",
            }
        ),
    )


class RecoveryCodeForm(forms.Form):
    code = forms.CharField(
        label="Verification code",
        min_length=6,
        max_length=6,
        strip=True,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "one-time-code",
                "class": "form-control",
                "inputmode": "numeric",
            }
        ),
    )


class StaffRecoveryRequestForm(RecoveryAddressForm):
    ownership_id = forms.TypedChoiceField(
        label="Account",
        coerce=int,
        choices=(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, ownership_choices=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ownership_id"].choices = ownership_choices
