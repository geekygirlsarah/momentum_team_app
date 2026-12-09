"""Staged reserved-address challenge issuance; no delivery or verification."""

import json
import secrets
import uuid

from django.utils import timezone
from django.utils.crypto import salted_hmac

from organizations.login_challenge import CHALLENGE_TTL, IssuedChallenge, _scope
from organizations.login_rate_limit import consume_login_issue_limits
from organizations.models import ReservedLoginChallenge
from organizations.reserved_login_lookup import (
    find_organization_login_address,
    find_platform_login_address,
)


def _digest(purpose, value):
    return salted_hmac(
        "organizations.reserved_login_challenge." + purpose,
        value,
        algorithm="sha256",
    ).hexdigest()


def _identity_digest(address):
    identity = (
        address.pk,
        address.ownership_id,
        address.organization_id,
        address.kind,
        address.email,
        address.email_key,
        address.is_replacement,
    )
    return _digest(
        "identity", json.dumps(identity, ensure_ascii=True, separators=(",", ":"))
    )


def issue_reserved_challenge(request, email, *, client_ip):
    """Issue a host/session-bound candidate challenge without sending email."""
    host, organization_id, organization, session_key = _scope(request)
    normalized = consume_login_issue_limits(email, client_ip)
    address = (
        find_organization_login_address(normalized, organization)
        if organization is not None
        else find_platform_login_address(normalized)
    )
    challenge_id = uuid.uuid4()
    code = f"{secrets.randbelow(1000000):06d}"
    ReservedLoginChallenge.objects.create(
        id=challenge_id,
        address=address,
        organization_id_snapshot=organization_id,
        host=host,
        session_digest=_digest("session", session_key),
        identity_digest=(
            _identity_digest(address)
            if address is not None
            else _digest("unknown", str(challenge_id))
        ),
        code_digest=_digest("code", f"{challenge_id}:{code}"),
        expires_at=timezone.now() + CHALLENGE_TTL,
    )
    return IssuedChallenge(
        challenge_id, code, address.email if address is not None else None
    )
