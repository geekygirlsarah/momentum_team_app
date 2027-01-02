from django import forms

from .models import (
    BillingAgreement,
    BillingPlanVersion,
    BillingTier,
    OrganizationDiscount,
)


class PlanVersionForm(forms.ModelForm):
    class Meta:
        model = BillingPlanVersion
        fields = ["name", "counting_rule", "grace_percent"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "counting_rule": forms.Select(attrs={"class": "form-select"}),
            "grace_percent": forms.NumberInput(
                attrs={"class": "form-control", "min": 0, "max": 100}
            ),
        }

    def clean_grace_percent(self):
        value = self.cleaned_data["grace_percent"]
        if value > 100:
            raise forms.ValidationError("Enter 100 or less.")
        return value


class BaseTierFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        rows = [
            data
            for data in (form.cleaned_data for form in self.forms)
            if data and not data.get("DELETE")
        ]
        if not rows:
            raise forms.ValidationError("Add at least one tier.")
        rows.sort(key=lambda data: data["student_limit"])
        prices = [data["monthly_price"] for data in rows]
        if prices != sorted(prices):
            raise forms.ValidationError("A larger tier cannot cost less.")


TierFormSet = forms.inlineformset_factory(
    BillingPlanVersion,
    BillingTier,
    formset=BaseTierFormSet,
    fields=["name", "student_limit", "monthly_price"],
    extra=4,
    widgets={
        "name": forms.TextInput(attrs={"class": "form-control"}),
        "student_limit": forms.NumberInput(attrs={"class": "form-control"}),
        "monthly_price": forms.NumberInput(attrs={"class": "form-control"}),
    },
)


class AgreementForm(forms.ModelForm):
    class Meta:
        model = BillingAgreement
        fields = ["title", "body"]
        labels = {"body": "Agreement wording"}
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control"}),
            "body": forms.Textarea(attrs={"class": "form-control", "rows": 20}),
        }


class DiscountForm(forms.ModelForm):
    start_month = forms.DateField(
        input_formats=["%Y-%m"],
        widget=forms.DateInput(attrs={"type": "month", "class": "form-control"}),
    )

    class Meta:
        model = OrganizationDiscount
        fields = ["kind", "value", "start_month", "months"]
        labels = {"value": "Percent or dollars", "months": "Number of months"}
        widgets = {
            "kind": forms.Select(attrs={"class": "form-select"}),
            "value": forms.NumberInput(attrs={"class": "form-control"}),
            "months": forms.NumberInput(attrs={"class": "form-control", "min": 1}),
        }

    def __init__(self, *args, organization, current_month, **kwargs):
        super().__init__(*args, **kwargs)
        self.organization = organization
        self.current_month = current_month
        self.fields["start_month"].initial = f"{current_month:%Y-%m}"

    def clean_start_month(self):
        month = self.cleaned_data["start_month"].replace(day=1)
        if month < self.current_month:
            raise forms.ValidationError("Past months cannot be changed.")
        return month

    def clean_months(self):
        months = self.cleaned_data["months"]
        if months > 120:
            raise forms.ValidationError("Enter 120 months or fewer.")
        return months

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if data["kind"] == OrganizationDiscount.Kind.PERCENT and data["value"] > 100:
            raise forms.ValidationError("A discount cannot be more than 100%.")
        new = OrganizationDiscount(
            start_month=data["start_month"], months=data["months"]
        )
        for other in OrganizationDiscount.objects.for_organization(self.organization):
            if (
                other.start_month <= new.end_month
                and new.start_month <= other.end_month
            ):
                raise forms.ValidationError(
                    "This overlaps another discount. Only one applies at a time."
                )
        return data


class CloseMonthForm(forms.Form):
    month = forms.DateField(
        input_formats=["%Y-%m"],
        widget=forms.DateInput(attrs={"type": "month", "class": "form-control"}),
    )

    def clean_month(self):
        return self.cleaned_data["month"].replace(day=1)


class ReleaseForm(forms.Form):
    custom_amount = forms.DecimalField(
        required=False, min_value=0, max_digits=8, decimal_places=2
    )


class PlanAssignmentForm(forms.Form):
    version = forms.ModelChoiceField(
        queryset=BillingPlanVersion.objects.filter(
            status=BillingPlanVersion.Status.PUBLISHED
        ).order_by("name"),
        label="Plan",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    start_month = forms.DateField(
        input_formats=["%Y-%m"],
        widget=forms.DateInput(attrs={"type": "month", "class": "form-control"}),
    )
    agreement = forms.ModelChoiceField(
        queryset=BillingAgreement.objects.filter(
            status=BillingPlanVersion.Status.PUBLISHED
        ).order_by("title"),
        required=False,
        empty_label="No agreement yet",
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, current_month, **kwargs):
        super().__init__(*args, **kwargs)
        self.current_month = current_month
        self.fields["start_month"].initial = f"{current_month:%Y-%m}"

    def clean_start_month(self):
        month = self.cleaned_data["start_month"].replace(day=1)
        if month < self.current_month:
            raise forms.ValidationError("Past months cannot be changed.")
        return month
