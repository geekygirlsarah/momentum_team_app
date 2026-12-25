"""URL routing for Platform Administration Dashboard."""

from django.urls import path

from programs.views.notifications import (
    PlatformNotificationCreateView,
    PlatformNotificationDismissView,
    PlatformNotificationListView,
    PlatformNotificationManagementListView,
    PlatformNotificationMarkAsReadView,
    PlatformNotificationWithdrawView,
)
from programs.views.support import PlatformSupportQueueView, PlatformSupportTicketView

from . import platform_repair_views as repair_views
from . import platform_views as views
from .email_domain_views import PlatformEmailSendingDomainActionView
from .ingress_ip_probe import IngressIPProbeView
from .login_email_recovery_views import PlatformLoginEmailRecoveryView
from .platform_account_transition_views import (
    ConvertTenantAccountView,
    PreparePlatformAccountView,
)
from .platform_auth_views import PlatformLoginView, PlatformLogoutView

app_name = "platform_admin"

urlpatterns = [
    path("login/", PlatformLoginView.as_view(), name="login"),
    path("logout/", PlatformLogoutView.as_view(), name="logout"),
    path(
        "login-email-recovery/",
        PlatformLoginEmailRecoveryView.as_view(),
        name="login_email_recovery",
    ),
    path("", views.PlatformDashboardView.as_view(), name="dashboard"),
    path(
        "announcements/",
        PlatformNotificationListView.as_view(),
        name="notification_list",
    ),
    path(
        "announcements/manage/",
        PlatformNotificationManagementListView.as_view(),
        name="notification_management",
    ),
    path(
        "announcements/<int:pk>/dismiss/",
        PlatformNotificationDismissView.as_view(),
        name="notification_dismiss",
    ),
    path(
        "announcements/<int:pk>/withdraw/",
        PlatformNotificationWithdrawView.as_view(),
        name="notification_withdraw",
    ),
    path(
        "announcements/<int:pk>/read/",
        PlatformNotificationMarkAsReadView.as_view(),
        name="notification_mark_read",
    ),
    path(
        "announcements/new/",
        PlatformNotificationCreateView.as_view(),
        name="notification_create",
    ),
    path(
        "notifications/",
        PlatformNotificationListView.as_view(),
        name="notification_list_legacy",
    ),
    path(
        "notifications/manage/",
        PlatformNotificationManagementListView.as_view(),
        name="notification_management_legacy",
    ),
    path(
        "notifications/<int:pk>/dismiss/",
        PlatformNotificationDismissView.as_view(),
        name="notification_dismiss_legacy",
    ),
    path(
        "notifications/<int:pk>/withdraw/",
        PlatformNotificationWithdrawView.as_view(),
        name="notification_withdraw_legacy",
    ),
    path(
        "notifications/<int:pk>/read/",
        PlatformNotificationMarkAsReadView.as_view(),
        name="notification_mark_read_legacy",
    ),
    path(
        "notifications/new/",
        PlatformNotificationCreateView.as_view(),
        name="notification_create_legacy",
    ),
    # Organizations Management
    path(
        "organizations/",
        views.PlatformOrganizationListView.as_view(),
        name="organization_list",
    ),
    path(
        "organizations/new/",
        views.PlatformOrganizationCreateView.as_view(),
        name="organization_create",
    ),
    path(
        "organizations/<int:pk>/",
        views.PlatformOrganizationDetailView.as_view(),
        name="organization_detail",
    ),
    path(
        "organizations/<int:pk>/edit/",
        views.PlatformOrganizationUpdateView.as_view(),
        name="organization_update",
    ),
    path(
        "organizations/<int:pk>/toggle-status/",
        views.PlatformOrganizationToggleStatusView.as_view(),
        name="organization_toggle_status",
    ),
    path(
        "organizations/<int:pk>/domains/<int:domain_pk>/",
        views.PlatformOrganizationDomainActionView.as_view(),
        name="organization_domain_action",
    ),
    path(
        "organizations/<int:pk>/email-domains/<int:domain_pk>/",
        PlatformEmailSendingDomainActionView.as_view(),
        name="organization_email_domain_action",
    ),
    path(
        "organizations/<int:pk>/domain-recoveries/<int:recovery_pk>/",
        views.PlatformOrganizationDomainRecoveryActionView.as_view(),
        name="organization_domain_recovery_action",
    ),
    path(
        "organizations/<int:pk>/members/add/",
        views.PlatformOrganizationMemberAddView.as_view(),
        name="organization_member_add",
    ),
    path(
        "organizations/<int:pk>/members/<int:member_id>/edit/",
        views.PlatformOrganizationMemberUpdateView.as_view(),
        name="organization_member_update",
    ),
    path(
        "organizations/<int:pk>/members/<int:member_id>/delete/",
        views.PlatformOrganizationMemberDeleteView.as_view(),
        name="organization_member_delete",
    ),
    path(
        "organizations/<int:pk>/switch-context/",
        views.PlatformSwitchContextView.as_view(),
        name="organization_switch_context",
    ),
    # Metrics & Health
    path("metrics/", views.PlatformMetricsView.as_view(), name="metrics"),
    path("health/", views.PlatformHealthCheckView.as_view(), name="health"),
    path("ingress-ip-probe/", IngressIPProbeView.as_view(), name="ingress_ip_probe"),
    # Support Tools & Users
    path("users/", views.PlatformUserSupportView.as_view(), name="user_support"),
    path(
        "users/account-readiness/",
        views.PlatformAccountReadinessView.as_view(),
        name="account_readiness",
    ),
    path(
        "users/account-readiness/platform-account/",
        PreparePlatformAccountView.as_view(),
        name="prepare_platform_account",
    ),
    path(
        "users/<int:pk>/convert-tenant/",
        ConvertTenantAccountView.as_view(),
        name="convert_tenant_account",
    ),
    path(
        "users/account-readiness/profiles/<str:profile_type>/<int:pk>/",
        views.PlatformReadinessProfileView.as_view(),
        name="readiness_profile",
    ),
    path(
        "users/disconnected-accounts/",
        views.PlatformDisconnectedAccountsView.as_view(),
        name="disconnected_accounts",
    ),
    path(
        "users/<int:pk>/investigate/",
        views.PlatformUserInvestigationView.as_view(),
        name="investigate_user",
    ),
    path(
        "users/profiles/<str:profile_type>/<int:pk>/investigate/",
        views.PlatformProfileInvestigationView.as_view(),
        name="investigate_profile",
    ),
    path(
        "users/profiles/<str:profile_type>/<int:pk>/link/",
        views.PlatformProfileLinkView.as_view(),
        name="link_profile",
    ),
    path(
        "users/<int:pk>/retire/",
        views.PlatformRetireUserView.as_view(),
        name="retire_user",
    ),
    path(
        "users/<int:pk>/clear-legacy-groups/",
        views.PlatformClearLegacyGroupsView.as_view(),
        name="clear_legacy_groups",
    ),
    path(
        "users/<int:pk>/merge/",
        repair_views.PlatformAccountMergeView.as_view(),
        name="merge_user",
    ),
    path(
        "users/duplicate-parents/",
        repair_views.PlatformDuplicateParentsView.as_view(),
        name="duplicate_parents",
    ),
    path(
        "users/duplicate-parents/merge/",
        repair_views.PlatformParentMergeView.as_view(),
        name="merge_parents",
    ),
    path(
        "users/disassociated-parents/",
        repair_views.PlatformDisassociatedParentsView.as_view(),
        name="disassociated_parents",
    ),
    path(
        "users/disassociated-parents/<int:application_pk>/<str:slot>/link/",
        repair_views.PlatformParentRelinkView.as_view(),
        name="relink_parent",
    ),
    path(
        "users/membership-gaps/",
        repair_views.PlatformMembershipGapsView.as_view(),
        name="membership_gaps",
    ),
    path(
        "users/membership-gaps/<str:profile_type>/<int:pk>/",
        repair_views.PlatformMembershipGapsView.as_view(),
        name="membership_gap",
    ),
    path(
        "users/duplicate-students/",
        repair_views.PlatformDuplicateStudentsView.as_view(),
        name="duplicate_students",
    ),
    path(
        "users/unbacked-memberships/",
        repair_views.PlatformUnbackedMembershipsView.as_view(),
        name="unbacked_memberships",
    ),
    path(
        "users/unbacked-memberships/<int:pk>/deactivate/",
        repair_views.PlatformMembershipDeactivateView.as_view(),
        name="deactivate_membership",
    ),
    path(
        "users/address-conflicts/",
        repair_views.PlatformAddressConflictsView.as_view(),
        name="address_conflicts",
    ),
    path(
        "users/legacy-groups/",
        repair_views.PlatformLegacyGroupAccountsView.as_view(),
        name="legacy_group_accounts",
    ),
    path(
        "users/abandoned/",
        repair_views.PlatformAbandonedAccountsView.as_view(),
        name="abandoned_accounts",
    ),
    path(
        "users/<int:pk>/ownership/",
        views.PlatformAccountOwnershipView.as_view(),
        name="account_ownership",
    ),
    path(
        "users/<int:pk>/toggle-status/",
        views.PlatformUserToggleStatusView.as_view(),
        name="user_toggle_status",
    ),
    # Impersonation
    path(
        "impersonate/stop/",
        views.PlatformStopImpersonationView.as_view(),
        name="impersonate_stop",
    ),
    path(
        "impersonate/authorize/<uuid:handoff_id>/",
        views.PlatformImpersonationAuthorizeView.as_view(),
        name="impersonation_authorize",
    ),
    path(
        "impersonate/<int:pk>/",
        views.PlatformImpersonateUserView.as_view(),
        name="impersonate_user",
    ),
    # Audit Logs Explorer
    path("audit/", views.PlatformAuditLogView.as_view(), name="audit_logs"),
    path(
        "email-delivery-quarantine/",
        views.PlatformEmailDeliveryQuarantineView.as_view(),
        name="email_delivery_quarantine",
    ),
    path("support/", PlatformSupportQueueView.as_view(), name="support_queue"),
    path(
        "support/<int:pk>/",
        PlatformSupportTicketView.as_view(),
        name="support_ticket",
    ),
]
