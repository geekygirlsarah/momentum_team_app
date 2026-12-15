from organizations.scoped_auth_views import ScopedLoginView, ScopedLogoutView


class TenantLoginView(ScopedLoginView):
    scope = "tenant"
    login_url_name = "tenant_login"
    logout_url_name = "tenant_logout"
    default_success_url_name = "profile_dashboard"
    scope_label = "organization"


class TenantLogoutView(ScopedLogoutView):
    scope = "tenant"
    login_url_name = "tenant_login"
    logout_url_name = "tenant_logout"
    default_success_url_name = "tenant_login"
