# Multi-Tenant Organization Architecture

This document describes the multi-tenant architecture and tenant-isolation invariants in Momentum.

## Overview

The multi-tenant architecture supports multiple organizations (teams/programs) within a single database instance while guaranteeing strict data isolation, configurable settings, per-tenant permissions, and independent branding.

The multi-tenant implementation spans seven structured phases:
1. **Foundation Models**: `Organization` and `OrganizationSettings`.
2. **Query Scoping & Managers**: `OrganizationQuerySet` and `OrganizationManager`.
3. **View & Form Integration**: `OrganizationScopeMixin` and `OrganizationFormMixin`.
4. **Per-Tenant Configuration**: Dynamic `OrganizationSettings` with dot-access.
5. **Scoped Permissions**: Tenant-aware `RolePermission` and permission helpers.
6. **Membership & Routing**: `UserOrganizationMembership`, `OrganizationInvitation`, and dynamic domain routing.
7. **Platform Administration**: `SuperuserRequiredMixin`, Organization Health Diagnostics, Platform Metrics, User Support, Impersonation, and Cross-Tenant Audit Logging.

---

## Core Models (`organizations/models.py`)

### `Organization`
Represents an independent tenant in the platform.
- `name`: Organization display name (e.g., "Robotics Club").
- `subdomain`: Unique team subdomain (e.g., `"robotics-club"` routes `robotics-club.momentumteam.app`). Migration `0029_single_portal_address` removed the former optional alias, and `0030_rename_organization_slug_subdomain` renamed the retained `slug` field to `subdomain` without changing values.
- `is_active`: Boolean flag indicating if the organization is active.
- `settings`: JSONField storing organization-specific configuration overrides.

Historical migration `0002_seed_gos_organization` seeded Girls of Steel. No organization is implicitly selected for real requests; hostname resolution uses organization records and domain claims.

### Account ownership and scoped login

**Current state.** Scoped, per-organization login is implemented, tested, and
switched on by the single `SCOPED_AUTH_ROUTES_ENABLED` setting, which enables
the scoped routes, the scoped session guard, and the legacy allauth lockdown
together. Until that setting is true, the global allauth code login remains the
live path and is not tenant-scoped. After cutover, an account can sign in only
through its own organization's host (or the root domain for platform accounts)
using its `AccountOwnership.login_email`; addresses are never matched across
organizations. The modules `tenant_login_code`, `tenant_login_forms`,
`reserved_login_lookup`, `reserved_login_challenge`, and
`login_address_reservation` are earlier experiments that are not connected to
any route. Operator cutover steps are in `docs/operations.md`.

`AccountOwnership` is the identity foundation for the separate-account
authentication model. A row associates one user with one organization, or
explicitly with the platform when its organization is null. A missing row means
unassigned, not platform-owned. Organization deletion is blocked while an
account ownership row references it. Multiple users may have the same User
email; this table does not change allauth's email uniqueness constraints.

The schema migration creates no ownership rows and makes no changes to existing
accounts. Scoped authentication and recovery consult this table; the global
allauth login does not, so it is not evidence that tenant isolation is active
until the cutover setting is enabled. Rows are created by platform-reviewed
assignment, `backfill_account_ownership`, invitation or profile bootstrap, and
platform account preparation.

The account lookup in `organizations.account_lookup` requires an
explicit tenant or platform entry point and uses only
`AccountOwnership.login_email`; it never falls back to User email, profile
contacts, or allauth aliases. Tenant accounts must have an active local
membership, belong to an active organization, and not be a superuser, while
platform accounts must be superusers. Same-scope collisions fail closed. The
lookup is used by the scoped challenge and login services. Reviewed initial
ownership assignment and first-address code verification are implemented, as
are host-bound sessions, session guarding, recovery, and audited support
handoff. The scoped routes are disabled until cutover; every active member
needs a tenant `AccountOwnership` login address before then or they cannot
sign in afterward.

`OrganizationInvitation.matches_user()` and `OrganizationInvitation.accept()`
require a verified, normalized `AccountOwnership.login_email` for the exact
invitation organization. They do not use `User.email`, allauth email records,
or profile contacts. With scoped routes disabled, anonymous users continue to
the live allauth login. When scoped routes are enabled, a valid Lead Mentor
invitation from an active local Lead Mentor or platform superuser can bootstrap
a **new** tenant-owned account after a code sent to the invitation address is
verified. No second invitation reviewer is required. The code is bound to the
invitation, host and browser session; acceptance, identity verification,
membership and audit records are transactional. An existing account is never
linked by email: an existing tenant account must instead sign in and accept.
Other invitation roles continue through scoped login. These checks do not make
the pre-cutover allauth login tenant-scoped.

Scoped tenant login can also bootstrap an account for one complete,
unlinked student or active parent, mentor, or alumni profile after its
recorded contact address receives and verifies a code. It does not link an
existing account by email. A matching address on another local profile,
including an incomplete or already-linked profile, blocks this bootstrap;
the same address in a different organization does not. Profile eligibility,
local address policy, collisions, and the original profile snapshot are
rechecked before account creation. The resulting scoped identity, membership,
profile link, and audit records are created transactionally, and the session
is bound to the tenant host. Disabled, inactive-only, graduated, and draft
profiles cannot bootstrap.

Migration `organizations.0027_first_login_profile_coordination` installs
PostgreSQL profile-write coordination triggers, including for bulk and direct
SQL writes. They operate even while scoped routes are disabled; a first-login
verification holds an exclusive organization-specific advisory lock, while
profile writes hold a shared lock. Conflicting transactions may wait or be
aborted by PostgreSQL's deadlock detector. SQLite uses its database-wide write
lock instead. This does not resolve historical duplicates, and unsupported
database engines fail closed. Profile matching scans contact addresses in the
tenant with Python casefolding to detect Unicode-equivalent addresses; account
issuance remains rate-limited. Existing scoped challenge retention and session
expiry apply.

Platform readiness tools can correct profile contact emails without modifying
existing account ownership, login addresses, or recovery. The
`prepare_platform_account` command prepares a new platform-owned superuser with
an unverified initial login address. Converting a combined superuser into a
tenant account preserves the
original user and team references and requires scoped authentication, a
separate verified platform session, explicitly reviewed inputs, a single
organization's memberships and profiles, and a quiescence confirmation. It
removes Django staff and superuser status and never moves references by email.
Both steps are audited.

`assign_account_ownership` assigns one existing non-superuser account an
initial tenant login address after checking that all of its memberships and
profiles belong to that organization, the organization email policy, and
same-scope conflicts. `backfill_account_ownership` previews (by default) or
applies that command for every active non-superuser member of one organization
who lacks a login address. It uses only the member's single verified allauth
address (or its single verified primary address when there are several), never
User or profile email, and skips addresses held by any other account. Skipped
members are reported by ID and reason for manual review; superusers are always
skipped because they need conversion or a separate platform account. Assigned
addresses are unverified until the member's first scoped login code succeeds.

Invitation verification challenges store hashed codes and session bindings,
the request host, and a reference to the invitation. Codes expire after ten
minutes and permit five attempts. Like other login challenges, records are not
automatically purged; deleting an invitation cascades to its challenges.
Challenge metadata may therefore remain indefinitely while its invitation is
retained. Rate limits use the trusted client-IP resolver described below.

`organizations.scoped_auth_views` provides separate tenant and platform login
and logout controllers. Tenant login is available only on an active tenant host;
platform login is available only on the root platform domain and selects
platform ownership. The controllers use `organizations.scoped_login_forms`,
`request_scoped_login_code`, and scoped login completion services, so codes and
sessions are bound to the exact host and account scope. They do not authenticate
by password or use allauth's global OTP stage. Unknown accounts,
cross-scope addresses, and delivery failures receive generic public responses;
login requests use post/redirect/get, and `next` redirects are limited to the
current host. Every well-formed request, including a rate-limited or
undelivered one, gets the same redirect and code-entry form. Each new code
request discards the session's pending login, even if the request fails. Logout
is POST-only and can safely end an unbound legacy session.

The routes `/login/` (with `/tenant-login/` retained as a compatibility alias),
`/tenant-logout/`, `/platform-admin/login/`, and `/platform-admin/logout/` are
registered but return 404 while
`SCOPED_AUTH_ROUTES_ENABLED` is false, and the allauth routes remain live at
`/accounts/`. The scoped session guard, recovery views, and audited
support-handoff binding are integrated and tested and are enabled by the same
setting. The cutover uses a separate URL configuration without allauth routes.
Legacy login GETs redirect to the appropriate scoped entrypoint; other allauth
requests and Django admin password-login POSTs are rejected. Django admin
remains available to an eligible bound platform session. Scoped logout uses
CSRF-protected POSTs, and an unbound session must sign out and authenticate
again. The scoped URL configuration and routing middleware change together;
the flag is hard-coded false in settings until the cutover.
Render support states that public requests pass through Cloudflare, which
rejects client-supplied `CF-Connecting-IP` values and applies that header, while
private-network requests omit it. Scoped login and recovery use only this
header for rate limiting; absent or invalid values fail closed, with no
fallback to `REMOTE_ADDR`, `X-Forwarded-For`, or another header. The operator
verified this on the deployed service: the platform-admin ingress probe matched
the known client IP, and a request carrying a forged header received Cloudflare
error 1000. Re-verify if a custom domain or any ingress that bypasses
Cloudflare is added.

`organizations.tenant_login_forms` contains allauth-derived forms from an
earlier staging path and is not used by the scoped controllers. The controllers
use `organizations.scoped_login_forms` so they do not enter allauth's global
OTP or lookup flow. Do not use the allauth-derived forms as a substitute for
the scoped entrypoints.

The earlier code-request view and confirmation wrapper in
`organizations.tenant_login_code` bind a pending code to the validated host and
organization or platform scope, but are not used by the current scoped
controllers. Those controllers call the shared scoped challenge and delivery
services directly, then establish a host-bound session only after successful
code verification. Do not wire the older wrapper alongside the current flow.

The additive `AccountOwnership.login_email` and `login_email_key` fields and
`organizations.login_identity` lookup are the beginning of a separate
authentication identity. Both fields are nullable and are not populated by the
migration; they are independent of User email, profile contacts, and allauth
addresses. The address retains the delivery spelling; the separate key is
for matching and must never be substituted as a delivery address. Database
constraints require the two fields together and reject duplicate keys in the
same organization or platform scope. Keys must be nonblank,
database-lowercase, and space-trimmed. Writers must validate the address and
derive its key with `normalize_login_email`, which uses Unicode casefolding;
the database does not verify that the key corresponds to the address or enforce
full Unicode casefolding, particularly on SQLite. Direct database writes
bypass those application invariants. The lookup uses only the key and the
existing active account, ownership, and membership rules; it never falls back
to User email or allauth aliases. It denies a same-scope collision with any
current or pending reserved address, including one owned by the same user or an
inactive account. The login challenge rechecks this before consumption, and
the session binding and guard also deny such collisions.

An address stored here is not evidence that the account holder controls it
until `login_email_verified_at` is set by a successful scoped login code; the
session binding requires that timestamp. SQLite and PostgreSQL support the
partial unique constraints used
here; any other database backend must be checked for equivalent enforcement
before deployment.

`organizations.login_email_recovery` is connected to default-off tenant and
platform recovery views. Self-service begins only from the user's authenticated,
bound scoped session and consumes a fresh challenge sent to the existing
verified login address. Staff-assisted recovery is requested by an active Lead
Mentor in the target organization or an active platform superuser on the root
domain; a different authorized account must review it, and no requester may
review their own request. Recovery for a target with an active Lead Mentor
membership requires approval from a platform superuser on the root domain,
sends a notice to the existing login address, and withholds replacement-code
issuance for 24 hours.
Other tenant accounts may be reviewed by a different active Lead Mentor in the
same organization or a platform superuser on the root domain. Platform accounts
and cross-organization cases require a platform superuser. The application
prevents the same account from requesting and approving, but cannot prove that
separate accounts are controlled by separate people; genuine independent human
review remains an operational requirement.

Both paths require a second code to the proposed address before changing
`AccountOwnership.login_email`; the code is hashed, expires after ten minutes,
is limited to five attempts, and is bound to the exact host, scope, session, and
recovery-request identity. Recovery requests expire after seven days. Code
issuance and the delivery wrapper require database autocommit; delivery uses
the configured OTP mailer and consumes a challenge after failure without
logging the address or code. Completion atomically updates the normalized
identity and verification timestamp, writes `LOGIN_ADDRESS_REPLACED`, and
stores old/new addresses only in the encrypted audit-detail record. The
identity change invalidates sessions bound to the old identity. Recovery routes
are registered but remain unavailable while `SCOPED_AUTH_ROUTES_ENABLED` is
false; no recovery email is sent unless an operator enables that gated flow.
The views call the existing service, preserve its reviewer boundaries, and use
the trusted ingress client-IP resolver.

`organizations.login_email_policy` enforces the organization-required login
email settings across scoped tenant authentication. It evaluates every active
local role, with Lead Mentors using the Mentor setting, and applies the strictest
requirement. If a requirement is enabled but the organization email facility or
domain is missing, it denies the address. The check runs when a login challenge
is issued and consumed and when the scoped session is bound; it also applies to
initial-address assignment/conversion, Lead Mentor invitation bootstrap, and
replacement addresses in account recovery. `Organization.is_org_email()` also
accepts configured subdomains. The policy does not establish mailbox control
or identity ownership: initial addresses still require code verification, and
existing accounts must use their verified `AccountOwnership.login_email`.
The live allauth routes remain unchanged while scoped routes are disabled.

`ScopedLoginAddress` and `organizations.login_address_reservation` are an
unconnected experiment for separate personal and organization login addresses.
The schema migration creates an empty table and does not backfill accounts.
An explicit owner can reserve one current address and one unverified replacement
per kind; a replacement requires an existing current address and does not
change it. Both current and replacement rows reserve their normalized address
within their tenant or platform scope. An initial reservation is also
unverified: it is not evidence of mailbox control. The service does not
authenticate, verify, promote, expire, or release addresses, authorize callers,
link profiles, or record audit events. Do not use it for production enrollment
or email changes. Future verification must atomically validate a challenge and
account eligibility before marking an initial address verified or promoting a
replacement, and must preserve disabled accounts and audit changes.

The database enforces slot uniqueness and, after migration `0021`, cross-store
scope uniqueness through `OrganizationLoginIdentityClaim` and
`PlatformLoginIdentityClaim`. Both legacy and reserved identities claim keys
in the appropriate table. The backfill stops on any same-scope overlap without
inferring identity or changing either source.
Database triggers maintain a claim for every legacy key and every current or
pending reserved address, including direct queryset and bulk writes; unique
constraints serialize competing claims. Source rows reference their claims
with deferred foreign keys so claims cannot be removed while in use. The
triggers repair stale source claim references on writes. Source model instances
created or changed in memory must be refreshed before reading their claim
reference. Claim keys duplicate the existing normalized login keys and must be
treated as sensitive; they are not audit history.

The database still cannot enforce that an address's organization matches its
owner, or that its key matches its validated email. The reservation service
derives these values from the locked owner and validated address, and rejects
pre-existing owner scope inconsistencies; direct writes and ownership changes
can bypass those checks. A coordinated cutover must address ownership changes
before either store is used for production authentication. `kind` is a slot
label, not proof of domain or permission: the role policy must be evaluated
independently. Pending replacements must not be usable for login before a
verified promotion. Never infer ownership from a matching profile address.

`organizations.reserved_login_lookup` is an unconnected, read-only candidate
lookup for these reservations. It selects only current addresses, including
unverified imported reservations, in the explicit tenant or platform scope.
It validates the address and owner scope, applies account eligibility and
local role email requirements, and fails closed if the same key appears in the
older identity store in that scope, even for the same owner or an inactive
account. It does not fall back to User email, profile contacts, or allauth.
Its result is only a candidate, not proof of verification or a login.
The per-scope claim constraints prevent new cross-store collisions after migration;
the lookup check remains defense in depth. Eligibility, policy, and identity
state can change after the lookup; future challenge consumption and session
binding need coordinated atomic rechecks. This lookup is not used by the
existing staged challenge, delivery, or session helpers and must not be
connected to live authentication independently.

`organizations.reserved_login_challenge.issue_reserved_challenge` is an
unconnected issuance-only primitive for current reserved addresses. It uses
the candidate lookup and shared issuance limits, and stores a separate
challenge with a keyed code digest and digests binding the saved address
identity and existing session, plus the exact host and scope. Unknown or
ineligible addresses get a challenge without a recipient or address link.
The new migration creates an empty challenge table; no data is backfilled.
The issuance primitive sends no email. The returned code and recipient
are sensitive and must not be logged. Issuance is not an authorization decision:
production consumption must recheck the complete identity, host, session,
scope, account activity, membership, email policy, and collision state; enforce
attempt and expiration limits and one-time consumption atomically; and ensure
appropriate transactional audit records before changing verification state.
The claim tables enforce cross-store uniqueness, but concurrent eligibility
changes, retention, delivery, and public endpoint protections still need review
before integrating this primitive.
Issuance must not run inside a transaction that rolls back shared rate limits
when validation or rate limiting fails.

`verify_reserved_challenge` is an unconnected test-only code-consumption
primitive. It reserves at most five attempts, locks and consumes the challenge
at most once, checks expiry and the original host and session, and rechecks the
address identity, ownership, account eligibility, role policy, and legacy-store
collision before returning address and ownership IDs. The identity digest also
binds the owned user; challenges issued before that user binding was added are
invalidated. Wrong, expired, changed, or ineligible challenges do not mark an
address verified. A successful result likewise does not verify or promote an
address, authenticate a user, or authorize a later operation.

`activate_reserved_challenge` is a separate staged transition. It supports
initial verification and an explicitly requested replacement challenge. It
locks the challenge and address, consumes the challenge, marks an initial
address verified or promotes the replacement, and writes
`LOGIN_ADDRESS_VERIFIED` or `LOGIN_ADDRESS_REPLACED` in the same transaction.
If the audit write fails, all address and challenge
changes roll back; failed-attempt counters remain reserved outside that
transaction. The challenge is consumed before any address mutation, so expiry
during activation cannot commit an unaudited address change. The event's
encrypted detail preserves the previous and new addresses, without putting
them in the ordinary audit payload or application logs. An initial verification
has no previous address. Details are retained indefinitely for now and are
visible in the platform-superuser audit admin; this does not automatically
restore an old address. It does not authenticate a user or create a session,
and it is not a public endpoint.

For activation, PostgreSQL row locks cover the address and owner, the user,
the organization, and existing local membership rows before eligibility is
rechecked. Membership inserts also wait on the locked user through the
database foreign key. Concurrent account, role, and organization-policy writes
therefore commit before the recheck or after activation; competing lock orders
can still cause a transaction to abort. SQLite does not provide equivalent
row-level locking. These locks do not cover the separate test-only verification
primitive or bind a verified address to a session.

Neither function is suitable for production integration without resolving
session establishment and the remaining eligibility paths through coordinated
locking or database-enforced uniqueness. The
replacement transition removes the previous current row because the staged
schema has only current and pending slots. In the absence of a legacy
collision, this immediately releases the old address for a new unverified
reservation without administrator approval; encrypted audit history records
the former address but does not reserve it. Until the stores are consolidated,
replacement fails closed if the old address is also present in the legacy store
in the same scope, even for the same account. Otherwise removing the reserved
row could reactivate that legacy identity. This is a temporary transition
constraint, not an administrator-approval requirement. Migration `0021` rejects
existing overlaps and prevents new ones. No live routes are changed.

The audit vocabulary includes `LOGIN_ADDRESS_VERIFIED` for an initial address
verification and `LOGIN_ADDRESS_REPLACED` for a verified replacement becoming
current. The activation primitive writes the event and encrypted address detail
in the transaction containing the address change and challenge consumption.
It explicitly fails if `log_event` returns `None`; failures to write either
record roll back the state change. Ordinary audit payloads must not include
addresses, OTPs, or challenge/session secrets. Do not treat a claimed account
as an authenticated actor before authentication. The audit service mirrors
entries to logging during the transaction, so an emitted log line alone is
not proof that the database transaction committed.

`organizations.login_challenge` is the challenge primitive used by scoped login
delivery and completion. It stores a keyed digest of the code, session key, and
account email identity; the plaintext code and delivery address are returned
only to the internal caller. Challenges expire after ten minutes, permit at
most five atomic attempt reservations, and are bound to the exact validated
host, tenant or platform scope, and existing session key. Success atomically
consumes the challenge after rechecking account activity, ownership, local
membership, and the original email identity. Unknown accounts get a challenge
with no recipient and cannot succeed. This does not establish a Django login.

Issuance also reserves shared database counters before looking up an account:
five requests per normalized address per fixed hour across all hosts, and 20
per caller-supplied client IP per fixed minute across all addresses. Counters
use keyed digests, not plaintext addresses or IPs, and conditional database
updates enforce each limit across workers. The IP counter is reserved before
email validation, so invalid addresses consume the same IP budget without
creating address counters; after that budget is exhausted, invalid input raises
the rate-limit error instead of a validation error. Valid addresses attempt to
reserve both counters even when one limit is exceeded. A fixed window can
permit bursts across its boundary; the address limit also permits targeted
denial of service against an address.
IPv4-mapped IPv6 addresses share the IPv4 counter. Database errors fail the
request rather than allowing issuance. These limits apply only once challenge
issuance is reached for a recognized host and existing session. They do not
cover malformed requests rejected earlier, oversized request bodies, or other
routes, which rely on Cloudflare/Render ingress and Django request limits; they
are not a complete public endpoint abuse policy. Challenge and rate-counter
rows are not yet automatically purged.

Callers must obtain the IP from the trusted resolver below, never directly
from a forwarding header, and must not wrap the limiter in a transaction that
rolls back consumed counters when a request fails, including validation or
rate-limit errors. The underlying application secret must remain
confidential; rotating it invalidates pending challenges and resets
rate-limit identities.
The migrations add empty tables and do not change existing users or login
behavior.

`organizations.tests.test_login_concurrency` exercises concurrent code
verification and issuance limits using separate database connections. SQLite
can return database-lock errors under contention, so its test run establishes
only the safety bounds for completed operations, not PostgreSQL concurrency
behavior. CI runs the suite, including the PostgreSQL-specific assertions,
against a disposable PostgreSQL service. Never point the test runner at
production or shared data.

`organizations.login_client_ip.resolve_login_client_ip` uses only the
`CF-Connecting-IP` request header for scoped login and recovery rate limits. It
parses a single IP address, normalizes IPv4-mapped IPv6, and fails closed for a
missing, oversized, or malformed value. It never trusts `REMOTE_ADDR`,
`X-Forwarded-For`, `X-Real-IP`, or `Forwarded` as a fallback. Render support
states that public requests pass through Cloudflare, which rejects a
client-supplied `CF-Connecting-IP` and applies its own value, while private
network requests omit the header; the operator verified this on the deployed
service (see above). `momentum.client_ip.get_client_ip` wraps the same
resolver for other rate limiters and audit metadata; outside debug and tests it
uses a shared unresolved bucket rather than `REMOTE_ADDR` when the header is
missing. The resolver is not a complete ingress abuse policy.

`organizations.scoped_login_delivery.request_scoped_login_code` is used by the
default-off scoped login views. It issues a challenge and sends a code to the
scoped login address through the configured mailer. It returns only a challenge
ID for known and unknown accounts; unknown accounts get no email.
Tenant messages use tenant branding and existing metadata-only OTP email
history; platform messages use platform branding and have no tenant history.
An exception or a send count other than one invalidates the challenge and
raises a sanitized internal error. If the invalidation database update itself
fails, its error propagates and invalidation is not guaranteed. A backend
accepting a message does not prove delivery or mailbox control: dummy and
redirect backends can report success without delivery to the intended mailbox.
Console, file, and redirect backends can expose codes to their operators and
must not be treated as secure production delivery.

The delivery bridge rejects calls inside an outer atomic block or with
autocommit disabled before issuing a challenge or sending mail, including
per-request atomic transactions. The lower-level `issue_challenge` primitive
does not enforce this boundary; callers must not use it inside a transaction
that can roll back its counters. A message may already have reached a recipient
before a delivery failure is reported; invalidation cannot undo any login
completed before the failure. The scoped login views return the same generic
public response for known, unknown, and failed-delivery addresses and call this
bridge outside a transaction. Response timing can still differ when an email
is actually sent.

`organizations.scoped_auth_session` contains the installed session guard and
explicit binding helper. The guard runs after authentication, organization
resolution, and root-domain admission, and checks authenticated sessions against
their exact host, platform or organization, account owner, active membership,
and account status. It also invalidates a binding when the scoped login address
changes; the session stores a keyed digest, not that address. Static, media, and
health requests remain database-free. An invalid binding is denied without
logging out or modifying a session presented on a different host.

Binding alone does not authenticate a user or prove control of an email. It
must only be called after a successfully verified login or authorized, audited
support-impersonation handoff, never merely to adopt an existing session.
Django may temporarily have no session key immediately after replacing a
logged-in user; the guard requires a persisted session on subsequent requests.
`SCOPED_AUTH_ROUTES_ENABLED` gates both scoped route access and guard enforcement
and remains false until the cutover. When enabled, only the scoped
login/logout and validated support-handoff routes are exempted so unbound
sessions can authenticate, safely end, or complete an authorized handoff; the
route handlers still enforce host scope and their own CSRF/authorization rules.
Other authenticated unbound sessions are denied and must reauthenticate.
Session and CSRF cookies are explicitly host-only. Recovery routes are wired and
gated by the same setting. Existing sessions are unbound at cutover, so
operators should clear sessions when enabling it. Do not enable the guard
independently of the scoped routes.

`organizations.scoped_login_session.complete_scoped_login` is called by the
default-off scoped login views to bridge a verified code challenge to a Django
session and the binding above. It does not replace authenticated sessions, and
a failed code creates no login.
The verified ownership and login-address values are checked again while binding;
if they change, the new session is logged out and the challenge remains
consumed. Django's login and logout signals still run, including if this
post-login binding check fails, so a login event can be followed immediately by
a logout. The bridge does not send email or authenticate support handoffs. The
allauth routes remain the live paths until `SCOPED_AUTH_ROUTES_ENABLED` is
enabled.

### `OrganizationSettings`
A OneToOne singleton per organization containing structured settings.
- Stored as JSON data (`data` field), the only persisted organization-settings document.
- Defaults are defined in `DEFAULT_ORGANIZATION_SETTINGS` (neutral portal/account branding, custom role labels like "Champion" or "Lead Mentor", no implied clearance requirements, sliding-scale parameters, email templates, and feature flags).

### Settings ownership and synchronization

Platform Admin and Portal Settings edit the same organization name (`Organization.name`) and the same branding/contact values in `OrganizationSettings.data["email_settings"]`: `primary_color`, `contact_email`, `phone`, and `footer_text`. There is no separate portal title, platform theme color, or platform footer tagline. The shared name appears throughout the portal and email headers; the primary brand color styles email headers, accents, and buttons, not a separate portal theme. Login help, rate-limit help, and email footers use the same effective contact email, falling back to the effective reply-to address if no contact is set. Both interfaces validate the common branding fields through `OrganizationBrandingForm`. Email sender display names, authorized sending identities, and reply-to addresses retain their distinct email-delivery purposes.

The team subdomain and organization active status remain platform-controlled. Portal Settings displays them read-only; branding updates cannot change either field. Changing the shared organization name never changes its subdomain.

All organization settings, including time zone, organization-account options, labels, feature flags, financial defaults, and legacy custom-host claims, live in `OrganizationSettings.data`. The legacy `Organization.settings` column and Python attribute have been removed; there is no second document or compatibility alias. Read settings through `get_organization_settings` (a defaulted `SettingsDict`) or `get_organization_setting`. Templates receive the same resolved settings as `organization_settings` from the organization context processor. Missing settings rows return neutral defaults without creating database records. Use `update_organization_settings` to merge changes; the model `set_setting` methods delegate saved changes to that writer. `set_setting(..., save=False)` changes only the cached settings object until explicitly persisted.

Platform saves merge only submitted setting fields and preserve unrendered organization-account policies. The retired `allowed_domains` field is no longer offered by Platform Admin: it never implemented automatic email routing or scoped-login authorization. Historical values remain inert metadata.

Email and payment actions merge their own keys into the latest structured document, and sender-account list changes are applied to the latest locked list. Writers lock the organization first and its settings row second in a transaction, so platform saves and portal updates do not replace unrelated or concurrently saved values. Row-level locking is effective on PostgreSQL; SQLite only provides its database-level locking behavior. Host-claim recovery takes an exclusive organization-table lock on PostgreSQL to block those parent-row locks during its cross-organization claim check; joined settings rows are read without a nullable-side `FOR UPDATE` lock.

Do not replace the JSON document wholesale when updating one area. Keep platform forms, defaults, and tests aligned when adding a setting. Eager-load `organization_settings` (or `organization__organization_settings` on related records) when settings are read in a loop; the shared read helper uses that related-object cache. Already-erased custom values are not reconstructed and require a separately reviewed backup recovery.

The optional organization phone is shared contact metadata edited in Platform Admin and Portal Settings and displayed on the platform organization detail page. It is not currently rendered in login help or email footers, and is not a Lead Mentor's personal or emergency-contact phone. Leave it blank when the organization has no shared contact number; individual phone numbers remain on people's profiles.

Migration `0031_consolidate_organization_branding` reconciles existing duplicates once. Saved email branding wins conflicts; legacy top-level values only fill missing/null branding fields, with `Organization.settings` preceding structured top-level settings. Explicit empty canonical values remain empty. The saved email branding name becomes `Organization.name`, falling back to the legacy portal title and then the model name. Duplicate JSON names and top-level branding aliases are removed; unrelated settings, sender identities, routing, status, and relationships are preserved. Malformed settings stop the atomic migration with an organization-ID-only error. Reversal deliberately does not recreate divergent aliases or overwrite subsequent branding edits; see the deployment notes in `docs/operations.md`.

Migration `0032_retire_legacy_organization_settings` then merges the remaining legacy document into `OrganizationSettings.data` and removes the old column. Previously shared keys retain their legacy precedence; effective structured email/payment settings remain canonical. Unrecognized conflicting values, structured-only policy/routing settings that would become newly effective, and non-object JSON stop the atomic migration for review rather than silently changing behavior. Reversal restores the current canonical document to the legacy column, preserving edits made after deployment instead of resurrecting stale values.

### `UserOrganizationMembership`
Links users to organizations with specific tenant roles:
- `user`: ForeignKey to `settings.AUTH_USER_MODEL`.
- `organization`: ForeignKey to `Organization`.
- `role`: Role string (`LeadMentor`, `Mentor`, `Parent`, `Student`, `Alumni`, `Staff`).
- `is_active`: Status flag for membership.

### `OrganizationInvitation`
Manages onboarding workflows for new members:
- Uses secure, tokenized invitation links.
- Associates an existing verified scoped account with the invited organization and role upon acceptance.
- Requires the verified scoped login address to match the invitation in that exact organization; global and profile email values are not identity evidence.
- With scoped routes enabled, an authorized Lead Mentor invitation can instead provision a new tenant-owned account after address verification, as described above. Other initial ownership assignments require the separately reviewed workflow.

### `OrganizationDomain`
Stores custom portal hostnames separately from free-form organization settings:
- Hostnames are normalized and unique across organizations.
- New requests begin in `pending_verification`; the organization proves DNS control with the displayed TXT challenge.
- DNS proof moves a domain to `dns_verified`, but only an operator may activate it after confirming DNS routing, HTTPS, and trusted host admission.
- Only active registry records are used for newly registered custom-domain routing and canonical portal links. Disabling an active record takes effect on the next request, including requests that have a cached hostname mapping.
- Previously configured free-form custom domains remain as temporary compatibility routes; they are not automatically copied into or marked active in the registry. A pending registry request does not interrupt an existing free-form route, but disabling its registry record blocks that route. Inventory, verify, and transition these hosts before removing the compatibility paths.
- Requests reserve their hostname even before DNS verification and after disablement. There is no automatic expiry. Do not treat an unverified reservation as proof of ownership.
- A domain record's hostname and organization are immutable through ordinary model saves. The only approved identity change is the locked, audited recovery transition below; bulk database updates outside that service bypass validation and must not change those fields.

### Recovery of an unverified reservation

1. A lead mentor on the requesting tenant's portal requests recovery of the reserved hostname. Only another tenant's never-verified, never-activated pending reservation is eligible; verified, active and disabled claims are not transferred. Existing free-form custom-domain claims also block recovery.
2. The requesting tenant publishes its independent TXT challenge and checks it in portal settings. Challenges and recovery records are scoped to that tenant. A revoked request cannot be approved; a new request gets a new challenge. Competing tenants may each request recovery, but cannot reuse one another's proof.
3. A root-domain platform superuser reviews the request on the requesting organization's platform detail page. Approval rechecks the reservation identity, status, legacy claims, and the fresh TXT proof while holding the registry lock. Failure or a DNS error leaves ownership unchanged. A competing claim, changed original token, or original verification makes older requests ineligible; revoke and request again if appropriate.
4. Successful approval records the old and new organization IDs in the audit log and retains recovery history and original reservation attribution. The registry row becomes DNS-verified but **not active**. The operator must separately confirm routing, HTTPS, and trusted host admission, and activate it using the existing activation workflow. Until then the recovered domain does not route to the new tenant.

Recovery actions roll back if their audit event cannot be written. Registry transitions lock the hostname row; the database enforces at most one pending recovery per tenant and hostname. SQLite has database-level rather than row-level locking and bounded approval retries. On PostgreSQL, approval takes a share lock on the organization table as well as row locks so legacy settings cannot be inserted or changed during its check; this can briefly delay organization writes while DNS is queried. Other database backends fail closed for recovery approval. Legacy settings remain outside the registry, so routing and activation must continue to reject conflicting claims introduced after approval.

---

## Model Multi-Tenancy & Query Scoping

All organization-owned models across apps (`programs`, `applications`, `attendance`, `outreach`, `orders`, `travel`, `calendar_feeds`) include:
1. A nullable ForeignKey to `Organization`:
   ```python
   organization = models.ForeignKey(
       "organizations.Organization",
       on_delete=models.SET_NULL,
       null=True,
       blank=True,
       related_name="%(class)ss",
   )
   ```
2. The custom manager:
   ```python
   objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
   ```

### Scoping Rules (`.for_organization(org)`)
- `Model.objects.for_organization(None)`: Returns all rows (unfiltered, used by superusers/system admin).
- `Model.objects.for_organization(org)`: Returns only records where `organization == org`. Unscoped rows (`organization__isnull=True`) are hidden from every tenant (historical migration `organizations/0006` backfilled existing rows to GoS). `for_organization(None)` (superusers / root domain) returns everything. The test runner assigns new instances without an organization to seeded `gos` only as a transitional fixture shim (`momentum/test_runner.py`); new tests should set `organization=` explicitly.

---

## Request Routing & Middleware

`OrganizationMiddleware` (`momentum/middleware.py`) attaches the resolved tenant to `request.organization` on every request.

Resolution uses the validated request hostname only; `HttpRequest.get_host()` enforces Django's `ALLOWED_HOSTS` before routing:
1. **Root Marketing Domain**: The configured `MOMENTUM_ROOT_DOMAIN` (default `localhost` in settings) and its `www` host, plus the Momentum marketing root, have no organization context and serve the platform's public pages.
2. **Registered Custom Domains**: An exact hostname match against an active `OrganizationDomain` record in the `active` state resolves that tenant. New records require an exact DNS TXT challenge and explicit operator activation after HTTPS and host admission are ready. The hostname must also pass Django `ALLOWED_HOSTS` or a trusted, validated ingress boundary.
3. **Tenant Subdomains**: One tenant label beneath `MOMENTUM_ROOT_DOMAIN` or `.localhost` resolves by matching the organization's `subdomain`.
4. **No Match**: An unresolved host has no organization. Middleware returns a direct 404 for non-platform hosts rather than falling back to a session or default organization. Static and media paths remain exempt; Django's synthetic `testserver` host uses a test fixture only while tests run.

Existing free-form custom-domain settings remain temporary compatibility routes during transition; they are not treated as verified registry records. Do not migrate them into the registry as active without inventory and verification. Former hardcoded GoS aliases require an explicit organization domain claim. Organization-routing headers are ignored. Do not rely on the hostname as a substitute for membership and object-level authorization; tenant views must still enforce their established access rules.

### Authenticated tenant membership guard

After login enforcement and before mentor-agreement enforcement,
`TenantMembershipGuardMiddleware` returns a direct 403 on a tenant host when an
authenticated non-superuser has no active `UserOrganizationMembership` for the
resolved organization. Any active role is sufficient; a membership in another
organization, an inactive membership, or a legacy role group alone is not.
Membership is checked on each request, so revocation takes effect on the next
request. Platform superusers remain exempt; view permissions and object scoping
still apply to everyone else.

The guard permits the named login, logout, signup, email-confirmation and login
recovery routes, invitation acceptance, the audited stop-impersonation route,
and the toSend webhooks, which retain their existing signature-verification
policy. It does not exempt mixed
public/private prefixes such as `/apply/`, `/guest/`, or `/calendar/`:
anonymous requests retain their existing handling, but authenticated nonmembers
must sign out to use public tenant pages. Static, media and `/health` paths
bypass the guard before session-user resolution; this does not change media
serving or the health view's existing database check.
Root and unknown hosts remain governed by the root-domain guard.

This is a session-user guard, not a replacement for authentication and tenant
authorization in endpoints using kiosk/sign-out cookies, tokens, or other
credentials after middleware runs. Anonymous API requests still reach their
existing endpoint checks; authenticated nonmember sessions are denied there
(apart from the named webhooks). Review independent credential paths separately
for organization isolation. Kiosk routes independently require an active
organization, scope kiosk/program/person/RFID/session records to that tenant,
and use signed, expiring kiosk-and-organization-bound unlock cookies. OTP
issuance and redemption require an eligible active account and use throttles in
the shared cache; production multi-worker deployments must configure a shared
cache backend with atomic `add` and `incr` operations and no premature eviction
of unexpired keys. The default local-memory cache is not sufficient. Existing
kiosk stations must be unlocked again after this change. Digital sign-out
stations remain a separate access-control path and require their own review.
Before deployment, inventory and backfill missing or inactive memberships under the normal
approved operational process: existing legacy-profile and group-only accounts
without an active membership will lose tenant access, including during
impersonation. No automatic backfill occurs.

---

## Views and Forms Conventions

### Class-Based Views
Views handling organization-scoped models inherit `OrganizationScopeMixin` (from `organizations.mixins` or `programs.views.mixins`):
- Automatically scopes `get_queryset()` to `request.organization`.
- Automatically assigns `form.instance.organization = request.organization` on creation in `form_valid()`.

### Forms
Forms dealing with organization-scoped selections:
- Inherit `OrganizationFormMixin` (from `organizations.forms` or `programs.forms`).
- Or explicitly limit choice querysets using `limit_choices_to_organization(form, request.organization)`.

Portal Settings team, crew, subteam, and kiosk configuration lists and mutations are scoped to the resolved organization. Crew, subteam, and kiosk creation only accepts programs owned by that organization. Deleting a team, crew, or subteam is blocked if it would change an enrollment owned by another organization; settings actions fail closed without tenant context.

---

## Platform Administration & Superuser Tools (`organizations/platform_views.py`)

Dedicated platform administration endpoints (`/platform-admin/`) are strictly restricted to active superusers via `SuperuserRequiredMixin`:
- **Domain-Level Isolation**: Platform admin routes are strictly prohibited from being served through tenant subdomains (e.g. `team-name.momentumteam.app`), tenant custom domains, or tenant routing headers. Requests originating from tenant contexts raise `Http404` to maintain boundary separation between the global platform and individual team portals.
- **Dedicated Navigation**: When browsing `/platform-admin/` pages, the navbar switches context to display platform administration actions (Overview, Announcements, Organizations, Usage Metrics, System Health, User Support, Audit Logs, and Django Admin) and a "Return to Team Portal" action, replacing team-specific dropdowns even for users who hold team leadership roles (e.g. Lead Mentor).
- **Overview Dashboard (`/platform-admin/`)**: Aggregates tenant counts, user totals, active program metrics, health summaries, and recent cross-tenant audit activity.
- **Organization Health & Readiness**: Automated health checks evaluate lead mentor staffing, active program availability, and mentor compliance rates (background checks and agreements).
- **Tenant Management**: Interface to create, configure, update, activate/deactivate, and switch active organization context.
- **Platform Usage Metrics (`/platform-admin/metrics/`)**: Multi-tenant metrics for attendance sessions/hours, application pipeline status, purchase orders, outreach, and role distribution.
- **System & Isolation Diagnostics (`/platform-admin/health/`)**: Scans database tables across all domain apps to detect unscoped (`organization__isnull=True`) records, verify database connectivity, and report compliance bottlenecks.
- **User Support Directory (`/platform-admin/users/`)**: Global search across all tenants by name, username, email, phone, or organization account ID, with account status toggling.
- **Platform Announcements (`/platform-admin/announcements/`)**: Active superusers can publish, review, and mark as read global announcements on the root domain; platform routes remain unavailable on tenant hosts. The former `/platform-admin/notifications/` paths remain available for existing links.
- **Support Impersonation (`/platform-admin/impersonate/<id>/`)**: Active platform superusers select a specific active organization membership. The platform creates a five-minute, one-use POST handoff to that tenant's canonical HTTPS host. A narrowly CSRF-exempt, read-only bootstrap validates the high-entropy token issued only after a CSRF-protected platform request; a same-origin, CSRF-protected POST then consumes it and binds it to the existing tenant session. The browser returns to the platform, where the original superuser session is rechecked and issues a second one-use proof; a CSRF-protected tenant POST accepts that proof only in the bound tenant session. These steps preserve existing tenant cookies even for custom domains on another site. A separate CSRF-protected confirmation is required before replacing any existing tenant login. The platform session remains a superuser session only on the platform host; the tenant session authenticates as the selected member and cannot elevate to superuser. Every stage rechecks the selected host, account states, and membership; audit failure blocks starting access. Abandoned pending handoffs are closed when replaced. The tenant displays an impersonation banner and ends the tenant session on exit, while the separate platform session remains intact. Audit events record start and end (`USER_IMPERSONATED` and `IMPERSONATION_ENDED`).
- **Cross-Tenant Audit Log Explorer (`/platform-admin/audit/`)**: Searchable and filterable history of security events, administrative updates, and access records; it is restricted to platform superusers.

### Operator-led team onboarding

With scoped login enabled, organization creation follows **Create team -> Check
readiness -> Invite Lead Mentor**. The quick-start form collects team identity,
one Momentum team subdomain, time zone, public support contact,
email reply-to address, and an optional initial Lead Mentor email. Branding is
optional. The team subdomain is stored as `Organization.subdomain` and used by the
canonical organization URL helper; portal addresses are never inferred from
email domains. Team-name changes do not change the address. Changing the subdomain
changes the Momentum hostname without retaining an alias; old links and
host-bound sessions do not transfer. Subdomain-based scheduled commands and any
configured default organization must also be updated. The existing GoS subdomain
and legacy custom-host routing remain unchanged.

Creation prepares a pending Lead Mentor invitation without sending email or
linking an existing account by its global email address. The organization detail
page can also prepare an invitation later. Preparation and organization
creation/settings updates are transactional and fail if their audit write fails.
The explicit send/resend action refreshes a pending invitation's fourteen-day
expiry and uses the existing scoped invitation delivery service. Backend
acceptance is not evidence of inbox delivery, and a pending invitation does not
record whether delivery was attempted.

The detail page's launch checklist separates active organization, canonical
portal address, support contact, authorized effective sender, invitation
acceptance, verified eligible local Lead Mentor identity, and first active
program. Identity readiness requires tenant ownership, an active non-superuser
account and local Lead Mentor membership, a verified login address, no reserved
address collision, and compliance with every active local role's email policy.
It does not establish a current session or live DNS, HTTPS, provider, or inbox
health. Creating the first program is a post-invitation step, not a gate.

Platform Admin creation initializes the team's own standard `ProgramFeature`
choices in the same transaction. These are available options, not enabled
features or copies of another team's configuration. The idempotent
`ProgramFeature.initialize_for_organization` helper adds missing standard
choices without replacing custom names, descriptions, ordering, extra choices,
or existing program selections. Existing organizations are not rewritten during
quick-start edits. Program create/edit forms receive the current organization
and only offer and accept its feature records; forms without an organization
offer no feature choices.

The reply-to address merges into `OrganizationSettings.data.email_settings`
without changing the sender, named identities, approval records, or other
structured settings. Custom portal/sending domains and school-account,
permission, agreement, clearance, and financial setup remain separate Portal
Settings/operator workflows. Health diagnostics exclude disabled accounts and
foreign profiles, agreements, acceptance records, and clearance records/types;
agreement compliance is not required when the team has no active agreements.

Tenant Lead Mentors use `/audit/` for the organization's attributed audit
activity. The page excludes platform-wide and unassigned records; audit
attribution and the historical backfill are described in `docs/security.md`.

---

## Architecture Invariants

- **No Cross-Tenant Data Leaks**: Autocomplete endpoints, dropdowns, searches, and exports must strictly filter by `request.organization`.
- **Eager Loading & FK Integrity**: Deleting an organization sets foreign keys to `NULL` (`on_delete=SET_NULL`), preventing cascade deletion of historical records.
- **New Models Requirement**: Any new domain model representing student, program, financial, or operational data must include the nullable `organization` FK and use `OrganizationManager`.

## Platform and Organization Announcements

- Announcements are visible only to active members of the request organization whose current membership roles match the selected audience. Platform-wide announcements are also filtered by those roles when shown inside an organization. `Staff` remains a membership role but is not an announcement audience; active Staff members receive all-member organization announcements, but role-targeted announcements (including historical `staff`-targeted records) do not match them.
- Organization announcements use `/programs/announcements/`, and platform administrators manage global announcements through `/platform-admin/announcements/`. Former `/notifications/` routes remain available for existing links. On the root domain, GET and HEAD requests by active superusers to `/programs/announcements/` or its legacy `/programs/notifications/` path redirect to the platform list; either path on a tenant host remains organization-scoped, and non-safe methods are not redirected to platform routes.
- A platform-wide announcement is identified by both a null `organization` and `is_platform_wide=True`. Organization deletion sets the foreign key to null while leaving that flag false, so retained organization announcements cannot accidentally become global announcements.
- Read receipts are per user and announcement. Inactive memberships, expired announcements, and announcements scoped to another organization do not grant visibility or read access.
- Announcement bodies may use only basic paragraph, bold, italic, underline, and list formatting. The publisher form sanitizes this markup before saving, rendering sanitizes it again, and legacy messages remain escaped plain text.
- The recipient list separates unread announcements from previously read ones. Recipients can dismiss an announcement for themselves; platform-wide dismissals follow that user across organizations and do not mark the announcement as read.
- Lead Mentors manage active announcements for their organization; active platform superusers manage global announcements only on the root domain. Withdrawal deactivates an announcement without deleting its record or history. Expiration remains optional: use it for temporary or time-sensitive announcements, and withdraw an announcement early when it should no longer be shown.
- Platform announcements may include separate, plain-text public banner content. This content is visible to signed-out visitors and across organizations regardless of the announcement's audience or dismissal status; the announcement body remains audience-restricted. The banner may start later, but the announcement and any selected email publish immediately. Expiration and withdrawal hide both the announcement and its banner. The shared layout renders banners; standalone error and maintenance pages do not.
