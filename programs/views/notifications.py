from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.generic import FormView, TemplateView, View

from organizations.platform_views import SuperuserRequiredMixin
from programs.action_item_utils import visible_action_items_for_user
from programs.models import Notification, UserNotificationStatus
from programs.notification_forms import NotificationForm
from programs.notification_rendering import (
    action_item_description_for_display,
    notification_message_for_display,
    notification_message_text,
)
from programs.notification_utils import (
    notification_email_recipients,
    visible_notifications_for_user,
)
from programs.permission_views import LeadMentorRequiredMixin
from programs.utils.notice_email import send_notice_email


def _order_action_items(action_items):
    """Order action items so completed ones sink to the end.

    Uses a stable sort, so incomplete items keep ``visible_action_items_for_user``'s
    existing (most-recent-first) order, and completed items keep that same
    relative order among themselves at the end of the list.
    """
    return sorted(action_items, key=lambda action_item: action_item.is_completed)


def send_notification_notice(notification, *, record=None):
    """Send the standard announcement notice email to its matched recipients.

    Shared by the tenant and platform create views so a notice always uses
    the same template, subject, and context.
    """
    return send_notice_email(
        organization=notification.organization,
        subject=notification.title,
        template_name="programs/emails/announcement_notice.html",
        context={
            "title": notification.title,
            "body_content": notification.message,
        },
        recipients=notification_email_recipients(notification),
        record=record,
        history_category="announcement",
    )


class NotificationListView(LoginRequiredMixin, TemplateView):
    template_name = "programs/notification_list.html"
    platform_scope = False

    def get_notification_organization(self):
        return getattr(self.request, "organization", None)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        notifications = visible_notifications_for_user(
            self.request.user,
            self.get_notification_organization(),
        )
        for notification in notifications:
            notification.display_message = notification_message_for_display(
                notification
            )
        unread_notifications = [
            notification for notification in notifications if not notification.is_seen
        ]
        read_notifications = [
            notification for notification in notifications if notification.is_seen
        ]
        action_items = _order_action_items(
            visible_action_items_for_user(
                self.request.user,
                self.get_notification_organization(),
            )
        )
        for action_item in action_items:
            action_item.display_description = action_item_description_for_display(
                action_item
            )
        incomplete_action_item_count = sum(
            not action_item.is_completed for action_item in action_items
        )
        unread_count = (
            sum(not notification.is_seen for notification in notifications)
            + incomplete_action_item_count
        )
        self.request.notification_unread_count = unread_count
        context["notifications"] = notifications
        context["unread_notifications"] = unread_notifications
        context["read_notifications"] = read_notifications
        context["action_items"] = action_items
        context["today"] = timezone.localdate()
        context["unread_notification_count"] = unread_count
        context["platform_scope"] = self.platform_scope
        return context


class PlatformNotificationListView(SuperuserRequiredMixin, NotificationListView):
    platform_scope = True

    def get_notification_organization(self):
        return None


class NotificationMarkAsReadView(LoginRequiredMixin, View):
    platform_scope = False

    def get_notification_organization(self):
        return getattr(self.request, "organization", None)

    def post(self, request, pk):
        notifications = visible_notifications_for_user(
            request.user,
            self.get_notification_organization(),
        )
        notification = next(
            (item for item in notifications if item.pk == pk),
            None,
        )
        if notification is None:
            raise Http404

        status, _ = UserNotificationStatus.objects.get_or_create(
            user=request.user,
            notification=notification,
        )
        if not status.is_seen:
            status.is_seen = True
            status.save(update_fields=["is_seen", "updated_at"])
        if self.platform_scope:
            return redirect("platform_admin:notification_list")
        return redirect("notification_list")


class PlatformNotificationMarkAsReadView(
    SuperuserRequiredMixin, NotificationMarkAsReadView
):
    platform_scope = True

    def get_notification_organization(self):
        return None


class NotificationDismissView(NotificationMarkAsReadView):
    def post(self, request, pk):
        notifications = visible_notifications_for_user(
            request.user,
            self.get_notification_organization(),
        )
        notification = next(
            (item for item in notifications if item.pk == pk),
            None,
        )
        if notification is None:
            raise Http404

        status, _ = UserNotificationStatus.objects.get_or_create(
            user=request.user,
            notification=notification,
        )
        if not status.is_dismissed:
            status.is_dismissed = True
            status.save(update_fields=["is_dismissed", "updated_at"])
        if self.platform_scope:
            return redirect("platform_admin:notification_list")
        return redirect("notification_list")


class PlatformNotificationDismissView(SuperuserRequiredMixin, NotificationDismissView):
    platform_scope = True

    def get_notification_organization(self):
        return None


class NotificationUnreadCountView(LoginRequiredMixin, View):
    def get(self, request):
        organization = getattr(request, "organization", None)
        notifications = visible_notifications_for_user(request.user, organization)
        action_items = visible_action_items_for_user(request.user, organization)
        unread_count = sum(
            not notification.is_seen for notification in notifications
        ) + sum(not action_item.is_completed for action_item in action_items)
        return JsonResponse({"unread_count": unread_count})


class NotificationBadgeView(LoginRequiredMixin, View):
    def get(self, request):
        organization = getattr(request, "organization", None)
        notifications = visible_notifications_for_user(request.user, organization)
        action_items = visible_action_items_for_user(request.user, organization)
        unread_count = sum(
            not notification.is_seen for notification in notifications
        ) + sum(not action_item.is_completed for action_item in action_items)
        return JsonResponse(
            {
                "unread_count": unread_count,
                "notifications": [
                    {
                        "id": notification.pk,
                        "title": notification.title,
                        "message": notification_message_text(notification)[:100]
                        + (
                            "..."
                            if len(notification_message_text(notification)) > 100
                            else ""
                        ),
                        "type": notification.notification_type,
                        "is_seen": notification.is_seen,
                    }
                    for notification in notifications[:5]
                ],
            }
        )


class OrganizationLeadMentorRequiredMixin(LeadMentorRequiredMixin):
    def dispatch(self, request, *args, **kwargs):
        if getattr(request, "organization", None) is None:
            raise Http404
        return super().dispatch(request, *args, **kwargs)


class NotificationCreateView(
    LoginRequiredMixin,
    OrganizationLeadMentorRequiredMixin,
    FormView,
):
    form_class = NotificationForm
    template_name = "programs/notification_form.html"
    success_url = reverse_lazy("notification_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["scope"] = "tenant"
        return kwargs

    def form_valid(self, form):
        notification = form.save(
            organization=self.request.organization,
            created_by=self.request.user,
        )
        if form.cleaned_data.get("send_email"):
            send_notification_notice(notification, record=notification)
        return super().form_valid(form)


class PlatformNotificationCreateView(SuperuserRequiredMixin, FormView):
    form_class = NotificationForm
    template_name = "programs/notification_form.html"
    success_url = reverse_lazy("platform_admin:notification_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["scope"] = "platform"
        return kwargs

    def form_valid(self, form):
        if "preview_banner" in self.request.POST:
            if not form.cleaned_data["banner_text"]:
                form.add_error("banner_text", "Enter banner text to preview it.")
                return self.form_invalid(form)
            return self.render_to_response(
                self.get_context_data(
                    form=form, banner_preview=form.cleaned_data["banner_text"]
                )
            )
        notification = form.save(organization=None, created_by=self.request.user)
        if form.cleaned_data.get("send_email"):
            send_notification_notice(notification, record=notification)
        return super().form_valid(form)


class NotificationManagementContextMixin:
    template_name = "programs/notification_management_list.html"
    platform_scope = False

    def get_notifications(self):
        raise NotImplementedError

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        notifications = self.get_notifications()
        for notification in notifications:
            notification.display_message = notification_message_for_display(
                notification
            )
        context["notifications"] = notifications
        context["platform_scope"] = self.platform_scope
        return context


class NotificationManagementListView(
    LoginRequiredMixin,
    OrganizationLeadMentorRequiredMixin,
    NotificationManagementContextMixin,
    TemplateView,
):
    def get_notifications(self):
        organization = self.request.organization
        return (
            Notification.objects.for_organization(organization)
            .filter(
                organization=organization,
                is_platform_wide=False,
                is_active=True,
            )
            .select_related("created_by", "organization")
        )


class PlatformNotificationManagementListView(
    SuperuserRequiredMixin,
    NotificationManagementContextMixin,
    TemplateView,
):
    platform_scope = True

    def get_notifications(self):
        return Notification.objects.filter(
            organization__isnull=True,
            is_platform_wide=True,
            is_active=True,
        ).select_related("created_by")


class NotificationWithdrawalMixin:
    platform_scope = False
    success_url_name = "notification_management"

    def get_notification_queryset(self):
        organization = self.request.organization
        return Notification.objects.for_organization(organization).filter(
            organization=organization,
            is_platform_wide=False,
            is_active=True,
        )

    def post(self, request, pk):
        notification = get_object_or_404(self.get_notification_queryset(), pk=pk)
        notification.is_active = False
        notification.save(update_fields=["is_active", "updated_at"])
        return redirect(self.success_url_name)


class NotificationWithdrawView(
    LoginRequiredMixin,
    OrganizationLeadMentorRequiredMixin,
    NotificationWithdrawalMixin,
    View,
):
    pass


class PlatformNotificationWithdrawView(
    SuperuserRequiredMixin,
    NotificationWithdrawalMixin,
    View,
):
    platform_scope = True
    success_url_name = "platform_admin:notification_management"

    def get_notification_queryset(self):
        return Notification.objects.filter(
            organization__isnull=True,
            is_platform_wide=True,
            is_active=True,
        )
