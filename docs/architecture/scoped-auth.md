# Scoped Login and Account Identity

Scoped login is active. `SCOPED_AUTH_ROUTES_ENABLED = True` in
`momentum/settings.py` enables the tenant and platform login routes, the
host-bound session guard, and the legacy allauth-route lockdown together. This
is a code setting, not an environment variable.

## Login identity and scope

`AccountOwnership` assigns a user to one organization or explicitly to the
platform (`organization_id=None`). A missing ownership row means unassigned,
not platform-owned. Tenant login uses the verified
`AccountOwnership.login_email` for that organization; platform login uses the
platform-owned address. Login never falls back to `User.email`, profile contact
addresses, or allauth email records. A user cannot authenticate in a different
scope just because an address matches.

Tenant accounts require an active membership in an active organization and
cannot be superusers. Platform accounts must be superusers. Same-scope
identity collisions fail closed. Ownership is created through reviewed
assignment/backfill, an invitation or eligible first-login profile bootstrap,
or platform-account preparation; matching an existing account by email does
not transfer ownership.

## Entry points and sessions

- Tenant members use `/login/` on their organization's active host.
  `/tenant-login/` remains a compatibility alias.
- Platform superusers use `/platform-admin/login/` on the root platform host.
- Tenant and platform logout routes are POST-only. Legacy allauth routes under
  `/accounts/` are unavailable; Django admin remains limited to an authenticated
  platform session.

Login challenges are hashed and bound to the exact host, scope, session, and
account identity. They expire after ten minutes and allow at most five
verification attempts. Successful verification rechecks account status,
ownership, membership, and login-address policy before creating a session.
Unknown accounts, cross-scope addresses, and delivery failures receive a
generic public response.

The session is bound to the host and organization or platform account using a
keyed digest of the login identity, not the address itself. The guard checks
the binding and active membership on each authenticated request. A changed
login identity invalidates the old binding. Session and CSRF cookies are
host-only; an unbound session must authenticate again.

## Invitations, profile bootstrap, and recovery

A valid Lead Mentor invitation may create a new tenant-owned account after a
code is verified at the invitation address. Eligible unlinked student or
active Adult profiles may also bootstrap a tenant account after verification
of their recorded contact address. Existing accounts are never linked by
email. Profile eligibility, organization policy, same-organization address
collisions, and ownership are rechecked before creation.

Login-address recovery is a separate, audited flow. Self-service requires a
bound session and a code sent to the existing verified address. Staff-assisted
requests require a different authorized reviewer. A target with an active
Lead Mentor membership requires platform-superuser approval and a 24-hour
notice period; platform accounts and cross-organization cases require platform
review. A second code verifies control of the proposed address before the
change. Old and new addresses are retained only in encrypted audit details.

## Delivery, rate limits, and audit

Scoped login and recovery trust only the `CF-Connecting-IP` header for
production rate limits. Missing or invalid values fail closed; there is no
fallback to `REMOTE_ADDR` or another forwarding header. The local-only
`LOCAL_LOGIN_IP_ENABLED` option accepts direct loopback requests only and is
rejected in production and on Render.

Challenges use shared database-backed limits: five requests per normalized
address per hour and 20 per client IP per minute. Login codes must use an
approved sender for the tenant or the configured platform sender. Console,
file, and redirect mail backends can expose codes and are not production
delivery.

Authentication outcomes are operational logs, not audit records. Logs omit
addresses, codes, IPs, session keys, and challenge IDs; timing and eligibility
outcomes may still disclose information, so restrict log access and retention.
Ownership changes, recovery, login, and logout preserve their established audit
events.

## Operations and tests

Use Platform Admin readiness and account-ownership tools before repairing
accounts. `backfill_account_ownership` previews by default; follow
`docs/operations.md` before applying it or other account repairs. Never infer
identity from a matching profile address or seed verified state from
`User.email`.

Authenticated Django tests should use
`momentum.tests.scoped_auth.scoped_login(client, user, ...)` or
`ScopedAuthTestMixin.login_as(...)`. Keep explicit tests for denied scope,
unbound sessions, and cross-organization access.
