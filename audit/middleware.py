import pghistory.middleware
from django.conf import settings
from django.db import connection

from GoSAdminPortal.client_ip import get_client_ip


class AuditContextMiddleware:
    """Store the active request in thread-local storage so signal handlers
    (which receive no ``request`` argument) can attribute audit events to the
    current actor. Wrapped in ``try/finally`` so the context never leaks
    between requests."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from .context import clear_current_request, set_current_request

        set_current_request(request)
        try:
            return self.get_response(request)
        finally:
            clear_current_request()


class AuditHistoryMiddleware(pghistory.middleware.HistoryMiddleware):
    """
    Extends pghistory's built-in HistoryMiddleware to attach the current
    user ID, client IP, and session key to every pghistory Context created
    during a request.  This metadata is stored alongside every
    trigger-captured model change event automatically.
    """

    def __call__(self, request):
        if connection.vendor != "postgresql" or self._is_file_path(request.path):
            return self.get_response(request)
        return super().__call__(request)

    @staticmethod
    def _is_file_path(path):
        """True for media/static paths.

        File requests do no model writes, so there is no audit context to
        capture — and building one would read request.user/session from the
        DB, which concurrent photo loads must not do (that pattern exhausted
        Postgres connection slots in production).
        """
        for prefix in (settings.MEDIA_URL, settings.STATIC_URL):
            if prefix and path.startswith(prefix):
                return True
        return False

    def get_context(self, request) -> dict:
        context = super().get_context(request)

        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            context["user_id"] = user.pk

        context["ip_address"] = get_client_ip(request) or ""

        try:
            context["session_id"] = request.session.session_key or ""
        except AttributeError:
            context["session_id"] = ""

        return context
