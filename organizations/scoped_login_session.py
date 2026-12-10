"""Staged code-to-session completion; not connected to any route."""

from django.contrib.auth import SESSION_KEY, login, logout
from django.core.exceptions import PermissionDenied

from organizations.login_challenge import _verify_challenge
from organizations.scoped_auth_session import bind_authenticated_session


def complete_scoped_login(request, challenge_id, code):
    """Consume a code, then create and bind a Django session."""
    if request.user.is_authenticated or SESSION_KEY in request.session:
        raise PermissionDenied("An authenticated session cannot be replaced here.")
    verified = _verify_challenge(request, challenge_id, code)
    if verified is None:
        return False
    login(request, verified.user, backend="django.contrib.auth.backends.ModelBackend")
    try:
        bind_authenticated_session(request, expected_identity=verified.identity)
    except PermissionDenied:
        logout(request)
        raise
    return True
