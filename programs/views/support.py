from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, OuterRef, Subquery
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import FormView, TemplateView

from organizations.models import (
    UserOrganizationMembership,
    organization_user_display_name,
)
from organizations.platform_views import SuperuserRequiredMixin
from programs.models import SupportMessage, SupportTicket
from programs.support_forms import SupportReplyForm, SupportTicketForm
from programs.utils.support_email import send_support_reply_notice


class OrganizationSupportMemberRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    def dispatch(self, request, *args, **kwargs):
        if getattr(request, "organization", None) is None:
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def test_func(self):
        return bool(
            self.request.user.is_active
            and UserOrganizationMembership.objects.filter(
                user=self.request.user,
                organization=self.request.organization,
                is_active=True,
            ).exists()
        )

    def handle_no_permission(self):
        if not self.request.user.is_authenticated:
            return super().handle_no_permission()
        raise PermissionDenied


class TeamSupportAdminRequiredMixin(OrganizationSupportMemberRequiredMixin):
    def test_func(self):
        return bool(
            self.request.user.is_active
            and UserOrganizationMembership.objects.filter(
                user=self.request.user,
                organization=self.request.organization,
                role="LeadMentor",
                is_active=True,
            ).exists()
        )


class SupportHomeView(OrganizationSupportMemberRequiredMixin, TemplateView):
    template_name = "programs/support_home.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        unread_support_replies = SupportMessage.objects.filter(
            ticket_id=OuterRef("pk"),
            sender_type=SupportMessage.SUPPORT,
            requester_read_at__isnull=True,
        )
        context["tickets"] = (
            SupportTicket.objects.for_organization(self.request.organization)
            .filter(created_by=self.request.user)
            .annotate(has_unread_support_reply=Exists(unread_support_replies))
        )
        return context


class SupportTicketCreateView(OrganizationSupportMemberRequiredMixin, FormView):
    form_class = SupportTicketForm
    template_name = "programs/support_ticket_form.html"

    def form_valid(self, form):
        with transaction.atomic():
            ticket = SupportTicket.objects.create(
                organization=self.request.organization,
                created_by=self.request.user,
                ticket_type=form.cleaned_data["ticket_type"],
            )
            SupportMessage.objects.create(
                ticket=ticket,
                author=self.request.user,
                sender_type=SupportMessage.REQUESTER,
                body=form.cleaned_data["question"],
            )
        messages.success(self.request, "Your help request has been sent.")
        return redirect("support_ticket_detail", pk=ticket.pk)


class SupportTicketConversationView(View):
    template_name = "programs/support_ticket_detail.html"
    support_view = False
    allow_reopen = False

    def get_queryset(self):
        raise NotImplementedError

    def get_ticket(self):
        return get_object_or_404(self.get_queryset(), pk=self.kwargs["pk"])

    def render_ticket(self, ticket, form=None):
        requester_name = ""
        if self.support_view and ticket.created_by:
            requester_name = organization_user_display_name(
                ticket.created_by, ticket.organization_id
            )
        support_messages = list(ticket.messages.all())
        if not self.support_view:
            unread_reply_ids = [
                message.pk
                for message in support_messages
                if message.sender_type == SupportMessage.SUPPORT
                and message.requester_read_at is None
            ]
            if unread_reply_ids:
                SupportMessage.objects.filter(
                    ticket_id=ticket.pk,
                    pk__in=unread_reply_ids,
                    requester_read_at__isnull=True,
                ).update(requester_read_at=timezone.now())
        context = {
            "ticket": ticket,
            "requester_name": requester_name,
            "support_messages": support_messages,
            "form": form if form is not None else SupportReplyForm(),
            "support_view": self.support_view,
            "can_reply": ticket.status == SupportTicket.OPEN or self.allow_reopen,
        }
        return render(self.request, self.template_name, context)

    def get(self, request, *args, **kwargs):
        return self.render_ticket(self.get_ticket())

    def post(self, request, *args, **kwargs):
        ticket = self.get_ticket()
        action = request.POST.get("action", "reply")
        if action == "close":
            with transaction.atomic():
                locked_ticket = get_object_or_404(
                    self.get_queryset().select_for_update(), pk=ticket.pk
                )
                if locked_ticket.status != SupportTicket.CLOSED:
                    locked_ticket.status = SupportTicket.CLOSED
                    locked_ticket.closed_at = timezone.now()
                    locked_ticket.save(
                        update_fields=["status", "closed_at", "updated_at"]
                    )
            messages.success(request, "The help request has been closed.")
            return redirect(self.get_detail_url(ticket))

        if action != "reply":
            return HttpResponseBadRequest("Unknown support action.")

        form = SupportReplyForm(request.POST)
        if not form.is_valid():
            return self.render_ticket(ticket, form)

        with transaction.atomic():
            locked_ticket = get_object_or_404(
                self.get_queryset().select_for_update(), pk=ticket.pk
            )
            if locked_ticket.status == SupportTicket.CLOSED and not self.allow_reopen:
                form.add_error(None, "This request is closed and cannot be replied to.")
                return self.render_ticket(locked_ticket, form)
            if locked_ticket.status == SupportTicket.CLOSED:
                locked_ticket.status = SupportTicket.OPEN
                locked_ticket.closed_at = None
                locked_ticket.save(update_fields=["status", "closed_at", "updated_at"])
            else:
                locked_ticket.save(update_fields=["updated_at"])
            SupportMessage.objects.create(
                ticket=locked_ticket,
                author=request.user,
                sender_type=(
                    SupportMessage.SUPPORT
                    if self.support_view
                    else SupportMessage.REQUESTER
                ),
                body=form.cleaned_data["message"],
            )
            if self.support_view:
                transaction.on_commit(
                    lambda ticket_id=locked_ticket.pk, organization_id=locked_ticket.organization_id: send_support_reply_notice(
                        ticket_id, organization_id
                    )
                )

        messages.success(request, "Your reply has been added.")
        return redirect(self.get_detail_url(ticket))

    def get_detail_url(self, ticket):
        return reverse(self.close_url_name, kwargs={"pk": ticket.pk})


class RequesterSupportTicketDetailView(
    OrganizationSupportMemberRequiredMixin, SupportTicketConversationView
):
    allow_reopen = True
    close_url_name = "support_ticket_detail"

    def get_queryset(self):
        return SupportTicket.objects.for_organization(self.request.organization).filter(
            created_by=self.request.user
        )


class SupportQueueView(TemplateView):
    template_name = "programs/support_queue.html"
    ticket_type = None
    ticket_url_name = None

    def get_queryset(self):
        return SupportTicket.objects.none()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        status = self.request.GET.get("status", SupportTicket.OPEN)
        if status not in {SupportTicket.OPEN, SupportTicket.CLOSED}:
            status = SupportTicket.OPEN
        context["tickets"] = (
            self.get_queryset()
            .filter(status=status)
            .select_related("organization", "created_by")
            .annotate(
                question_preview=Subquery(
                    SupportMessage.objects.filter(ticket_id=OuterRef("pk"))
                    .order_by("created_at", "pk")
                    .values("body")[:1]
                ),
            )
        )
        context["selected_status"] = status
        context["ticket_url_name"] = self.ticket_url_name
        context["queue_label"] = (
            "Team help requests"
            if self.ticket_type == SupportTicket.TEAM
            else "Portal help requests"
        )
        return context


class TeamSupportQueueView(TeamSupportAdminRequiredMixin, SupportQueueView):
    ticket_type = SupportTicket.TEAM
    ticket_url_name = "support_team_ticket"

    def get_queryset(self):
        return SupportTicket.objects.for_organization(self.request.organization).filter(
            ticket_type=self.ticket_type
        )


class TeamSupportTicketView(
    TeamSupportAdminRequiredMixin, SupportTicketConversationView
):
    support_view = True
    close_url_name = "support_team_ticket"

    def get_queryset(self):
        return SupportTicket.objects.for_organization(self.request.organization).filter(
            ticket_type=SupportTicket.TEAM
        )


class PlatformSupportQueueView(SuperuserRequiredMixin, SupportQueueView):
    ticket_type = SupportTicket.PORTAL
    ticket_url_name = "platform_admin:support_ticket"

    def get_queryset(self):
        return SupportTicket.objects.filter(ticket_type=SupportTicket.PORTAL)


class PlatformSupportTicketView(SuperuserRequiredMixin, SupportTicketConversationView):
    support_view = True
    close_url_name = "platform_admin:support_ticket"

    def get_queryset(self):
        return SupportTicket.objects.filter(ticket_type=SupportTicket.PORTAL)
