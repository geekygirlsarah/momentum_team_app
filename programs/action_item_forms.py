from django import forms
from django.utils import timezone

from programs.models import ActionItem, Group, Team
from programs.notification_rendering import (
    notification_html_has_text,
    sanitize_notification_html,
)

TEAM_GROUP_ELIGIBLE_ROLES = ("student", "parent")


class ActionItemForm(forms.Form):
    title = forms.CharField(max_length=255, label="Title")
    description = forms.CharField(
        label="Description",
        widget=forms.Textarea(
            attrs={
                "rows": 6,
                "data-email-editor": "",
                "data-email-editor-mode": "action-item",
                "data-email-editor-placeholder": "Describe what needs to be done...",
            }
        ),
    )
    target_role = forms.ChoiceField(
        choices=ActionItem.ROLE_CHOICES,
        label="Target role",
    )
    target_team = forms.ModelChoiceField(
        queryset=Team.objects.none(),
        required=False,
        label="Team (optional)",
    )
    target_group = forms.ModelChoiceField(
        queryset=Group.objects.none(),
        required=False,
        label="Group (optional)",
    )
    due_date = forms.DateField(
        required=False,
        label="Due date (optional)",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    send_email = forms.BooleanField(
        required=False,
        label="Email recipients now",
        initial=False,
    )

    def __init__(self, *args, organization=None, instance=None, **kwargs):
        self.organization = organization
        self.instance = instance
        if instance is not None and "initial" not in kwargs and "data" not in kwargs:
            kwargs["initial"] = {
                "title": instance.title,
                "description": instance.description,
                "target_role": instance.target_role,
                "target_team": instance.target_team_id,
                "target_group": instance.target_group_id,
                "due_date": instance.due_date,
            }
        super().__init__(*args, **kwargs)
        self.fields["target_team"].queryset = Team.objects.for_organization(
            organization
        )
        self.fields["target_group"].queryset = Group.objects.for_organization(
            organization
        )
        for name, field in self.fields.items():
            if name != "send_email":
                field.widget.attrs.setdefault("class", "form-control")
        self.fields["target_role"].widget.attrs["class"] = "form-select"
        self.fields["target_team"].widget.attrs["class"] = "form-select"
        self.fields["target_group"].widget.attrs["class"] = "form-select"

    def clean_description(self):
        description = sanitize_notification_html(self.cleaned_data["description"])
        if not notification_html_has_text(description):
            raise forms.ValidationError("Enter a description with visible text.")
        return description

    def clean_due_date(self):
        due_date = self.cleaned_data["due_date"]
        if due_date and due_date <= timezone.localdate():
            raise forms.ValidationError("The due date must be in the future.")
        return due_date

    def clean(self):
        cleaned_data = super().clean()
        target_team = cleaned_data.get("target_team")
        target_group = cleaned_data.get("target_group")
        target_role = cleaned_data.get("target_role")

        if target_team and target_group:
            raise forms.ValidationError("Choose a team or a group, not both.")
        if (
            target_team or target_group
        ) and target_role not in TEAM_GROUP_ELIGIBLE_ROLES:
            raise forms.ValidationError(
                "A team or group can only be set for the student or parent role."
            )
        return cleaned_data

    def save(self, *, organization, created_by=None):
        values = {
            "title": self.cleaned_data["title"],
            "description": self.cleaned_data["description"],
            "description_is_html": True,
            "target_role": self.cleaned_data["target_role"],
            "target_team": self.cleaned_data.get("target_team"),
            "target_group": self.cleaned_data.get("target_group"),
            "due_date": self.cleaned_data.get("due_date"),
        }
        if self.instance is not None:
            for field, value in values.items():
                setattr(self.instance, field, value)
            self.instance.full_clean()
            self.instance.save()
            return self.instance
        action_item = ActionItem(
            organization=organization,
            created_by=created_by,
            **values,
        )
        action_item.full_clean()
        action_item.save()
        return action_item
