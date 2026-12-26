# Operations, CLI Commands, and Reliability

This document defines local development workflows, management commands,
deployment safety requirements, CI validation, and database-maintenance rules.

## Operational Safety Rules

Commands that send messages, alter records, merge accounts, backfill data,
anonymize data, rotate encryption, or otherwise modify production state are
operationally sensitive.

Before running a state-changing command in production:

1. Confirm the target environment and organization scope.
2. Run a supported `--dry-run` mode first.
3. Review affected-record counts and sample output.
4. Confirm backup, rollback, and recovery procedures where applicable.
5. Obtain required approval for destructive, irreversible, or bulk operations.
6. Record the command, operator, date, outcome, and exceptions.

Never run development seed commands or test-data anonymization against production
data. Do not use `--fix`, `--execute`, or `--force` until the proposed changes
have been reviewed.

## Team sending-domain approvals

Before deploying the sending-domain approval requirement, inventory existing
organization notification senders and named sender identities and coordinate
their review. Existing portal-domain verification and legacy custom-domain
preferences do not automatically approve email sending. Unapproved custom
senders can fail, including senders used for login codes; do not assume that
the system sender will be substituted.

For each request, independently confirm that the requesting organization is
authorized to use the domain, that the configured email provider has verified
it, and that the actual sending key is allowed to use it. Only then should a
platform operator approve the request. The approval is a record of that
review, not a live check; revoke it if authorization or provider readiness is
lost. For toSend, obtain domain-specific DNS records from the correct
workspace rather than copying records from another domain or workspace. The
portal does not create toSend domains, install DNS records, or notify support
when a request is recorded.

## Support request retention

Closed help requests and their replies are eligible for deletion one year after
closure. Open requests are not removed. A reply from the requester reopens a
closed request and resets the retention clock when it is closed again. Operators
must configure and monitor a daily scheduler independently; no automatic cleanup
occurs until that is done. Run `python manage.py cleanup_support_tickets --dry-run`
first, then, after the operational approvals and backup review above,
`python manage.py cleanup_support_tickets --execute`. Backups follow their own
retention schedule and may retain deleted requests longer.

## Tenant account transition readiness

The proposed separate-account-per-organization transition is not yet active.
Before planning a migration, the read-only command
`python manage.py report_tenant_account_readiness` reports user and profile IDs
for accounts associated with multiple organizations, platform superusers also
associated with an organization, accounts without an organization, unlinked
profiles, profiles without a membership, profile/login email mismatches, and
login addresses associated with multiple accounts. Both active and inactive
memberships count as associations; incomplete profiles are included. A mismatch
means the User email differs from both populated profile email fields, not that
either value is incorrect. Shared addresses are compared case-insensitively
across User and allauth EmailAddress records, including unverified aliases.

After migration `organizations.0019`, the report also identifies
`STAGED_LOGIN_IDENTITY_COLLISION` between the legacy login-key and reserved
address stores in the same organization or platform scope. It includes
inactive accounts and pending replacements and prints IDs, not addresses.
The same address in different scopes is not a collision. A match does not
establish that accounts belong to the same person.

The report also identifies `STAGED_LEGACY_LOGIN_INVALID` and
`STAGED_RESERVED_LOGIN_INVALID` when a stored staged login address is malformed,
has surrounding whitespace, exceeds the delivery-address limit, or does not
match its normalized key. `STAGED_RESERVED_SCOPE_MISMATCH` identifies reserved
addresses whose organization differs from their owner's, including platform
scope. It checks inactive accounts and pending replacements and prints IDs
only. These findings require individual review; the report does not verify
mailbox control, correct records, or prevent their use by other code.

`STAGED_OWNER_ROLE_MISMATCH` identifies platform-owned non-superusers and
tenant-owned superusers. `STAGED_OWNER_MISSING_MEMBERSHIP` identifies a
tenant-owned account with no membership in its owning organization, while
`STAGED_OWNER_ASSOCIATION_MISMATCH` identifies each other organization
associated with an owned account through a membership or linked profile. The
latter includes any organization associated with a platform-owned account.
Inactive memberships and incomplete profiles count as associations; an inactive
local membership also counts as present, though it does not permit staged login.
These ID-only findings require individual review, not automatic reassignment.
`STAGED_OWNER_LOGIN_UNSET` and `STAGED_OWNER_LOGIN_UNVERIFIED` identify accounts
without an initial scoped login address or whose initial address still needs a
successful code verification, respectively. Neither User nor profile email is
used as a fallback.

Before deploying migration `organizations.0021_backfill_login_identity_claims`,
review a backup and rollback plan, run the report using release code, and
reconcile every collision through a separately approved identity review. Do
not infer ownership from an email match. Stop identity writers during the
preflight and migration; the report itself does not lock them. Migration
`0021` locks the source and claim tables on PostgreSQL, backfills claims, and
installs database triggers. It aborts without changing source identities if a
collision exists. Migration `0020` may already have completed if `0021` fails.
The backfill can hold write locks for its duration; rehearse on a copy first.
It does not enable the staged login flow or make a second tenant safe.

Identity writers include ownership assignment, staged address reservation or
activation, account deletion (which can cascade), and any jobs, scripts, admin
actions, or direct database edits affecting either staged identity table. For a
consistent full readiness report, also pause account, profile, membership, and
allauth-address changes. Ordinary allauth login does not itself write the staged
identity tables. Use maintenance mode if all writers cannot otherwise be
identified and stopped.

An approved rollback of `0021` removes the triggers and derived claims but
preserves source identities; quiesce writers and coordinate application code
and schema versions. After rollback, cross-store uniqueness is no longer
database-enforced. Restoring an older application or database still requires
the normal reviewed operational procedure.

Migration `organizations.0022_accountownership_login_email_verified` adds an
initial scoped-login verification timestamp and enforces that a verified
identity has both its address and normalized key. An ownership assignment may
set the reviewed initial login address as pending verification; it must not
copy an address from `User.email` or a profile. The first successful scoped
login code marks that address verified and records an audit event. Session
binding rejects unverified identities. Migration `0022` does not replace the
live allauth routes or enable scoped authentication; do not treat it as a
completed authentication cutover.

The scoped tenant and platform login/logout routes, session guard, recovery
workflows, and support handoff are implemented, but
`SCOPED_AUTH_ROUTES_ENABLED` remains `False` until the coordinated cutover.
Render support states that public requests pass through Cloudflare, which
rejects client-supplied `CF-Connecting-IP` values and applies that header, while
private-network requests do not include it. The staged login and recovery
rate-limit paths use only `CF-Connecting-IP`; they fail closed if it is absent
or invalid and never fall back to `REMOTE_ADDR`, `X-Forwarded-For`, or another
header. A root-host probe matched the operator's known client IP for a normal
request, and a request carrying a forged header received Cloudflare error 1000.
That observation does not establish behavior on all other relevant paths.
Keep `SCOPED_AUTH_ROUTES_ENABLED` false until ingress evidence, the reviewed
account map, and the independent end-to-end security review have passed their
release checks. The allauth routes at `/accounts/` remain live while disabled;
adding the separate routes does not complete tenant isolation.

The staged enabled mode selects a URL configuration without allauth routes.
Legacy login GETs redirect to tenant or platform login, other allauth requests
are rejected, and Django admin password-login POSTs are blocked. Scoped
logout is POST-only; unbound sessions must sign out and authenticate again.
`SCOPED_AUTH_ROUTES_ENABLED` is a hard-coded setting, not an environment
variable. Enabling it requires a separately reviewed cutover release; do not
enable it or onboard another organization until all gates pass.

In scoped tenant authentication, required organization-email policy is checked
at challenge issuance, challenge consumption, and session binding. It also
applies when assigning or converting an initial tenant login address, bootstrapping
a Lead Mentor invitation, and proposing an account-recovery replacement. The
policy uses active local membership roles and the configured organization
domain, including its accepted subdomains. It does not change the live allauth
behavior while the scoped routes remain disabled, and it does not replace
verification or reviewed ownership assignment.

When scoped routes are enabled, a Lead Mentor invitation may create a new
tenant-owned account after verification at the invitation address. An existing
tenant-owned identity must sign in instead; email matches never link existing
accounts. A second reviewer is not required for this invited Lead Mentor
bootstrap. The staged tenant login can also create a new account for one
eligible unlinked role profile after code verification; shared local profile
addresses block account creation until corrected. It does not attach existing
accounts by email. Staff-assisted recovery requires a different authorized
account to review and never permits a requester to approve their own request.
For a target with an active Lead Mentor membership, only a platform superuser
on the root domain may approve; the old login address is notified and replacement
code issuance waits 24 hours from the request. The application distinguishes
accounts, not humans, so a separate person must perform and attest to that
review. Other tenant-account requests may be reviewed by a different active
Lead Mentor in the same organization or by a platform superuser on the root
domain; platform and cross-organization cases require a platform superuser.
Verification codes expire after ten minutes, but
challenge records are retained until their invitation is deleted; backups
follow their own retention schedule. If initial invitation delivery fails, a
platform administrator can retry the pending Lead Mentor invitation from the
organization's Invitations tab after correcting delivery settings. Retrying
refreshes the expiration and records the administrator as the inviter.
The cutover and second-organization onboarding remain
blocked by the other release gates.

Migration `organizations.0027_first_login_profile_coordination` adds
PostgreSQL triggers that coordinate all Adult and Student writes with staged
first-login verification, even when scoped routes are disabled. They can add
lock waits and PostgreSQL may abort a transaction on deadlock; review the
deployment and rollback plan before applying this migration. SQLite uses its
database-wide write lock. No profile data is changed by the migration. The
bootstrap scans the tenant's profile contact addresses for casefold-equivalent
duplicates; assess its cost on the target dataset before enabling routes.
Test database migrations are not approval to apply it to a shared environment.

`AMBIGUOUS_LOCAL_PROFILES` and `ALUMNI_LOCAL_PROFILES` identify a user linked
to both a complete Adult and Student profile in the same organization. They
report user, organization, and profile IDs, including inactive accounts and
memberships. `ALUMNI_LOCAL_PROFILES` means the Adult is marked alumni and the
Student graduated: tenant announcements, mentor/Lead Mentor/alumni action-item
emails, and calendar reminders choose that Adult's contact. Other pairs remain
ambiguous and are skipped for those messages. Actual delivery also depends on
role, activity, eligibility, and a usable contact. Different-organization
profiles are not counted as a local pair. Review findings without assuming
identity or unlinking either profile automatically. Student and parent
action-item recipients use their matched profiles directly. No report finding
marks a Student graduated or alters an account.

The report prints no addresses or names and performs no writes. Its IDs and
results are still sensitive operational data: restrict report access. Findings
are not identity verification, and the command does not create, split, merge,
or assign accounts. Review each finding and the eventual migration procedure
before any production change. A clean report does not establish that the current
authentication flows are tenant-isolated.

After migration `organizations.0014_accountownership`, the staged command
`python manage.py assign_account_ownership --user-id <id> --organization-id <id> --actor-id <superuser-id>`
previews a single assignment without writes. The user must not be a superuser,
all their active and inactive membership rows must belong to that organization,
and any linked Adult and Student profiles must also belong to it. An account
without a membership, a cross-organization account, or an account with a
conflicting existing owner is rejected; no email matching is used. Already
matching ownership is left unchanged.
After confirming the person's identity and intended login address using
evidence other than an email match,
`--login-email` may assign that address as the initial scoped identity. The
address is never inferred from User or profile email, is omitted from command
output and audit details, and remains pending until verified by login code.
The address must not already be claimed by an account or reservation in that
organization; the same address may be used in a different organization.

The command is not part of an authentication rollout and must not be used in
production until that rollout is implemented and approved. Once approved,
execution additionally requires `--execute --confirm-quiescent`: stop all
account, profile, and membership writers first, including background jobs and
other operators. The flag is an operator assertion, not a lock on every
possible writer. Each assignment is transactional, records the specified
active superuser as its audit actor, and rolls back if audit logging fails.
Production execution requires the normal separate operational approval. The
command does not assign platform accounts or split combined platform/team
accounts.

### Preparing the tenant-account transition and rollback map

Before a cutover, run `report_tenant_account_readiness` using the reviewed
release code in the approved environment, then prepare an access-restricted,
ID-only mapping for individual review. Record the source user ID, platform
superuser status, every active and inactive membership with organization and
role, linked profile IDs and organizations, any existing ownership scope and
login-verification state, proposed disposition, evidence reference, reviewing
platform administrator, review date, and rollback action. A second reviewer is
not required for individual existing-account ownership assignments. Do not
copy login addresses, profile contact details, names, or other personal data
into the mapping; address
selection belongs in the separately controlled identity-review and assignment
workflow. Restrict access to the report and mapping because IDs and role
associations are sensitive operational data.

Review combined platform/team superusers individually. Never convert a
superuser to a tenant account or move its ownership based only on membership,
profile location, or email. If both platform and tenant access are retained,
the reviewed disposition must identify separate platform and tenant accounts;
the platform account remains platform-scoped and the tenant account must pass
the normal tenant ownership and initial-address review. Keep an account
unassigned when the intended scope is unclear. For unassigned users and legacy
profiles, use profile and membership associations only as evidence to review,
not as identity proof; preserve existing links unless a separately approved
record-change procedure authorizes a specific change. A pending invitation or
matching invitation email does not assign ownership or establish login identity.

The rollback column must describe a fail-closed account and session disposition
for each proposed change. If the scoped cutover must be rolled back, stop
identity writers, enter maintenance mode as needed, invalidate or expire
host-bound sessions, and keep scoped authentication unavailable until the
corrected release is ready. Do not restore globally scoped allauth login or let
legacy unbound sessions bypass reauthentication. Preserve the reviewed mapping,
audit trail, and recovery evidence for reconciliation; database or migration
rollback requires its own approved backup and operational procedure.

This procedure prepares the review artifact; it does not itself approve any
identity assignment or establish that a real-data mapping has been completed.
No production or shared-environment mapping or account changes are performed by
the application implementation workflow.

Platform Administration's **Account Readiness** page displays the same ID-only
findings as the report, with finding-type filters and links to User Support for
referenced users. It is read-only and available to active platform superusers
on the platform host. Findings can overlap and are not identity evidence.
Profile findings link to a profile inspection page where a platform superuser
can correct personal and organization contact emails, including clearing a
shared address. Validation remains organization-scoped; profile edits do not
change existing login identities, recovery requests, or User email. An edit
records the changed field names, but not the addresses, in the audit event.
Unlinked profiles remain unlinked; their updated contact addresses can affect
eligibility for the staged first-login verification flow. User Support's
**Review ownership** action uses the same single-account assignment checks as
the command above, including the requirement to stop account, profile,
membership, and identity writers. The administrator must confirm the person's
identity and intended organization; the initial login address is entered
explicitly and remains unverified until the code is checked. Neither page
infers ownership from contact email or creates or links a user. Superusers cannot
be assigned to a tenant through this action. Production use requires the
separate operational approval described above. The full readiness report is
recomputed on each request; plan for database load before using it on a large
dataset.

For an individually reviewed combined platform/team superuser, **Prepare
separate platform account** creates a new platform-owned superuser with an
unusable password and a separately entered, unverified login address. It does
not alter the existing account or enable login. No address is inferred from
another account or profile. After the approved scoped cutover, the new platform
account must verify that address and establish a root-host-bound session.
Only that separate authenticated platform account can use **Review
conversion** to preserve the original user and team references while removing
its superuser and Django staff flags and assigning an explicitly entered,
unverified tenant login address. The existing Lead Mentor permission group is
added if needed to preserve that role's Django permissions. Conversion is
unavailable while scoped authentication is disabled. It requires an active
local Lead Mentor membership, no other-organization memberships or profiles, no direct
permissions or non-role groups, and confirmation that account, profile,
membership, and identity writers are stopped. This confirmation is an
operator assertion, not a maintenance lock. Both operations are
transactional and fail closed if audit logging fails. They do not split
cross-organization records, revoke arbitrary direct database privileges, or
replace a reviewed backup, account map, and fail-closed rollback procedure.
Production use requires separate operational approval; preparing an account
does not pass the cutover or onboarding gates.

### Cutover evidence checklist

Keep the following evidence in access-restricted operational storage, not in
the repository. Record the release commit, environment, observation time,
operator, result, and evidence reference for each gate, plus the independent
reviewer for the end-to-end security review.
Recheck evidence after a relevant deployment, DNS, ingress, or account change.
Do not enable scoped routes or onboard a second organization on the strength
of local tests or this checklist alone.

1. **Account map and recovery.** Use the readiness page or the ID-only report
   on the reviewed release to identify findings. Findings can overlap and are
   not a count of distinct people. Build the restricted per-account map above,
   including proposed no-change or deferred dispositions where appropriate.
   A platform superuser must review the intended scope, initial address
   evidence, and rollback for each account; unresolved accounts must not be
   assigned by inference. Reconcile all accounts needed at cutover,
   including a separate platform superuser and tenant accounts. Verify a
   backup, access recovery, and a fail-closed rollback plan. The existing
   assignment command cannot create platform ownership, split combined or
   cross-organization accounts, or link profiles. The separate platform-account
   and combined-account tools above still require an individually reviewed
   disposition and an approved operational procedure. Do not execute them or
   the command against shared data without separate operational approval.
2. **Deployed ingress.** With the hosting operator, inventory every public,
   custom-domain, direct-origin, and private path to the application. Obtain
   provider configuration or confirmation that untrusted clients cannot
   bypass the trusted boundary, and that each public path supplies one genuine
   client `CF-Connecting-IP` rather than accepting a client-chosen value.
   Verify through each deployed path using an approved, access-controlled
   observation method: compare a request from a known test client with requests
   supplying a different valid address and malformed or duplicate headers.
   A spoofed value must be rejected before reaching the app or replaced by the
   actual client address; it must never be accepted as the resolved address.
   Confirm that private or missing-header paths cannot issue codes. If the
   application-side header cannot be observed safely, this gate remains open;
   a successful HTTP response alone is not evidence. Do not expose a public
   diagnostic endpoint or record raw headers, addresses, tokens, or real user
   data in the evidence. Coordinate any instrumentation or deployment changes
   under separate approval.

   For an approved check, the temporary
   `/platform-admin/ingress-ip-probe/` page can compare the `CF-Connecting-IP`
   received by Django with the operator's independently determined public IP.
   It is disabled by default; setting `INGRESS_IP_PROBE_ENABLED=true` and
   restarting the web service enables it only on the platform root host for
   active superusers. It uses CSRF protection and non-cacheable responses.
   Enter the public IP of the browser running the check; the page sends a
   baseline request followed by a request containing the reserved test address
   `203.0.113.42`. Only comparison results are returned, not IP addresses;
   the application does not persist or deliberately log the submitted or
   received values. Hosting access logs remain subject to provider settings.
   Do not include your IP, cookies, headers, or browser request exports in
   shared evidence. Confirm in the browser's Network panel that the second
   request actually sent the test header. A normal result of `matches_expected`
   for both requests is consistent with the header being replaced; a
   `matches_test_value` result is a failure. A different, missing, invalid,
   blocked, or failed result requires investigation; an HTTP rejection alone
   does not establish which layer rejected the request. The operator observed a
   root-host normal match and a forged-header request rejected with Cloudflare
   error 1000, which Cloudflare documents as a possible response to that header.
   The operator reported no intended private-network web callers.
   The probe tests only its root host and route and does not by itself prove
   behavior on custom domains, direct-origin paths, or duplicate headers.
   Set `INGRESS_IP_PROBE_ENABLED=false` or remove it and restart/redeploy
   immediately after the check. The independent reviewer must assess the
   remaining deployed paths and evidence before cutover.
3. **Domains and isolation.** Verify DNS and valid HTTPS certificates for the
   platform, intended tenant hosts, and any custom domains, plus host admission
   and rejection of unrecognized hosts. A DNS TXT proof alone is insufficient.
   In an approved isolated environment with synthetic test accounts, verify
   root-versus-tenant routing, same-email separate identities, cross-tenant
   access denial, host-only cookies, and rejection of unbound or copied sessions.
   Confirm the actual deployment configuration and certificates separately;
   synthetic tests do not establish production isolation.
4. **Independent security review and release.** Have an independent reviewer
   examine the exact release and evidence across authentication, invitations,
   recovery, sessions, impersonation, rate limiting, tenant isolation, and
   rollback. Specifically verify the forced organization-email policy at each
   scoped authentication and recovery boundary, and verify that Lead Mentor
   recovery requires root-domain platform review, old-address notice, and the
   24-hour delay. Confirm reviewer independence outside the application; a
   second account alone is not proof of a second person. Resolve findings and
   record sign-off before the coordinated cutover. Confirm required migrations
   are deployed and that release-specific validation and rollback preparations
   are complete. Production migration, account modification, deployment, and
   configuration changes require their own approvals; never restore globally
   scoped login as a rollback.

### Lead Mentor notification contacts

Before deploying the profile-contact change for sliding-scale reviewer notices,
critical delivery alerts, or application-submission notices, run the read-only
`python manage.py report_lead_contact_readiness --organization <slug>` from
the release code in an approved environment with access to the data being
checked. The command is not available in older deployed code; it may be
deployed separately ahead of the behavior change or run using release tooling
before the cutover. A staging copy can help rehearse but may be stale.
Omit `--organization` to report every organization, including inactive ones.
The report uses the same contact selection and validation as those notices:
active Lead Mentor memberships and active users need a complete, same-tenant
Adult profile with a valid personal email, or an organization email when the
personal email is blank. An invalid personal email does not fall back.

Findings identify users and organizations by ID, never by name or email.
`NO_LOCAL_PROFILE`, `NO_CONTACT`, and `INVALID_CONTACT` identify recipients
that would be skipped; `NO_USABLE_CONTACT` means no Lead Mentor in that
organization would receive these notices, including when there are no active
Lead Mentors. IDs are still sensitive operational data; restrict report access.
The report reads only and sends no email. It does not verify mailbox control,
provider delivery, or alert monitoring; correct profiles through the normal
authorized workflow and rerun it before release.

For `NO_LOCAL_PROFILE`, review the identified account and its Lead Mentor
membership: the account may have no Adult profile or may be linked to one in
another organization. Confirm the person's identity and the intended account
and organization independently; a matching email alone is not proof. Do not
attach a tenant profile to a platform account, move a foreign profile, or
remove a membership merely to clear the finding. Review `NO_USABLE_CONTACT`
against the organization's intended status and staffing; an unused or inactive
organization is included in the unfiltered report too.

### Reviewing historical application answers

After applying the application-answer migrations through the approved deployment
process, the read-only command
`python manage.py report_application_answer_backfill --organization <slug>`
lists approved or converted student applications with no linked student,
inconsistent ownership, or malformed experience data. It reports application IDs
and reasons, not answer text or foreign profile details. Approved applications
without a converted student normally remain unlinked until conversion. Review
exceptions in the organization-scoped application review workflow; do not infer
identity from a shared email or reassign inconsistent records automatically.
Add `--check-copied` to also list linked applications whose nonblank recognized
historical answers are not reflected on the linked student profile. This compares
current source data with stored answers; differences do not prove why an answer
is missing or whether the migration ran. The command does not change records.
Valid answers from linked applications were copied without overwriting existing
student fields. Reversing the data migration leaves these answer records in place;
the source application data is not changed by the backfill. Reversing the
preceding schema migration drops the answer table and all its records, including
any created after the backfill; preserve a backup before rolling back that far.

## Temporary Maintenance Mode

Set `MAINTENANCE_MODE=true` on each web service instance and restart or redeploy
the processes to return a non-cacheable `503 Service Unavailable` page for
application requests. All visitors, including signed-in users and platform
superusers, see the same page. Set the variable to `false` or remove it, then
restart or redeploy the processes to restore normal access.

Static assets served by WhiteNoise and the real `/health` endpoint remain
available; health probes continue to report actual database and email status.
APIs and webhooks routed through Django also receive `503`; confirm that their
callers retry as appropriate or pause external delivery. Maintenance middleware
runs only for web requests, so it does not stop background workers, scheduled
jobs, or other external services. It also cannot help if the application fails
before it can start. Confirm the deployment platform's health-check and restart
behavior before relying on this switch during an incident.

## Profile Rate Limiting

Student and adult detail requests from Mentors are each limited to 10 requests
per rolling 60-second window by default. Each profile type has a separate budget
per user and organization; repeated requests count. Lead Mentors and platform
superusers are exempt.
The limit and window can be configured with
`PROFILE_RATE_LIMIT_COUNT` and
`PROFILE_RATE_LIMIT_WINDOW_SECONDS`. Both profile limits are controlled
by `PROFILE_RATE_LIMIT_ENABLED` and are disabled during automated tests
unless explicitly enabled by the test. The previous `STUDENT_PROFILE_RATE_LIMIT_*`
environment variable names remain supported as fallbacks.

The limiter uses Django's default cache and atomic cache `add` operations.
Configure a shared cache backend, such as Redis, in multi-worker or multi-server
deployments; `LocMemCache` only coordinates requests within one process. If the
cache is unavailable, profile requests from Mentors fail closed with HTTP 503.
The shared 429 page uses the current organization's configured public contact
email or email reply-to address; it does not fall back to another organization's
contact address.

## Student Profile Access Anomaly Alerts

Student views by non-Lead Mentors are monitored for more than 20 distinct
student profiles in a rolling 30-minute window by default. A `SECURITY_ALERT`
audit event and email notification are also generated when an authorized Mentor
is blocked by the student-profile rate limit. Configure the threshold, rolling
window, and per-user/per-organization cooldown with
`PROFILE_ACCESS_ALERT_THRESHOLD`, `PROFILE_ACCESS_ALERT_WINDOW_SECONDS`, and
`PROFILE_ACCESS_ALERT_COOLDOWN_SECONDS`.

Notifications are sent to `ADMIN_EMAILS` and active Lead Mentors belonging to
the affected organization. Use a shared cache backend across workers for
consistent six-hour debounce; if the cache or email backend is unavailable, the
profile response remains available and the failure is logged. Review
`docs/security.md` for tenant attribution and alert-content limitations.

## Protected Media Files

For a directory-by-directory map and a safe review process for older uploads,
see [`media-directory.md`](./media-directory.md).

Student photos and signed application submissions are stored beneath the
existing `MEDIA_ROOT`, in organization-scoped random paths under `private/`.
The application denies direct `/media/` requests for those paths and for the
legacy `photos/students/` and `application_documents/` directories; authorized
student-photo, applicant, and staff endpoints stream the file from its stored
path. Existing uploads are not moved or deleted automatically.

The current application setting uses the relative path `media/`. Before a
deployment, confirm that this resolves inside the existing persistent Render
disk mount and is not an ephemeral service-filesystem location. Do not change
the mount or bulk-move files as part of this application change. Any future
copy or cleanup requires a separately reviewed backup, inventory, validation,
and approval plan. A proxy, CDN, or storage origin that bypasses Django must
also deny the sensitive legacy and `private/` prefixes; review any cached
copies of previously public URLs separately.

After deploying the protection, verify that anonymous direct requests to both
legacy and new sensitive media paths are denied, authorized same-tenant photo
and document endpoints still work, and foreign-tenant requests are denied.
Perform these checks through the actual proxy/CDN path as well as Django when
those services can serve files independently.

### Transitioning existing uploads

`programs.management.commands.transition_private_media` inventories legacy
student photos and signed application submissions. It is read-only by default:

```bash
python manage.py transition_private_media
```

Review the aggregate counts and any manual-review reasons before an approved
execution:

```bash
python manage.py transition_private_media --execute
```

The command only accepts the known `photos/students/` and
`application_documents/` source prefixes and the filesystem storage rooted at
`MEDIA_ROOT`. It checks tenant ownership, copies each eligible file to its
model-generated random private path, verifies the copied bytes with SHA-256,
and updates the reference in a per-record transaction only if the stored path
is unchanged. Already-private files are validated and skipped. A nonzero result
means at least one record needs manual review; successful records from that run
may already have been committed, so inspect the summary and rerun after review.

Before any real execution, make and verify a coordinated database and complete
`MEDIA_ROOT` backup, confirm `MEDIA_ROOT` is on the persistent disk, and ensure
the Django server and any proxy, CDN, or storage origin deny direct access to
the sensitive legacy paths. The command never deletes or overwrites source
files. A rollback may restore a database reference to its retained source only
while that source remains present; new private copies left behind by a failed
or rolled-back attempt are orphans and must be inventoried separately, not
automatically deleted. Keep legacy originals until a separate reviewed cleanup
and approval; a successful transition does not purge previously cached copies.

### Retaining replaced private student photos

Replacing a student's photo does not immediately delete the previous file. Its
historical path remains in the tracked student record, and the old private file
can be retained for a 90-day recovery window before an operator removes it. Use
the photo-only `cleanup_student_photos` command:

```bash
python manage.py cleanup_student_photos
python manage.py cleanup_student_photos --inventory
python manage.py cleanup_student_photos --execute --confirm-no-writers --confirm-backup
```

The default is a read-only preview. `--inventory` records the first observed
time, file size, and SHA-256 identity of each unreferenced file and does not
delete files. The 90 days begin at that inventory time; an orphan first
discovered later receives a new 90-day window. If file contents change or
student/adult history shows the path was reused after inventory, run inventory
again to restart its retention clock. Current references in any file field,
including references in another organization, prevent deletion. Historical
paths alone are not active references and remain in history after the physical
file is removed.

Before `--execute`, make and verify database and complete `MEDIA_ROOT` backups,
pause web and background writers, review a fresh preview, and supply both
confirmation flags. The command rechecks references, history, and file identity
before removing eligible files; if a run reports an error, some earlier eligible
files may already have been deleted. Restore, if needed, from the verified
backup; there is no in-app rollback action. Backup snapshots may retain photo
copies according to their own retention schedule.

This command only scans `private/student_photos/`. It does not remove legacy
`photos/students/` files, signed application documents, or other media. Review
those separately; do not broaden this command's scope as part of a routine run.

## Local Development Commands

| Task                     | Command                                                                      | Scope / safety                                                |
|--------------------------|------------------------------------------------------------------------------|---------------------------------------------------------------|
| Install dependencies     | `pip install -r requirements.txt` then `pip install -r requirements-dev.txt` | Local development and CI                                      |
| Run migrations           | `python manage.py migrate`                                                   | Local development; follow deployment procedures in production |
| Create superuser         | `python manage.py createsuperuser`                                           | Local development unless explicitly approved                  |
| Seed development data    | `python manage.py seed_db --organization <slug>`                             | Existing organization only; development only; idempotent      |
| Seed mentor agreement    | `python manage.py seed_mentor_agreement`                                     | Development/test only unless explicitly approved              |
| Start development server | `python manage.py runserver`                                                 | Development only                                              |
| Start production server  | `./start.sh`                                                                 | Deployment-managed environments only                          |
| Build frontend bundle    | `npm ci && npm run build`                                                    | Local development and CI                                      |
| Run frontend tests       | `npm run test:js`                                                            | Local development and CI                                      |
| Run backend tests        | `python manage.py test --parallel`                                           | Local development and CI                                      |
| Run CI suite             | `.\run_ci.ps1` or `./run_ci.sh`                                              | Run before review                                             |
| Coverage report          | `coverage run manage.py test --parallel; coverage combine; coverage report`  | Local development and CI                                      |

## Background Digests and Scheduled Tasks

Scheduled commands may send external communications. Manual production runs must
use `--dry-run` first when the command supports it.

| Task               | Command                                                   | Notes                                                   |
|--------------------|-----------------------------------------------------------|---------------------------------------------------------|
| Weekly Digest      | `python manage.py send_weekly_digest --days-ahead 7`      | Supports `--role`, `--date`, and `--dry-run`            |
| Outreach Reminders | `python manage.py send_outreach_reminders --days-ahead 1` | Supports `--date` and `--dry-run`                       |
| Monthly Balances   | `python manage.py send_monthly_balances --all-balances`   | Supports `--days-back`, `--student-id`, and `--dry-run` |
| Calendar Reminders | `python manage.py send_calendar_reminders --days-ahead 3` | Supports `--dry-run`                                    |
| Application Reminders | `python manage.py send_application_reminders --organization <slug> --dry-run` | Required tenant scope; supports `--limit` (maximum 1,000) |
| Travel Reminders | `python manage.py send_travel_reminders --dry-run` | All active organizations by default; optional `--organization <slug>`; `--limit` per organization (maximum 1,000); not scheduled automatically |
| Application Expiration | `python manage.py expire_applications --organization <slug>` | Read-only by default; destructive `--execute`; supports `--limit` (maximum 500) |
| Audit Digest       | `python manage.py audit_digest --days 7`                  | Generates a summary of critical audit events            |

Scheduled commands must be safe against accidental duplicate execution where
practicable. Changes to recipient selection, message templates, scheduling, or
delivery behavior require regression tests.

Application expiration is not scheduled automatically. First run
`python manage.py expire_applications --organization <slug>` and review the
count-only summary. The command includes existing eligible applications and
uses the recorded applicant-progress timestamp, with `updated_at` as a legacy
fallback. It permanently deletes eligible application rows and files under the
matching organization/application storage prefix only when `--execute` is
provided. Completed applications and submissions awaiting staff review are
excluded. The command writes a deletion audit event and fails closed on
inconsistent ownership or unsafe paths. Because storage and database operations
are not atomic, inspect any reported failures before retrying; partial file
removal may have occurred. Do not execute this command against shared, staging,
or production data without separate operational approval. No scheduler or
deployment configuration is changed by this feature.

Application reminders are not scheduled automatically. The `--dry-run` mode is
read-only and reports a count without creating ledger claims, displaying
recipients, or sending mail. Before scheduling delivery for an organization,
verify its email configuration and tenant URL, review dry-run counts, and
choose an operational cadence that keeps each run within a bounded `--limit`.
Schedule only the non-dry-run command after those checks; no scheduler or
deployment configuration is changed by the feature.

A deployment's own scheduler (for example, operating-system `cron`) is
responsible for actually invoking these two commands on a recurring basis; the
application does not provide one. A reasonable cadence, once dry-run output has
been reviewed per organization, is running `send_application_reminders` hourly
(it is claim-based and safe to run more often than the 48-hour inactivity and
3-day deadline windows it checks) and `expire_applications --execute` once
daily, both invoked once per organization slug, for example:

```cron
0 * * * * /path/to/venv/bin/python manage.py send_application_reminders --organization <slug>
15 2 * * * /path/to/venv/bin/python manage.py expire_applications --organization <slug> --execute
```

Adjust paths, timing, and the organization list for the deployment; this is
illustrative only and is not itself a scheduler configuration change.

Each trigger is claimed before transport and recorded in the tenant-scoped
reminder ledger. A confirmed pre-send `failed` outcome may be retried on a later
run. A transport `unknown` outcome or a `pending` claim left by an interrupted
process is not automatically retried: review the application’s email history
and provider records before taking an operator-approved recovery action. Do not
clear or reset uncertain claims based only on the command summary; the system
does not guarantee exactly-once delivery.

Travel reminders are not scheduled automatically. Preview all active organizations
with `python manage.py send_travel_reminders --dry-run`, or select one with
`--organization <slug>`. The command does not create claims or send mail in
dry-run mode, and its summary combines counts across selected organizations.
The `--limit` applies separately to each organization (default 200, maximum
1,000). It checks for outstanding approval, current signed-form, and
required-departure actions three days after signup and seven days and one day
before the selected departure (or event start when no departure is selected),
using the organization's configured time zone. Before arranging a daily schedule,
verify each organization's email settings and review its dry-run counts using
`--organization`. A cron job can invoke `python manage.py send_travel_reminders`
to process all active organizations. Delivery
claims and outcomes are tenant scoped; uncertain or interrupted claims and
no-recipient outcomes are not automatically retried. Leads can see missing
eligible guardian contacts and unresolved reminder outcomes on the travel roster.
No scheduler or deployment configuration is changed by this feature.

Lead Mentors can also confirm manual reminders from an upcoming trip. These are
tracked separately, at most once per signup per organization-local day, and do
not suppress scheduled reminders. Failed, uncertain, and no-recipient attempts
also count toward that day's manual limit; review the roster and email history
before following up.

## Email History Retention

Email history is retained for 30 days. The cleanup command is dry-run by
default:

```bash
python manage.py cleanup_email_history
python manage.py cleanup_email_history --execute
```

The dry run reports the number of eligible records. `--execute` deletes history
records older than 30 days, including their associated recipient addresses.
Schedule a daily `--execute` run to enforce retention; the application does not
configure that scheduler. Do not execute it against production or shared data
without the required operational approval. Backups may retain copies beyond the
application-level retention period.

## toSend Delivery Webhook

The application already accepts toSend bounce and complaint events at
`https://<public-portal-host>/api/webhooks/tosend/`. To enable tracking, an
authorized operator must configure that public HTTPS URL in toSend, enable both
event types, and configure a webhook signing secret. Set the same secret as
`TOSEND_WEBHOOK_SECRET` on every application instance through the deployment's
secret-management mechanism; do not put it in source control. Restart or
redeploy as required by the hosting platform. Production requests are rejected
when the secret is missing or the signature is invalid. The send API key and
webhook secret are separate credentials.

After an approved deployment, verify the provider's test request reaches the
endpoint and receives a successful JSON response. A test event alone does not
prove tenant correlation: verify that separately in a safe test environment
using an actual tracked send and matching signed event. Lead Mentors can review
verified issues in Dashboard → Email Issues. Unmatched events are quarantined,
not shown to a tenant; see [Email Architecture](architecture/email.md) for
correlation restrictions. toSend does not retry failed or slow webhook requests,
so monitor endpoint failures and consult provider logs for missed events. The
webhook reports bounces and complaints, not proof of delivery or reading.

Changing provider or deployment configuration requires the normal operational
approval; documenting these steps does not configure the webhook or scheduler.

## Email Delivery Quarantine

Signed provider events without a unique trusted outgoing-message mapping are
retained in encrypted quarantine and are reviewable only by active platform
superusers on the root platform domain. Historical delivery events are not
backfilled, reassigned, or deleted by the schema migrations; because they
default to unverified, they remain hidden from tenant lists, badges, counts,
resolution actions, and audit summaries pending a separate review.

The retention command is dry-run by default:

```bash
python manage.py cleanup_email_delivery_quarantine
python manage.py cleanup_email_delivery_quarantine --execute
```

It reports only a count. `--execute` deletes only quarantine rows whose
`received_at` is at least 30 days old; it does not touch verified delivery
events or historical `EmailDeliveryEvent` rows. Do not execute it against
production or shared data without separate operational approval. A daily
scheduled `--execute` run is a release prerequisite to enforce retention, but
no scheduler or deployment change is included here. Until an operator separately
approves and configures that schedule, the 30-day retention deadline is not
operationally guaranteed.

## Data Management and Reconciliation Commands

These commands may inspect, alter, merge, or anonymize application data. Run
their read-only or `--dry-run` form first whenever available.

### Platform Account Investigation

Before running the account commands below, platform superusers can review the
evidence read-only under Platform Admin → Account Investigation
(`/platform-admin/users/disconnected-accounts/`), or from the Investigate
button in the user directory. The account and profile pages show login
addresses, memberships, roles granted by the legacy group fallback, current and
historical profile links (from profile history snapshots), the
`PROFILE_LINK_CHANGED` audit trail, records referencing the account, and which
profile live code login would automatically link next. The disconnected
accounts report labels each `find_disconnected_accounts` suggestion as
supported, contradicted, or unknown by profile history. A suggestion that
history contradicts should not be linked without independent verification.
Opening an account or profile page writes a `SENSITIVE_DATA_VIEW` audit entry.
Viewing these pages never changes data; changes happen only through the
confirmed repair actions below.

### Platform Account Repairs

The investigation pages offer three repairs for floating accounts (accounts
not linked to any Student or Adult profile). Each opens a preview page, also
audited as `SENSITIVE_DATA_VIEW`, and applies only after the operator enters a
reason and confirms. The preview carries a fingerprint of the account's login
addresses, groups, permissions, memberships, profile links, and ownership; if
any of these change before confirmation, the repair is refused and a fresh
preview is shown. Staff, superuser, and profile-linked accounts are always
refused. Every repair records the signed-in superuser as audit actor and the
reason in the audit notes, and rolls back if that audit entry fails. Do not put
email addresses in the reason.

- **Retire account** (`retire_user_account`): for a duplicate login that should
  no longer exist. It deactivates the account, sets an unusable password,
  replaces the username with `retired-user-<id>`, clears the account email,
  deletes its login addresses and calendar feed token, removes its groups and
  user permissions, and deactivates its memberships. Accounts with staged
  ownership are refused. The account row, history snapshots, audit entries,
  and records that reference it are kept, so nothing is deleted from the
  history. Removed addresses are recorded only in encrypted
  `LOGIN_ADDRESS_REPLACED` audit details, never in the plaintext audit
  payload. A retired account cannot be linked to a profile. To undo, restore
  the account manually from the encrypted audit details after review.
- **Remove legacy role groups** (`clear_legacy_role_groups`): for an account
  with no membership rows whose LeadMentor, Mentor, Parent, or Student group
  gives it that role in every organization. It removes only those groups,
  records `ROLE_CHANGED` with the group names before and after, and leaves the
  account active.
- **Link profile**: available from an unlinked profile page (enter a user id)
  or from **Review link** on a disconnected-accounts suggestion. It runs
  `find_disconnected_accounts --fix` with the operator as actor, the reason,
  and the reviewed profile revision and account fingerprint. When profile
  history contradicts the pair, the operator must also acknowledge that
  history before the link is applied.

Both commands can also be run from a shell. Without `--execute` they print the
preview and fingerprint and change nothing:

```bash
python manage.py retire_user_account --user-id <pk>
python manage.py retire_user_account --user-id <pk> --execute \
  --reason "<why>" --expected-fingerprint <fingerprint> --actor-id <superuser-pk>
python manage.py clear_legacy_role_groups --user-id <pk> [same --execute options]
```

`--execute` requires `--reason`, `--expected-fingerprint` from the preview,
and `--actor-id` of an active superuser.

### Platform Profile Cleanup

Platform Admin **Profile Cleanup** has five tabs, mostly built on the commands
below.
Report pages are read-only. Each repair opens a preview (audited as
`SENSITIVE_DATA_VIEW`) and applies one finding at a time only after the operator
enters a reason and confirms. The repair rechecks the preview under row locks,
records the operator as audit actor with the reason, and rolls back if that
audit entry fails.

- **Duplicate parents** lists the same groups as `find_duplicate_parents`. Each
  non-kept record has **Review merge**, which shows both records side by side
  (with a link to swap which is kept) and requires confirming they are the same
  person. Records in different organizations or that both have login accounts
  are refused, and the merge is refused if either record was saved after the
  preview. It uses the same merge as the tenant parent-merge page and writes an
  organization-attributed `RECORDS_MERGED` entry.
- **Missing parent links** lists the same findings as
  `find_disassociated_parents`. Only unlinked same-organization matches can be
  linked; manual-review rows keep the parent's identity hidden. Linking adds the
  relationship, marks the record as a parent, and fills the student's contact
  slot only when it is empty. It writes an organization-attributed
  `GUARDIAN_ADDED` entry.
- **Missing memberships** lists the changes `backfill_profile_memberships`
  would make for each linked profile, plus memberships the profile's flags say
  should be inactive. Apply all listed changes, or open one profile and apply
  only its changes; the request is refused if the list changed after the
  preview. Adding a membership gives that role in the organization, exactly as
  saving the profile would. Existing inactive memberships are never
  reactivated. Each profile gets an organization-attributed `ROLE_CHANGED`
  entry with its memberships before and after.

  If the account has no membership rows and is in the legacy `LeadMentor`
  group, the preview warns that applying ends its Lead Mentor access: profile
  memberships never include Lead Mentor, so add that membership on the
  organization page first.
- **Duplicate students** groups students in the same organization by name or by
  shared contact address. A group is strong when names match and the date of
  birth matches or an address is shared; the rest need review (for example a
  date-of-birth conflict). Dates of birth are compared but never shown. Merging
  stays on the tenant site: each group links to that organization's student
  merge page, which requires a Lead Mentor there.
- **Unbacked memberships** lists active Student, Mentor, Parent, or Alumni
  memberships with no linked profile of that role in that organization (an
  incomplete application profile counts as backing). Lead Mentor and Staff are
  granted directly and are not listed. **Deactivate** sets the membership
  inactive; it is never deleted, and profile syncing never reactivates it. The
  preview warns when it is the account's only active membership in that
  organization or when that organization owns the account. Each deactivation
  writes an organization-attributed `ROLE_CHANGED` entry.

### Platform Account Health

Platform Admin **Account Health** has three read-only reports. They link to the
existing one-at-a-time repairs and change nothing themselves.

- **Login address conflicts** lists addresses verified on more than one
  account, linked profiles whose contact address is verified on a different
  account (a code login with that address reaches the other account), and
  addresses used by profiles in more than one organization.
- **Legacy role groups** lists accounts with no membership rows whose
  LeadMentor, Mentor, Parent, or Student group still grants that role in every
  organization. Suggested fixes: add memberships from the linked profile,
  remove the groups, or retire a floating account. Staff accounts are left for
  manual review. Finish this list before adding another organization.
- **Unused accounts** lists non-staff accounts with no linked profile,
  membership, or organization ownership that have not logged in (or never
  logged in and joined) within 180, 365, 730, or 1095 days. Retired accounts
  are excluded. Each row links to the retirement preview.

### Find Disconnected Accounts

```bash
python manage.py find_disconnected_accounts
python manage.py find_disconnected_accounts --fix --organization-id <org-id> \
  --profile-type <student|adult> --profile-id <profile-id> --user-id <user-id> \
  --confirm-link --confirm-quiescent \
  [--actor-id <superuser-pk> --reason "<why>" \
   --expected-profile-revision <rev> --expected-fingerprint <fingerprint>]
```

The default report is read-only. Email and name matches are suggestions only;
they do not verify identity. Before linking, independently verify that the
specific account belongs to the specific person using trusted records. A single
`--fix` invocation can link only the selected account/profile pair and requires
the owning organization, profile type, both record IDs, and `--confirm-link`.
Stop account, profile, ownership, and membership writers first, then confirm this
with `--confirm-quiescent`. This is an operator assertion, not an automatic
maintenance lock; writers must remain stopped throughout the operation.
Missing, stale, already-linked, staff/superuser, or organization-mismatched
selections are refused. The command also refuses platform or foreign staged
ownership and memberships in another organization, including inactive ones.
An account without staged ownership is not necessarily a platform account:
review its intended ownership independently. The command never assigns
ownership or applies the report's matches in bulk.

Saving the profile runs the normal audit and membership signals. It can create
or deactivate memberships and add groups, but does not reactivate an existing
inactive membership. It can also change the linked account's name and active
status. A separate, organization-attributed recovery audit entry is required;
the link and database side effects roll back if that entry fails. The standard
profile-save signal may also produce an audit entry. The recovery entry records
the system as actor unless `--actor-id` names an active superuser, and includes
`--reason` in its notes when given; the Platform Admin link page always supplies
both. `--expected-profile-revision` and `--expected-fingerprint` refuse the link
if the profile or account changed after review. Retired accounts are refused.
When the actor is not recorded, retain the operator's identity in the
operational record. Treat command output as sensitive: it can include names and account
identifiers. Do not run this command against production data without the
required operational review and approval.

### Find Duplicate Parents

```bash
python manage.py find_duplicate_parents [--fix]
```

Identifies and safely merges duplicate parent records sharing name/email or
name/phone. It must never auto-merge ambiguous candidates or records with
independent logins.

### Find Disassociated Parents

```bash
python manage.py find_disassociated_parents [--fix] [--all]
```

Re-links orphaned parent records into empty contact slots on converted student
applications. The default report is read-only and `--all` includes applications
without reported issues. Adult matches and relationship lookups are limited to
the application's organization. Foreign lookalikes or inconsistent application,
student, program, relationship, or contact-pointer ownership are reported only as
generic manual-review cases; the command does not display foreign identities,
repair mismatched records, or replace an existing contact. `--fix` rechecks the
records transactionally and explicitly assigns the application organization to
new relationships. Review local matches before using `--fix`; no production
data operation is part of this documentation or code change.

### Merge User Accounts

```bash
python manage.py merge_user_accounts --source <pk> --target <pk>
python manage.py merge_user_accounts --source <pk> --target <pk> --execute \
  [--reason "<why>" --actor-id <superuser-pk> --expected-fingerprint <fingerprint>]
```

Moves login addresses, groups, user permissions, and records that reference the
source account to the target account, fills the target's empty name fields, and
deletes the source account. The dry run prints the plan and a fingerprint of
both accounts; `--expected-fingerprint` refuses the merge if either account
changed after review. The Platform Admin **Merge into user #** action on the
account investigation page runs this command with the operator as actor and a
required reason.

Before using `--execute`, confirm both account identities, organization
memberships, permissions, and linked records. Treat account merges as
potentially irreversible. The command reports and refuses to execute if the
accounts have different organization membership sets (organization, role, or
active state). When the sets match, duplicate source membership rows are
discarded while the target's memberships remain. Reconcile mismatches separately;
this command will not transfer an additional tenant role to the target. If the
source is an unneeded floating duplicate, retire it instead. The command also
refuses a staff or superuser source, a source with staged ownership, a retired
target, merging an account into itself, and accounts that both hold a one-to-one
record (for example a profile or calendar token).
Profile history snapshot rows are reported as "history rows left unchanged"
and keep the source account id, so history still shows which account was
linked at the time.

Every executed merge writes a `RECORDS_MERGED` audit entry on the target account
with reference counts, the actor (system unless `--actor-id` names an active
superuser), and the reason. Login addresses that were already on the target and
are dropped are recorded only in encrypted `LOGIN_ADDRESS_REPLACED` audit
details. The merge rolls back if either audit entry fails.

### Anonymize Emails

```bash
python manage.py anonymize_emails --domain example.com --dry-run
python manage.py anonymize_emails --domain example.com --force
```

Scrubs emails across Students, Adults, Users, and Applications for test-data
handling. This command is intended for non-production databases only.

### Pre-populate Geocoding Cache

```bash
python manage.py geocode_student_addresses [--retry-missing]
```

Review provider configuration, request volume, and applicable usage limits
before bulk execution.

### Backfill Profile Memberships

```bash
python manage.py backfill_profile_memberships
```

Idempotently creates missing `UserOrganizationMembership` rows for legacy Adult
and Student profiles so organization-scoped permission checks resolve correctly.

This command must never reactivate existing membership rows. The Platform
Admin **Missing memberships** page also applies deactivations implied by profile
flags, as a profile save would. Accounts
without membership rows retain legacy group/profile access until backfilled. See
`docs/architecture/permissions.md`.

## Database Safety and Migration Invariants

- **Idempotency:** `seed_db` and `seed_mentor_agreement` must be strictly
  idempotent.
- **Data migrations:** Custom data migrations require a valid `reverse_code` or
  an explicit, documented reason why reversal is unsafe or impossible.
- **Large tables:** Do not deploy locking table rewrites, unindexed foreign-key
  changes, or large synchronous backfills without a deployment plan.
- **Deployment plans:** High-risk migrations must document lock risk, expected
  runtime, rollout sequence, rollback strategy, validation queries, and any
  required maintenance window.
- **Backfills:** Prefer batched, resumable, observable backfills over one large
  transaction.
- **Upgrade awareness:** `UpgradeAwareTestRunner`
  (`GoSAdminPortal/test_runner.py`) escalates deprecation warnings to test
  failures to prepare for major Django upgrades.

## Pre-Merge Validation

A pull request must pass all applicable checks.

### Django Tests

The Django tests include a check for the generated email-editor bundle. Each
independent CI test shard builds it before running tests; for a fresh local
checkout, run `npm ci && npm run build` first.

```bash
python manage.py test --parallel
```

GitHub Actions runs the Django suite in four independent shards, with Django's
own `--parallel` workers enabled inside each shard. The shard helper in
`.github/scripts/django_test_shards.py` assigns individual test IDs using
duration estimates from `.github/scripts/django_test_durations.json`; tests
without an estimate default to one second. It verifies that the union of the
shard labels matches full test discovery exactly before writing any labels.
Update the duration estimates from observed `--durations` output when runtimes
change. Each CI job passes its labels file as individually quoted arguments to
`manage.py test`, preserving Django's parallel workers and timing output. Run a
dry-run locally to inspect a shard:

```bash
python .github/scripts/django_test_shards.py --shards 4 --shard-index 0 --dry-run
```

To run a shard locally, write the verified labels to a file and pass them to
Django as separate arguments (the following Bash commands mirror CI):

```bash
python .github/scripts/django_test_shards.py --shards 4 --shard-index 0 --labels-file django-test-labels.txt
mapfile -t test_labels < django-test-labels.txt
python manage.py test --noinput "${test_labels[@]}" --parallel auto --timing --durations 20
```

The matrix uses `fail-fast: false`, so all shard failures are reported. After
merging this workflow change, update branch protection to require `django-checks`
and every `Django tests (shard N/4)` check. Review shard counts and GitHub
Actions runtimes over several runs; update duration estimates based on measured
runtimes and increase the shard count only after accounting for repeated setup
and database migration costs.

### Frontend Tests

Use the Node.js version pinned in the root `.node-version` file for local
frontend builds and tests. GitHub Actions and Render both read this file.
On Render, a service-level `NODE_VERSION` environment variable takes precedence;
remove an existing override or keep it aligned with `.node-version`.
Render selects Node before running `build.sh`; the build script does not
install or upgrade Node.

```bash
npm run test:js
```

### Critical Lint Checks

```bash
flake8 . --select=E9,F63,F7,F82 --show-source --statistics
```

### Formatting Checks

```bash
black --check .
isort --check-only --profile black .
```

Use the following only when intentionally applying formatting changes:

```bash
black .
isort --profile black .
```

### Migration Checks

```bash
python manage.py makemigrations --check
python manage.py migrate --check --plan
```

### Security Scan

```bash
bandit -r . -x ./venv,./.venv
```

### Type Checking

```bash
mypy --strict
```

Do not bypass failures by skipping tests, adding suppression comments, weakening
checks, narrowing scan scope, or changing CI configuration without explicit
approval and documented rationale.

## Deployment Requirements

Before deployment:

1. Run the applicable pre-merge validation checks.
2. Confirm environment variables and external-service configuration.
3. Review pending migrations and their deployment plan.
4. Confirm backups and rollback steps for state-changing releases.
5. Validate health checks and critical workflows after deployment.
6. Record deployment outcome and any follow-up work.

For encryption-key rotation and other protected-data operations, follow
`docs/security.md`.

## Environment Variables

For the complete reference of required and optional environment variables, see
[`docs/environment-variables.md`](./environment-variables.md).