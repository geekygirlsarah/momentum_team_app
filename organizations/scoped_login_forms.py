from django import forms
from django.core.exceptions import ValidationError

from organizations.login_identity import normalize_login_email


class ScopedLoginRequestForm(forms.Form):
    email = forms.CharField(
        label="Email address",
        max_length=254,
        strip=True,
        widget=forms.EmailInput(
            attrs={"autocomplete": "email", "class": "form-control"}
        ),
    )

    def clean_email(self):
        try:
            return normalize_login_email(self.cleaned_data["email"])
        except ValidationError:
            raise ValidationError("Enter a valid email address.") from None


class ScopedLoginCodeForm(forms.Form):
    code = forms.CharField(
        label="Login code",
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
