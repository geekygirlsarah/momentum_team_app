from django import forms

from programs.models import SupportTicket


class SupportTicketForm(forms.Form):
    ticket_type = forms.ChoiceField(
        label="Who can help?",
        choices=SupportTicket.TYPE_CHOICES,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    question = forms.CharField(
        label="How can we help?",
        max_length=5000,
        widget=forms.Textarea(
            attrs={"class": "form-control", "rows": 5, "maxlength": 5000}
        ),
    )


class SupportReplyForm(forms.Form):
    message = forms.CharField(
        max_length=5000,
        widget=forms.Textarea(
            attrs={"class": "form-control", "rows": 4, "maxlength": 5000}
        ),
    )
