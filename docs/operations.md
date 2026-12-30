# Operations, CLI Commands, and Reliability

Dual-purpose runbook for Momentum: system invariants and boundaries for AI assistants (read, search, edit, and git/status checks only) and concise execution notes for the solo developer/operator.

## Agent vs. Operator Boundaries

- AI role: Inspect code, docs, and tests; check git status/history; draft narrowly scoped edits; flag tenant/security regressions. Do not run test suites, migrations, management commands, or external/production actions unless explicitly instructed.
- Operator role (solo): You own env vars, Render/DB operations, `--dry-run` previews, backups, and cutover decisions. Commands below are reference invocations, not agent directives.
- Evidence norm: When the AI does not execute checks, mark them as not run (operator-executed) rather than fabricating results or bypassing gates.

## Operational Safety Rules

Before running state-changing commands, migrations, merges, backfills, or deletes in production:
- Confirm target environment and organization scope.
- Run read-only or `--dry-run` mode first; inspect counts and sample output.
- Verify backups and rollback steps for destructive changes, media cleanup, or schema rollbacks.
- Pause writers/jobs during identity backfills, ownership assignments, or account merges.
- Never run `seed_db` or `anonymize_emails` against production; avoid `--fix`, `--execute`, or `--force` until reviewed.

## Commands & Validation Reference

| Task | Command | Scope / notes |
| --- | --- | --- |
| Deps | `pip install -r requirements.txt && pip install -r requirements-dev.txt` | Local / CI |
| Frontend | `npm ci && npm run build` / `npm run test:js` | Match `.node-version`; required before email-editor test checks |
| Django tests | `python manage.py test --parallel auto` | Full suite; target modules during iteration (`UpgradeAwareTestRunner` fails on deprecations) |
| Lint & format | `flake8 . --select=E9,F63,F7,F82 --show-source --statistics`, `black --check .`, `isort --check-only --profile black .` | Apply with `black .` / `isort --profile black .` |
| Migrations | `python manage.py makemigrations --check` / `python manage.py migrate --check --plan` | Check before deploy |
| Security & types | `bandit -r . -x ./venv,./.venv`, `mypy --strict` | Do not add suppressions without explicit approval |

## Testing in Scoped Auth Mode

- To test login in an isolated local browser without Cloudflare, set
  `LOCAL_LOGIN_IP_ENABLED=true` and `DEBUG=true`, start the local server bound
  to loopback, and visit the team's `*.localhost` host. Remove the flag after
  testing. Never use a proxy or tunnel, or expose the server to other users:
  a local proxy can make remote requests look like loopback requests. The flag
  is rejected in production mode and on Render. It does not configure email;
  for synthetic accounts, select `EMAIL_BACKEND=console` to print the code to
  the server terminal. Normal sender, eligibility, and rate-limit checks apply.
- Use `momentum.tests.scoped_auth.scoped_login(client, user, ...)` for authenticated tests with `SCOPED_AUTH_ROUTES_ENABLED=True`. It creates or verifies scoped test ownership, resolves the requested host through `OrganizationMiddleware`, and binds the session with the production `bind_authenticated_session` function; later client requests use that same host. When omitted, it reuses a non-default host already on the client or infers exactly one active membership.
- Tenant tests must provide an active non-superuser membership and satisfy the organization login-email policy. Use `platform=True` only for superuser tests on the platform host; keep explicit unbound-session tests when testing guard denials.
- `ScopedAuthTestMixin.login_as(user, ...)` is available for `TestCase` classes and infers `self.organization` or `self.org` when present.

### Scoped-login diagnostics

Application logs at `INFO` include `scoped_login` outcomes for code requests
and verification. Each POST has a new random `trace_id`; delivery and request
outcomes for the same POST share it, but a later verification POST does not.
The view also logs tenant/platform scope and the organization ID where known.

- `client_ip_unavailable` means the trusted client IP could not be resolved.
- `rate_limited` reports `limit=email`, `ip`, or `ip_and_email`; email limits
  use a fixed hour across hosts and IP limits use a fixed minute.
- `no_eligible_recipient` means no eligible account or first-login profile was
  selected. Use Switch-over Readiness to investigate account setup; this event
  does not identify which eligibility rule failed.
- `delivery_started` marks the start of synchronous delivery; `backend_accepted`
  means the configured backend reported success, not that an email reached an
  inbox. Their `backend` category distinguishes console, dummy, redirected,
  and other mailers; the dummy backend discards messages.
  `delivery_failed` and the correlated error type help distinguish a rejected
  sender or backend failure. `challenge_issued` alone does not imply a message
  was sent.
- Verification is reported as succeeded, rejected, invalid format, or missing
  pending challenge. Rejected verification does not distinguish an incorrect
  code from expiry, scope mismatch, or revoked eligibility.

These are operational logs, not audit entries. Restrict access and retention:
even without addresses or codes, outcomes can disclose account eligibility
through timing or correlation. Normal traffic and repeated rejected requests
can generate many log entries. In local console-mail mode, the mail backend
itself prints complete messages and codes; use only synthetic accounts.

### Email and cleanup diagnostics

Background email dispatch logs a random `run_id`, internal organization IDs
where known, and message counts. `backend_accepted` means the backend reported
acceptance, not inbox delivery; `partial_or_unknown` and `delivery_unknown`
require checking email history and provider records before retrying. A
`pre_send_failed` outcome means the backend was not called. Delivery mapping
warnings include the organization ID but omit the provider ID and recipient.
The platform Email Delivery Quarantine page can help identify unmatched events.

Signed travel file cleanup warnings include the organization and pending
deletion IDs, not file paths. To inspect one organization's backlog without
deleting anything, run
`python manage.py retry_signed_permission_cleanup --organization-id <id> --dry-run`.
After investigation, the same command without `--dry-run` retries deletion:
that is a write operation, so follow the operational safety rules above.

Job start/completion logs cannot detect a job that never starts or a stopped
service. Detecting missed runs requires an independently configured scheduler
or external heartbeat alert; these application logs do not configure one.

Membership synchronization failures log at `ERROR`; calendar synchronization
failures log at `WARNING`. Import summaries include organization ID and aggregate
counts, not filenames or rows; a failed import may have already written some
records, so inspect its counts and data before retrying.

The documented reminder, digest, and expiration jobs emit `scheduled_job`
start, per-organization where available, and completion records sharing a
`run_id`. `status=success` means the command returned normally, not that every
item succeeded; inspect the counts, including failed, unknown, and skipped.
For weekly, monthly, calendar, and outreach jobs, `dispatch_completed` counts
calls that returned without an exception, not provider acceptance or delivery.
Counts may be incomplete after an error or interruption.

## Onboarding a New Organization

The current workflow is operator-led; it does not enable public self-service
organization registration.

1. On the root-domain Platform Admin Organizations page, choose **Create team**.
   Set the name, one short Team subdomain, active status, the team's time zone,
   public support email, and email reply-to address. The subdomain is stored as
   `Organization.subdomain` and supplies `<subdomain>.momentumteam.app`. Enter the
   initial Lead Mentor email if known; creation prepares an invitation but does
   not send it. Branding is optional.
   The name, support contact, phone, primary brand color, and email footer are
   the same values the Lead Mentor edits in Portal Settings, not separate
   platform overrides. Subdomain and active status are visible there but only
   editable in Platform Admin. Sender identities and reply-to remain separate
   from the public support contact.
2. On the organization detail page, use the **Launch checklist**. Open the
   canonical portal/login link and verify DNS and HTTPS. Check the effective
   email sender and confirm the shared sender is configured with the provider.
   Prefer the existing Momentum address and shared sender for a quick launch;
   no custom-domain approval is needed for the configured platform sender.
3. Prepare an invitation if one was not supplied at creation, then choose
   **Send or resend**. Sending renews a pending invitation for fourteen days.
   If delivery fails, correct the portal/sender setup and retry the same
   invitation rather than creating another organization. Backend acceptance
   does not prove receipt: ask the Lead Mentor to check their inbox, accept,
   and confirm they can open the team portal.
4. After the Lead Mentor joins, create the first active program using the
   checklist link. Team-portal links need a tenant session or the existing
   Switch Portal Context support workflow. Platform Admin creation prepares the
   team's own standard feature choices; none are enabled until selected for a
   program. Program create/edit forms reject another team's feature IDs.
   Configure agreements, clearances,
   permissions, school-account requirements, and financial settings only as
   needed; custom portal and sending domains retain their separate review steps.

The checklist reports configuration and verified identity evidence, not live
delivery or a current login session. Existing organization-account policies are
preserved when editing quick-start settings. The removed Allowed Email Domains
input never implemented routing or access control; historical values are kept.
Migration `organizations.0029_single_portal_address` removes the redundant
optional `subdomain` alias and retains each organization's existing slug.
Migration `organizations.0030_rename_organization_slug_subdomain` then renames
that retained column to `subdomain`, preserving values and uniqueness.
For the sole production organization, both original values are `gos`, so its
address is unchanged.
Before applying the release elsewhere, check whether any organization has a
different nonblank alias: that alias will stop routing, not be copied over.
The migration does not rewrite related data or registered custom domains.
Deploy the schema and application together; older application versions require
the old column names. Reversing `0030` preserves the address values under `slug`;
reversing `0029` does not restore former alias values.

Migration `organizations.0031_consolidate_organization_branding` reconciles the
previously separate platform and team branding. Existing email branding wins
conflicts; missing/null color, contact email, phone, and footer fall back to
legacy `Organization.settings` values and then structured top-level values.
Explicit empty canonical values are retained. The saved email organization name
becomes the shared display name, falling back to the old portal title and then
the current model name. For example, a saved email name of "Girls of Steel
Robotics" becomes the name shown in Platform Admin too; its subdomain is unchanged.
The migration removes obsolete JSON aliases, not unrelated settings, sender
identities, memberships, or domains. Missing settings rows and null JSON are
handled; malformed/non-object settings or an invalid name abort the atomic
migration with an organization-ID-only error for review.

Before deploying, back up the database and review conflicting branding values
through the approved operational process. Deploy this data migration and the
application together while settings writers are stopped; do not allow older
application instances to recreate the retired keys. Verify Platform Admin,
Portal Settings, login help, and an email preview agree afterward. Reversing
`0031` is deliberately a data no-op: it keeps current canonical values and does
not reconstruct conflicting old values. An application rollback therefore
requires a reviewed data-restoration plan, not just reversing the migration.

Migration `organizations.0032_retire_legacy_organization_settings` moves the
remaining legacy settings into `OrganizationSettings.data` before dropping the
old organization JSON column. Existing legacy values win for the previously
shared time-zone/account keys; effective email/payment settings stay canonical,
and nonconflicting custom values are preserved. It handles missing settings rows
and null documents. Ambiguous custom values, malformed JSON, structured-only
policies or portal claims that would become newly active, and inactive
legacy-only email/payment configuration stop the atomic migration with an
organization-ID-only error. Review the affected organization through the
approved operational process and explicitly reconcile its values before retrying;
do not bypass this guard or print sensitive setting contents into logs.

Back up and stop settings writers/jobs before deploying the schema and
application together. Confirm organization-account restrictions, time zone,
custom-host routing, labels, branding, and payment guidance afterward.
The `organization.settings` attribute is also removed. Read through
`get_organization_settings` or `get_organization_setting`, and persist changes
through the settings writers. Constructor arguments, ORM filters/updates, and
`save(update_fields=...)` can no longer reference a `settings` column.
Templates use the `organization_settings` context variable. Reversing `0032`
restores the latest canonical settings into the legacy column, not the
pre-deployment duplicates. This does not change `0031`'s separate
rollback limitations.

Renaming a team's display name does not change its portal address. Changing the
team subdomain changes its hostname without preserving the old address.
Update subdomain-based job arguments, replace shared/bookmarked links, and have
users sign in on the new host. Custom-domain routing follows explicit
organization claims rather than a special subdomain.

Before deploying removal of the old hardcoded GoS hostnames, inventory every
hostname still in use and confirm it has an active, DNS-verified and
operator-activated `OrganizationDomain` record for its owner. A DNS CNAME or a
previously working URL alone does not establish such a record. Existing
free-form custom-domain settings are a temporary compatibility route, not
verified registry records. Confirm trusted host admission and HTTPS as usual;
unconfigured hostnames will return 404 after deployment. No domain records are
created or activated automatically.

## Multi-Tenant Auth & Cutover

- Readiness & cleanup: `report_tenant_account_readiness` (ID-only, read-only; add `--summary-only` to skip the per-ID list) and Platform Admin → Switch-over Readiness group findings into **Fix before the switch-over** (e.g. active members with no login address — run `backfill_account_ownership`), **Worth a look**, and **Normal** (unlinked profiles, unconfirmed login addresses, differing profile emails — no action). Each type states how to fix it. Confirm identity before setting a login address; never link accounts by email alone.
- Login-address backfill: active members without an `AccountOwnership.login_email` cannot sign in after cutover. `python manage.py backfill_account_ownership --organization-id <org> --actor-id <active superuser>` previews (IDs only). Re-run with `--execute --confirm-quiescent` after stopping account/membership writers. It uses only a single verified allauth address, delegates each account to `assign_account_ownership`, and is safe to re-run. Resolve reported skips (`NO_VERIFIED_ADDRESS`, `AMBIGUOUS_VERIFIED_ADDRESSES`, `SHARED_ADDRESS`, `REJECTED`) via Platform Admin → Account ownership; superuser members need a separate platform account and conversion.
- Sender readiness: scoped login codes for a tenant are sent from the tenant sender and fail if its domain is not approved. Check `OrganizationEmailDomain.objects.filter(organization_id=<org>, status="approved")`, or use the platform sender.
- Migrations & DB locks:
  - `organizations.0021_backfill_login_identity_claims`: locks source/claim tables on Postgres and installs triggers; stop writers and rehearse on a copy.
  - `organizations.0022_accountownership_login_email_verified`: tracks initial scoped-login verification; never seed verified state from `User.email` or profile email.
  - `organizations.0027_first_login_profile_coordination`: Postgres triggers coordinating Adult/Student writes with first-login verification; watch lock waits/deadlocks.
- Cutover gate (`SCOPED_AUTH_ROUTES_ENABLED`): Hard-coded setting (not an env var). Keep `False` until:
  1. Account map, ownership dispositions, and fail-closed rollback steps are settled, and the backfill preview reports no unresolved active members.
  2. Ingress confirms `CF-Connecting-IP` is trusted and fails closed (no `REMOTE_ADDR`/`X-Forwarded-For` fallback in prod); disable `INGRESS_IP_PROBE_ENABLED` and redeploy after probing.
  3. Domains, TLS, host routing, cross-tenant denial, and host-bound sessions are verified.
  4. End-to-end check covers auth, invitations, 24h Lead Mentor recovery rules, rate limits, and rollback (outside review only if required by policy/customer).
- Switching on: set `SCOPED_AUTH_ROUTES_ENABLED = True`, deploy, then clear existing (unbound) sessions so every user signs in through their scoped entrypoint; kiosk and sign-out station cookies are unaffected. Sign in to the platform account at `/platform-admin/login/` and confirm a tenant account cannot sign in on another tenant's host.
- Rollback: Quiesce writers, enable `MAINTENANCE_MODE=true` if needed, invalidate host-bound sessions; never restore globally scoped allauth login.

## Caches, Maintenance, Rate Limits & Alerts

- Cache aliases: `security` uses `DatabaseCache` (`security_cache`, created via `createcachetable` in `pre_deploy.sh`) for rate limits, alert cooldowns, and kiosk/sign-out unlock state; `default` is process-local.
- Maintenance mode: `MAINTENANCE_MODE=true` + restart/redeploy returns `503` on web routes (`/health` and WhiteNoise assets stay up; workers/cron are not stopped).
- Profile rate limits & alerts: Mentor detail limits (default 10/60s per profile type/org) and student-access alerts (default >20 distinct students/30m, 6h cooldown) notify `ADMIN_EMAILS` and active local Lead Mentors.

## Email, Webhooks & Retention

- Sending domains: Confirm provider verification and workspace DNS records before enforcing approval requirements; unapproved senders can break login codes.
- toSend webhook: `https://<public-portal-host>/api/webhooks/tosend/` verified with `TOSEND_WEBHOOK_SECRET`; unmatched events go to encrypted quarantine.
- Retention (`--dry-run` first, `--execute` to apply): `cleanup_support_tickets` (1 yr post-closure), `cleanup_email_history` (30d), `cleanup_email_delivery_quarantine` (30d).

## Protected Media & Zero-DB Invariant

- Store sensitive uploads under `MEDIA_ROOT/private/` on persistent storage; Django denies direct `/media/` access to legacy and `private/` paths with zero DB queries (`assertNumQueries(0)`). Confirm proxy/CDN/origin rules separately.
- `transition_private_media` (`--execute` after backup) copies legacy files with SHA-256 verification and keeps originals.
- `cleanup_student_photos` (`--inventory`, then `--execute --confirm-no-writers --confirm-backup` after 90 days) only scans `private/student_photos/`.

## Scheduled Jobs, Data Repairs & Invariants

- Jobs (`--dry-run` first): `send_weekly_digest`, `send_outreach_reminders`, `send_monthly_balances`, `send_calendar_reminders`, `send_application_reminders --organization <subdomain>`, `send_travel_reminders`, `expire_applications --organization <subdomain>`, `audit_digest`.
- Repairs: Prefer Platform Admin previews (audited) before CLI `--execute`: `retire_user_account`, `clear_legacy_role_groups`, `merge_user_accounts`, `find_disconnected_accounts`, `find_duplicate_parents`, `find_disassociated_parents`, `backfill_profile_memberships`, `geocode_student_addresses`.
- Migration invariants: Keep seed commands idempotent, include `reverse_code` (or document why reversal is unsafe), plan batched/low-lock changes for large tables, and keep `EncryptedFileField`/`EncryptedTextField`/`EncryptedCharField` rotation backed by tested snapshots.

## Release Check

1. Validation checks pass (human-executed if AI has no shell access).
2. Env vars, `FILE_ENCRYPTION_KEY`, secrets, webhooks, backups, and pending migrations verified.
3. Post-deploy smoke test of auth, health, protected media, and cross-tenant denial.