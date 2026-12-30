# Security, Encryption, and Audit Architecture

This document defines the security architecture and operational requirements for
encryption, protected-file delivery, request handling, rate limiting, and audit
logging.

Security controls must not be bypassed to make tests, linters, or security scans
pass. Any exception requires explicit approval, a narrow scope, and documented
justification.

## Encryption at Rest and Key Rotation

Sensitive files and fields use application-level symmetric encryption via
`EncryptedFileField`, `EncryptedCharField`, and `EncryptedTextField`.

Protected data includes:

- Student medical data
- Signed waivers in `StudentDocument.file`
- Digital sign-out signatures in `DigitalSignout.signature`
- Tax form uploads in `TaxForm.file`

Encryption protects stored field and file contents. It does not necessarily
protect metadata such as object identifiers, timestamps, filenames, audit-event
types, or access patterns.

### Encryption Settings

- `FILE_ENCRYPTION_KEY`: The active Fernet encryption key for encrypted files.
- `SECRET_KEY_FALLBACKS`: Populated only when `OLD_SECRET_KEY` is configured.
  It remains empty otherwise so Django security checks pass.

Encryption keys and prior keys are secrets. They must never be committed to
source control or included in application logs, audit events, test fixtures,
error messages, screenshots, tickets, or chat transcripts.

### Key Rotation Procedure

Before rotating an encryption key:

1. Confirm that a tested backup exists.
2. Confirm the current application version can decrypt existing encrypted data.
3. Deploy configuration that makes the replacement key available securely.
4. Run the re-encryption command in dry-run mode.
5. Review the dry-run output without exposing key material.
6. Run the re-encryption command.
7. Validate that representative protected records can be read successfully.
8. Retain the old key only for the approved rollback or transition period.
9. Remove the old key only after validation and approval.

```bash
python manage.py reencrypt_encrypted_data --old-file-key "<old_key>" --dry-run
python manage.py reencrypt_encrypted_data --old-file-key "<old_key>"
```

- Use secure operational procedures when supplying key material; command-line
  arguments may be retained in shell history or process listings.
- `--new-file-key` supports pre-encryption to an upcoming key.
- Rotation covers Student medical fields, `TaxForm.file`,
  `StudentDocument.file`, `DigitalSignout.signature`, and all
  `Encrypted*Field` subclasses.
- A targeted command exists for Student medical data:

```bash
python manage.py reencrypt_student_medical
```

Key rotation is a security-sensitive production operation. Do not alter,
replace, or retire keys without an approved recovery plan.

## Authentication and Account Identity

### Login Identity

In the live allauth code-login flow, a verified `EmailAddress` is the authoritative
login identity. A verified address is never reassigned to another user, and an
unconfirmed `EmailAddress` cannot resolve a login. As a legacy compatibility
path, one exact `User.email` match may establish the account only when the
address is not already held by another or unconfirmed allauth address.

Adult and Student profile email fields are contact data, not login credentials.
They may create a bare account only when the matching profile is unclaimed and
the existing role and forced-organization-email policy allows the address. The
profile is linked, and membership signals run, only after successful code
authentication; the verified address must belong to that user at that point.
Profile email edits therefore do not change the account's login address. Until
a verified email-change flow is available, staff must update login addresses
in Django admin only after independently verifying control of the new mailbox.

Django admin pages are globally restricted to active superusers, including
built-in user and group management. Custom admin models also enforce the same
policy; audit and travel admin retain their stricter root-host checks.

### Tenant Email and Branding

Tenant custom `From` addresses and sender-account email addresses require an
approved sending-domain record for the same organization. Portal-hostname DNS
verification alone is not email-provider approval. A platform operator must
confirm the organization's authorization, delivery-provider verification, and
sending-key permission before approving a domain. Approval is an operator
attestation, not a live check of provider status. Reply-to and contact
addresses are format-validated but may use an external domain; the test-email
action always sends to the acting user's own account email. Logo, wordmark, and
host-logo URLs must use `https` or a stored uploaded image, and display names
must not contain header line breaks.

---

## Protected Media and Zero-Database Request Invariant

### Protected File Delivery

Sensitive uploads must not be publicly accessible through direct media URLs.
Guest-form and application upload forms accept PDF, PNG, and JPEG files only;
the server verifies both filename extension and file signature and enforces the
`MAX_DOCUMENT_UPLOAD_BYTES` limit (10 MiB by default). Client-provided MIME
types and `accept` attributes are not treated as validation.

Protected files are delivered through authorized application endpoints:

- `student_photo` (`/programs/students/<pk>/photo/`)
- `adult_photo` (`/programs/adults/<pk>/photo/`), for active members of the
  adult's organization or platform superusers
- `student_document_download`
  (`/programs/documents/<pk>/download/`)
- `guest_form_submission_download`
  (`/guest/review/<submission_id>/download/`), for the organization's Lead
  Mentors or platform superusers; downloads are audited
- `program_digital_signout_signature`
  (`/attendance/signout/<pk>/signature/`)
- `apply_step10_document_download` and
  `application_review_document_download` for signed application submissions.

Every protected-file endpoint must enforce:

- Authentication
- Object-level authorization
- Organization and program tenant scoping
- Authorization before returning file content or revealing sensitive metadata

Storage, reverse-proxy, CDN, and deployment configuration must not expose the
underlying paths of protected uploads publicly.

The application's `/media/` handler rejects `agreement_submissions/`,
`application_documents/`, `digital_signouts/`, `guest_form_submissions/`,
`photos/adults/`, `photos/mentors/`, `photos/students/`, `private/`, `signed/`,
`student_documents/`, and `tax_forms/` in both debug and production
configurations. This guard is database-free. Files remain at their existing paths;
authorized downloads continue through their protected application endpoints.
The guard only applies to requests routed through Django: storage origins,
reverse proxies, and CDNs must independently avoid public access to these paths.

Replaced private student-photo files are not deleted during upload. The
`cleanup_student_photos` operator command tracks unreferenced private student
photos for at least 90 days from their first explicit inventory, verifies file
identity, and rechecks current file-field references and student/adult history
before deletion. History paths remain available for auditing but do not by
themselves keep a file active. The command does not touch legacy photo paths,
signed application documents, or backup copies; backups follow their separately
approved retention schedule. Destructive execution requires verified database
and media backups and paused writers.

The opt-in `transition_private_media` management command can copy existing
student photos and signed application submissions into those private paths. It
defaults to a read-only inventory, checks tenant ownership and verifies each
copy before updating its record, and retains every original. Random filenames
and organization directories are organizational safeguards only; authorized
delivery checks remain mandatory before and after a transition.

Applicant access to Step 10 requires a fresh email OTP. Successful verification
is bound to the tenant, application, current email, browser session, and OTP
expiry; requesting and verifying codes use the existing rate limits. Staff
downloads require the tenant-scoped application review permission. Approved,
submitted, converted, and declined applications cannot be changed through the
earlier public wizard steps.

Any proxy, CDN, or storage origin that serves media without passing through the
Django handler must independently deny the protected legacy and private
prefixes. Cached copies of files previously served through public URLs require
separate operational review.

### Zero-Database Request Rule for Static and Media Paths

Static, media, and health-check requests must not require database access.
This prevents database connection exhaustion during high-volume asset requests
or database outages.

- `LoginRequiredMiddleware` and `MentorAgreementMiddleware` must check
  `EXEMPT_PATH_PREFIXES` before evaluating `request.user` or `request.session`.
- Evaluating `request.user` or `request.session` may trigger lazy session or
  user loading and database access.
- Static, media, and health-check routes must execute with zero database
  queries. `MediaRequestDbFreeTests` enforces this using `assertNumQueries(0)`.
- `templates/500.html` is rendered with `render_to_string` without request
  context processors and does not extend `base.html`, avoiding request-context
  database access during error handling.

Changes to middleware ordering, exempt paths, authentication behavior, static
delivery, media delivery, or error templates require regression tests for this
invariant.

---

## Rate Limiting and Throttling

Rate limiting for the public application wizard is implemented in
`applications/rate_limiting.py`.

The `/apply/` flow is login-exempt and uses tiered protections:

| Control | Default limit | Scope |
|---|---:|---|
| IP POST limit | 10 requests per 60 seconds | Source IP |
| OTP send limit | 5 requests per hour | Email address |
| OTP verification limit | 10 attempts per hour | Application |

Relevant settings:

- `APPLY_IP_POST_LIMIT`
- `APPLY_IP_POST_WINDOW_SECONDS`
- `APPLY_OTP_SEND_LIMIT`
- `APPLY_OTP_VERIFY_LIMIT`
- `APPLY_RATE_LIMIT_ENABLED`

Exceeded limits return HTTP `429`, include a `Retry-After` header, and render
`templates/429.html`.

`APPLY_RATE_LIMIT_ENABLED` is disabled by default in the test suite only.
Production environments must enable rate limiting.

Student and adult profile-detail pages have a separate per-user,
per-organization rolling-window limit, with independent budgets for each profile
type. Lead Mentors can select 5 or 10 requests per 60 or 120 seconds in Portal
Settings; these choices cannot disable the limiter or exceed 10 requests per 60
seconds. The platform-level `PROFILE_RATE_LIMIT_ENABLED` setting remains the
operator-controlled master toggle. Lead Mentors and superusers remain exempt
from this profile limit under the existing access rules. These limits apply to
profile-detail page requests, not directory browsing or authorized exports;
profile-access alert thresholds and their duplicate-alert cooldown are separate
controls.

Rate-limit storage must be shared across application instances in production.
Limits must not rely on per-process memory when the application can run on
multiple workers or servers. Use atomic cache operations where the backend
supports them.

The `default` cache remains process-local for health and non-security uses.
Application rate limits, profile-view limits, alert cooldowns, and kiosk and
sign-out unlock state use the `security` cache alias. Production configures this
alias as Django `DatabaseCache` on the `security_cache` table; the deploy
pre-command creates that table with `createcachetable`. Cron jobs using the same
database share these counters and unlock records. Rate-limit keys hash their
scope and identity values; kiosk and sign-out keys hash email/IP identities,
and profile slots use internal numeric user and organization IDs. Counter
creation uses `add` and increments use `incr`; Django `DatabaseCache.incr` is
not strictly atomic under concurrency and remains a known limitation at the
current traffic level.

The shared client-IP resolver trusts only `CF-Connecting-IP`, validated as an IP
address. In debug or tests it may fall back to `REMOTE_ADDR`; in production a
missing or invalid Cloudflare header returns no client IP and requests share a
conservative unresolved bucket. Do not set `FORWARDED_ALLOW_IPS` to `*` and do
not use client-supplied `X-Forwarded-For` for rate limits or audit attribution.
Scoped login, invitation, and recovery require the Cloudflare header unless
the explicit `LOCAL_LOGIN_IP_ENABLED` local-development option is enabled. It
accepts only direct loopback peers on localhost hosts, ignores supplied IP
headers for those requests, and is rejected with `DEBUG=False` or on Render.
Never use it behind a proxy or tunnel or on a shared server. The ingress probe
always checks the Cloudflare header, even with the local option enabled.
Scoped login emits operational outcome categories and a random per-POST trace
ID without email addresses, codes, IP addresses, session keys, or challenge
IDs. These logs are not audit records: restrict access and retention because
timing and eligibility outcomes can still reveal account information. They
do not change the generic public response. See `docs/operations.md`.
allauth receives `ALLAUTH_TRUSTED_CLIENT_IP_HEADER = "CF-Connecting-IP"` outside
debug and test mode. Its built-in limiter still uses its default cache until the
staged scoped-login counters replace it at cutover.

Public guest-form submissions are limited per tenant and client IP and per
tenant and email. Defaults are 10 submissions per IP and 5 per email per hour;
invalid submissions do not consume the successful-submission budget. Kiosk and
sign-out unlock codes are stored as keyed SHA-256 digests using `SECRET_KEY` and
verified with constant-time comparison; the plaintext code is only sent to the
intended mailbox.

---

## Audit Logging and Data Sanitization

The audit system provides an application-level append-only history of critical
operations. Application behavior must create audit records without modifying or
deleting prior records.

Database permissions and operational access controls must also prevent routine
application users and services from updating or deleting audit rows directly.

### Core Components

- **`AuditLog` model:** Records event type (`AuditEvent`), acting user,
  timestamp, target-object representation, and sanitized before/after JSON
  snapshots.
- **`LoginAddressAuditDetail`:** Stores old and new login addresses encrypted
  separately from the logged audit payload. Platform superusers can inspect
  them in the audit admin; each access is audited before display and denied if
  that audit write fails. The details are retained indefinitely for now and are
  not copied into application logs.
- **Service helpers:** `log_event()` and `log_deletion()`.
- **`AuditedDeleteMixin`:** Appears before `DeleteView` in the MRO. It captures
  `audit_snapshot(obj)` before deletion and logs `RECORD_DELETED`.
- **`SensitiveDataViewMixin`:** Records access to sensitive views with
  program-scoped query logging.
- **`AuditContextMiddleware`:** Provides the active request to audit signal
  handlers through thread-local context in `audit/context.py`.

### Audit Security Requirements

Audit records must:

- Be tenant-scoped where applicable.
- Be readable only by authorized users with a legitimate administrative or
  compliance need.
- Avoid storing plaintext secrets, credentials, OTPs, encryption keys, or raw
  protected medical data.
- Preserve enough context to identify the actor, action, target, and time of a
  security-relevant event.
- Be retained and protected according to the project’s approved retention and
  backup policy.

`EmailHistoryBatch`, `EmailHistory`, and `EmailHistoryAddress` are protected
from cascading organization deletion. Resolve email-history retention through
the approved retention process before deleting an organization. Notifications
with `organization=None` are platform-wide messages and remain supported.

The global Django Admin audit view and CSV exports are restricted to active
platform superusers. Tenant Lead Mentors can use Menu > Admin > Audit Logs to
search and filter their organization's attributed activity. The page shows
the person, activity, affected record, result, and notes, but not raw snapshots,
IP addresses, or session identifiers. It is not a complete record of every
action.

Audit records carry an optional organization identifier. Tenant pages require
an explicit organization and filter on that identifier; unassigned and
platform-wide records remain visible only to platform superusers. The audit
service uses the resolved tenant request when present, rejects conflicting
resource or explicitly supplied ownership, and accepts an explicit organization
for trusted background operations. User-targeted events require an organization
membership for the affected user; otherwise they remain unassigned. Direct
audit writers must supply an organization only when ownership is verified.
Platform or ambiguous events must remain unassigned rather than being inferred
from a user's membership.

The one-time audit backfill assumes the first organization was the only tenant
before this release. It selects the organization with the lowest ID, but assigns
unattributed historical records only if it is the sole organization in the
database. Platform-specific events and security
alerts without matching organization metadata are left unassigned. Historical
user-targeted events are assigned only when the affected user has a matching
membership. If other organizations exist, the backfill leaves all old records
unassigned; review their provenance before considering any separate, approved
backfill. Other fields on historical records are unchanged. The migration role
must be permitted to update the organization column on existing audit rows.

Audit logging is not a substitute for authorization checks. A valid audit event
must never make an otherwise unauthorized action permissible.

### Student Profile Access Anomaly Alerts

Successful Mentor student-profile views are checked against distinct student
records viewed in the rolling `PROFILE_ACCESS_ALERT_WINDOW_SECONDS` window. A
`SECURITY_ALERT` is recorded when the count exceeds
`PROFILE_ACCESS_ALERT_THRESHOLD`; authorized Mentor requests rejected by the
profile rate limiter also generate an alert. Lead Mentors and superusers are
excluded from anomaly alerts.

Alert notifications go to configured `ADMIN_EMAILS` and active Lead Mentors in
the owning organization. They identify the accessing user, time, distinct count,
window, organization, and trigger, but deliberately omit student names and
record identifiers. A shared-cache cooldown limits alerts to one per actor and
organization per `PROFILE_ACCESS_ALERT_COOLDOWN_SECONDS`. Cache or email
failures are logged without interrupting the profile response; an unavailable
cache may therefore prevent an alert from being recorded or delivered.

Existing `SENSITIVE_DATA_VIEW` rows do not contain tenant identifiers. The
detector counts only records currently owned by the active organization, so
deleted or transferred student records are not included in historical counts.
New `SECURITY_ALERT` rows include the organization ID in their audit metadata,
and the audit admin hides those alerts from non-superusers outside that tenant.

### Data Sanitization

`sanitize_audit_data` in `audit/service.py` recursively removes sensitive values
from before/after snapshots before they are persisted to `AuditLog`.

Redacted values include:

- Passwords
- OTP values
- API keys
- Secret tokens
- Encryption keys
- Raw encrypted medical fields

When adding a sensitive field, token, credential, or protected-data type, update
the sanitizer and add a regression test proving it cannot be persisted to audit
snapshots.

---

## Security Change Requirements

Any change affecting encryption, authentication, authorization, tenant scoping,
rate limiting, audit logging, protected-file delivery, middleware exemptions, or
error handling must include:

1. A regression test proving the intended security boundary.
2. A review of cross-organization and cross-program access paths.
3. Validation that secrets and plaintext sensitive data do not enter logs,
   audit records, error output, or test artifacts.
4. Documentation updates when architecture, settings, or operational procedures
   change.
5. Review-ready reporting of tests and security checks run.

Do not add `# nosec`, `# noqa`, skipped tests, weakened authorization checks,
broadened exempt paths, or reduced tenant isolation without explicit approval.