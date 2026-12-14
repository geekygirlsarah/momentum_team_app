from organizations.scoped_auth_views import ScopedLoginView, ScopedLogoutView


class PlatformLoginView(ScopedLoginView):
    scope = "platform"
    login_url_name = "platform_admin:login"
    logout_url_name = "platform_admin:logout"
    default_success_url_name = "platform_admin:dashboard"
    scope_label = "platform"


class PlatformLogoutView(ScopedLogoutView):
    scope = "platform"
    login_url_name = "platform_admin:login"
    logout_url_name = "platform_admin:logout"
    default_success_url_name = "platform_admin:login"
