from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.views.generic import DeleteView, FormView, TemplateView, View

from programs.action_item_forms import ActionItemForm
from programs.action_item_utils import (
    action_item_completion_roster,
    action_item_email_recipients,
    action_item_recipients,
    visible_action_items_for_user,
)
from programs.models import ActionItem, ActionItemCompletion
from programs.notification_rendering import action_item_description_for_display
from programs.permission_views import (
    MentorOrLeadMentorRequiredMixin,
    StudentMentorOrLeadMentorRequiredMixin,
    user_is_lead_mentor,
)
from programs.utils.notice_email import send_notice_email
from programs.views.notifications import OrganizationLeadMentorRequiredMixin


def send_action_item_notice(action_item, *, record=None):
    """Send the standard action-item notice email to its matched recipients.

    Shared by the create and update views so a notice (and a re-sent notice
    on edit) always uses the same template, subject, and context.
    """
    return send_notice_email(
        organization=action_item.organization,
        subject=action_item.title,
        template_name="programs/emails/action_item_notice.html",
        context={
            "title": action_item.title,
            "body_content": action_item.description,
            "due_date": action_item.due_date,
        },
        recipients=action_item_email_recipients(action_item),
        record=record,
        history_category="action_item",
    )


class OrganizationStudentMentorOrLeadMentorRequiredMixin(
    StudentMentorOrLeadMentorRequiredMixin
):
    def dispatch(self, request, *args, **kwargs):
        if getattr(request, "organization", None) is None:
            raise Http404
        return super().dispatch(request, *args, **kwargs)


class OrganizationMentorOrLeadMentorRequiredMixin(MentorOrLeadMentorRequiredMixin):
    def dispatch(self, request, *args, **kwargs):
        if getattr(request, "organization", None) is None:
            raise Http404
        return super().dispatch(request, *args, **kwargs)


class ActionItemCreateView(
    LoginRequiredMixin,
    OrganizationStudentMentorOrLeadMentorRequiredMixin,
    FormView,
):
    form_class = ActionItemForm
    template_name = "programs/action_item_form.html"
    success_url = reverse_lazy("home")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = self.request.organization
        return kwargs

    def form_valid(self, form):
        action_item = form.save(
            organization=self.request.organization,
            created_by=self.request.user,
        )
        if form.cleaned_data.get("send_email"):
            send_action_item_notice(action_item, record=action_item)
        return super().form_valid(form)


class ActionItemUpdateView(
    LoginRequiredMixin,
    OrganizationLeadMentorRequiredMixin,
    FormView,
):
    form_class = ActionItemForm
    template_name = "programs/action_item_form.html"
    success_url = reverse_lazy("home")

    def get_action_item_queryset(self):
        organization = self.request.organization
        return ActionItem.objects.for_organization(organization).filter(
            organization=organization
        )

    def get_action_item(self):
        if not hasattr(self, "_action_item"):
            self._action_item = get_object_or_404(
                self.get_action_item_queryset(), pk=self.kwargs["pk"]
            )
        return self._action_item

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["organization"] = self.request.organization
        kwargs["instance"] = self.get_action_item()
        return kwargs

    def form_valid(self, form):
        action_item = form.save(organization=self.request.organization)
        if form.cleaned_data.get("send_email"):
            send_action_item_notice(action_item, record=action_item)
        return super().form_valid(form)


class ActionItemDeleteView(
    LoginRequiredMixin,
    OrganizationLeadMentorRequiredMixin,
    DeleteView,
):
    model = ActionItem
    template_name = "programs/action_item_confirm_delete.html"
    success_url = reverse_lazy("home")

    def get_queryset(self):
        organization = self.request.organization
        return ActionItem.objects.for_organization(organization).filter(
            organization=organization
        )

    def form_valid(self, form):
        action_item = self.object
        if action_item.email_sent_at:
            send_notice_email(
                organization=action_item.organization,
                subject=action_item.title,
                template_name="programs/emails/action_item_withdrawn.html",
                context={"title": action_item.title},
                recipients=action_item_email_recipients(action_item),
                history_category="action_item",
            )
        return super().form_valid(form)


class ActionItemCompletionMixin:
    """Shared lookup of the viewer's own action item, matching their recipient role.

    Reuses ``visible_action_items_for_user`` so completion is only possible for
    the matched recipient: the student/parent ``relevant_student`` or the
    matched mentor/lead_mentor/alumni ``User``. Anything else (wrong role,
    unmatched user, other organization) simply isn't in the visible list, so
    looking it up by ``pk`` fails with a 404, the same convention used by
    ``NotificationMarkAsReadView``.
    """

    def get_action_item(self, request, pk):
        action_items = visible_action_items_for_user(
            request.user,
            getattr(request, "organization", None),
        )
        action_item = next(
            (item for item in action_items if item.pk == pk),
            None,
        )
        if action_item is None:
            raise Http404
        return action_item


class ActionItemCompleteView(LoginRequiredMixin, ActionItemCompletionMixin, View):
    def post(self, request, pk):
        action_item = self.get_action_item(request, pk)
        if action_item.target_role in ("student", "parent"):
            ActionItemCompletion.objects.get_or_create(
                action_item=action_item,
                student=action_item.relevant_student,
                defaults={"completed_by": request.user},
            )
        else:
            ActionItemCompletion.objects.get_or_create(
                action_item=action_item,
                user=request.user,
                defaults={"completed_by": request.user},
            )
        return redirect("notification_list")


class ActionItemUncompleteView(LoginRequiredMixin, ActionItemCompletionMixin, View):
    def post(self, request, pk):
        action_item = self.get_action_item(request, pk)
        if action_item.target_role in ("student", "parent"):
            ActionItemCompletion.objects.filter(
                action_item=action_item, student=action_item.relevant_student
            ).delete()
        else:
            ActionItemCompletion.objects.filter(
                action_item=action_item, user=request.user
            ).delete()
        return redirect("notification_list")


class ActionItemManagementListView(
    LoginRequiredMixin,
    OrganizationMentorOrLeadMentorRequiredMixin,
    TemplateView,
):
    """Lead-Mentor-and-Mentor-visible roster of every action item in the org.

    Mirrors ``NotificationManagementListView``'s shape, but is readable by
    Mentors too: ``can_manage`` (true only for a Lead Mentor) gates the
    Edit/Delete links and the roster toggle controls in the template, while
    the mutating ``ActionItemCompletionToggleView`` enforces the same rule
    server-side.
    """

    template_name = "programs/action_item_management_list.html"

    def get_action_items(self):
        organization = self.request.organization
        return (
            ActionItem.objects.for_organization(organization)
            .filter(organization=organization)
            .select_related("created_by", "target_team", "target_group")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        action_items = list(self.get_action_items())
        for action_item in action_items:
            action_item.display_description = action_item_description_for_display(
                action_item
            )
            roster = action_item_completion_roster(action_item)
            for entry in roster:
                recipient = entry["recipient"]
                # Student lacks ``get_full_name``/``username``, so the label is
                # resolved here rather than via a template filter chain, which
                # would otherwise raise ``VariableDoesNotExist`` on a Student.
                entry["recipient_display"] = (
                    (
                        recipient.get_full_name()
                        if hasattr(recipient, "get_full_name")
                        else None
                    )
                    or getattr(recipient, "username", None)
                    or str(recipient)
                )
            action_item.roster = roster
        context["action_items"] = action_items
        context["can_manage"] = user_is_lead_mentor(
            self.request.user, org=self.request.organization
        )
        return context


class ActionItemCompletionToggleView(
    LoginRequiredMixin, OrganizationLeadMentorRequiredMixin, View
):
    """Lets a Lead Mentor mark any matched recipient of an action item
    complete or incomplete on their behalf.

    This is the one code path for both pre-marking a recipient at creation
    time (e.g. a student who already registered for FIRST before the item
    was posted) and later roster corrections — a Lead Mentor simply creates
    the item, then uses this endpoint from the management roster. The
    ``student_id``/``user_id`` POST field matches the action item's
    ``target_role``, the same split used by ``action_item_recipients``.
    """

    def get_action_item(self, request, pk):
        organization = request.organization
        return get_object_or_404(
            ActionItem.objects.for_organization(organization).filter(
                organization=organization
            ),
            pk=pk,
        )

    def get_recipient_lookup(self, action_item, request):
        recipients = action_item_recipients(action_item)
        if action_item.target_role in ("student", "parent"):
            student_id = request.POST.get("student_id")
            if not student_id:
                raise Http404
            student = get_object_or_404(recipients["students"], pk=student_id)
            return {"student": student}
        user_id = request.POST.get("user_id")
        if not user_id:
            raise Http404
        user = get_object_or_404(recipients["users"], pk=user_id)
        return {"user": user}

    def post(self, request, pk):
        action_item = self.get_action_item(request, pk)
        recipient_lookup = self.get_recipient_lookup(action_item, request)
        if request.POST.get("mark") == "incomplete":
            ActionItemCompletion.objects.filter(
                action_item=action_item, **recipient_lookup
            ).delete()
        else:
            ActionItemCompletion.objects.get_or_create(
                action_item=action_item,
                defaults={"completed_by": request.user},
                **recipient_lookup,
            )
        return redirect("action_item_management")
