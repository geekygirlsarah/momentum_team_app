# Public Applications Wizard & Staff Review Workflow

This document details the public student application wizard (`applications/`), multi-step state management, step-key normalization, and staff conversion to active student profiles.

## Public Application Wizard (`/apply/`)

The public application wizard replaces the legacy `StudentApplication` model.
- **Login-Exempt & Throttled**: Accessible publicly with OTP email verification. Rate limits are enforced via `ApplyRateLimitMiddleware` and `applications/rate_limiting.py`.
- **Resumable State**: Application answers are persisted in the `data` JSONField across wizard steps.

---

## Step Key Normalization Invariant

Legacy applications stored responses under older keys (`step5`, `step6`, `step7`, `step8`, `step6_handoff`). Modern applications use dashed keys:
- `step5-student`
- `step6-experience`
- `step7-primaryparent`
- `step8-secondaryparent`
- `step7_handoff`

### Normalization Rule
Never write code that reads or writes the legacy key names directly. Always call `normalize_step_keys()` (module-level helper in `applications/models.py`) or `Application.normalize_step_data(save=True)` before inspecting or converting application data.

Persisted normalization, the shared wizard step writer, applicant type/email,
program selection, parent handoff, and parent swapping reload and lock the
organization-bound application row before updating. These writers preserve
newer unrelated JSON and wizard progress rather than saving a stale instance.
Step 2 rechecks identity and status under the lock and rejects a request whose
applicant/email changed while the form was being submitted; changing the email
clears its verification and pending OTP. Program selection rechecks the
tenant's eligible programs and current status before updating the program,
progress, and program-bound custom-question snapshot together. When switching
programs, it archives the active snapshot by program ID and restores a saved
snapshot for the selected program; malformed, unbound, or ambiguous snapshots
are left unchanged and require staff assistance. Handoff also revalidates the
parent address and applicant status against the locked row before issuing a
token; the notification is sent after the transaction. Conversion extracts
historical answers from the same locked data before normalizing it.

Student steps 5–8 and mentor information/clearance writes also recheck the
locked row after form validation. They do not save when the application has
become terminal, browser or handoff authorization no longer applies, the
applicant type or program changed, or student-contact context used for parent
email validation has changed. Step 8 rechecks the primary/secondary contact
email-update opt-in against current data. Mentor clearance details are saved
only while current clearance interest remains affirmative, and clearance
interest edits reject a conflicting intervening change. Rejected forms are
rendered with their submitted values so applicants can review and resubmit.
Primary and secondary guardian forms reject addresses that match each other
after trimming surrounding whitespace and comparing case-insensitively. The
comparison is repeated against the locked application before saving, so an
intervening change cannot introduce a shared guardian address. Blank secondary
emails remain optional when email updates are not selected, and plus-tagged
addresses remain distinct. This is an application-form check, not a global
email uniqueness constraint; historical profile addresses are unchanged.
Step 7 applies the tenant-scoped unique-person resolver to direct guardian-email
prefill, welcome-back display, and swap-prompt discovery. If that email matches
multiple people in the organization, it does not select or reveal one of their
profiles, and previously saved application fields remain untouched. Relationship-
derived guardian details and student-address fallback now require the saved
student to be identified by the verified student email or by a uniquely matched
guardian with an existing same-organization relationship. When a parent swap
needs to hydrate a missing contact, the relationship must belong to that saved
student and organization. Invalid, ambiguous, or cross-organization references
fail closed without deleting application answers. This is only a prefill
safeguard: it does not implement incomplete live profiles, lead-review
decisions, conversion matching changes, or protection against concurrent
profile-email claims.

### Resume and restart

Starting over from a verified duplicate page locks the current application and
all eligible matching drafts in the same organization. It marks eligible older
drafts with `superseded_at` without changing their status, applicant progress
timestamp, legacy `updated_at` fallback, answers, document submissions, files,
or history. Superseded applications are omitted from active wizard and resume
routes, reviewer queues, applicant dashboards, duplicate discovery, and
reminders. They remain eligible for the existing 30-day expiration policy.
That command is not scheduled automatically.

A student email verification alone cannot supersede a student-started
application awaiting guardian handoff. That record remains active unless its
own guardian-specific browser grant and handoff authorization are present.
Starting over reports partial completion without identifying protected
applications. Resume keeps the new draft active until the selected existing
application is verified in its own browser session. A session-bound intent is
rechecked with both application rows locked in deterministic order; a guardian
handoff requires the guardian's OTP and token. Failed or stale verification
leaves both records and their documents unchanged. No browser grant or handoff
token is copied between applications. The marker is additive to the legacy
JSON workflow and does not replace conversion or profile matching.
The ordered row locks coordinate existing records but cannot prevent another
request from inserting a new same-email draft at the same time; there is no
global email uniqueness constraint, so a concurrent new draft may remain active.

Student/parent and mentor confirmation also reload and lock the organization-
bound application after form validation. They recheck terminal status and the
current browser verification; student/parent submission additionally rechecks
parent handoff authorization, program selection, and the current parent email-
updates opt-in. The status transition is saved once, and applicant/lead notices
are sent only after the transaction, so stale or repeated confirmation posts
do not reset submission time or resend notifications.

On the student-information step, the server derives graduation year from the
selected grade and the program's school year, with a July 1 rollover. A missing
program start date uses the current school year. The displayed year is only a
preview; submitted hidden values are ignored, including when JavaScript is
unavailable. The step requires resubmission if a changed program start date is
observed at the locked application recheck; the program row itself is not
locked. In the typed staff editor, changing the grade recalculates the year;
otherwise the existing year is preserved, including historical values. These
rules do not retroactively update existing applications or profiles.

The student-information step records one school choice: an NCES catalog entry,
homeschooling, or an unlisted school with a name. Homeschooling has a separate
indicator and requires no name. Existing name-only drafts remain unlisted; names
containing "homeschool" are not automatically reclassified. Both typed drafts
and legacy JSON applications preserve the explicit choice when resumed or
converted.

Application JSON writers outside these coordinated paths may not all use the
same locking protocol, so this is not a complete concurrency guarantee; SQLite
does not provide row-level `select_for_update` locking. Step 6 freezes the
program's active question set and saves it with experience answers under the
application lock. A signed version rejects competing Step 6 answer edits, and
the locked confirmation path checks required answers again so direct submission
cannot bypass them.

---

## Staff Review & Student Conversion

Staff manage applications via `/applications/review/`:
- **Workflow States**: `draft` → `submitted` → `under_review` → `accepted` / `waitlisted` / `rejected`.
- **Required forms before acceptance**: Active required student/parent program documents must have tenant-owned uploaded submissions before the reviewer can accept an application. The locked decision rechecks current uploads; an applicant or staff upload does not itself accept a submitted application. New approvals with required documents use `APPROVED_SIGNED`; existing approved applications remain accessible so families and staff can finish their uploads without changing the prior decision.
- **Edit conflict protection**: Staff edit forms carry a signed version of the tenant-bound application state. The locked POST rejects missing, forged, or stale versions before saving and redisplays submitted values with a reload notice. GET first persists legacy step-key normalization and then signs the refreshed row so its timestamp matches the normalized data.
- **Conversion Workflow (`convert_application_to_student`)**:
  - Automatically provisions or links the `Student` profile.
  - Provisions or links primary and secondary parent `Adult` profiles.
  - Creates the program `Enrollment` record.
  - Links application documents (`ApplicationDocumentSubmission`) into `StudentDocument` records.
  - Logs `AuditEvent.APPLICATION_CONVERTED`.

### Historical student application answers

`StudentApplicationAnswer` stores the question text and response for each
application and linked student. Lead Mentors and platform superusers can see
these answers on the student profile under the same tenant restrictions as
application review. Ordinary student-profile access does not grant application
review access. Program information and the application ID identify the source;
different applications never overwrite one another.
For legacy applications the converted-student link identifies the profile;
for typed workflows, approved applications use their finalized student-profile
link. Typed drafts and inconsistent typed links do not expose answers.
The card is inside the collapsed “View Contact & Personal Details” section and
shows an empty state when no linked answers are visible to the reviewer.
It also shows nonblank responses already stored in the four fixed student
profile fields, separately because their source application is not recorded.

The backfill copies the four existing experience questions from approved,
approved-and-signed, and converted student/parent applications only when
`converted_student` is present and the student, application, and any program
belong to the same organization. It does not infer a student from an email or
an unconfirmed picker selection. Both old and current experience-step keys are
examined separately; identical answers are de-duplicated, while conflicting
answers are retained with their source step. Empty answers are not copied.
Original application data and existing fixed Student fields remain unchanged.
New conversions also preserve these answers before step-key normalization.
For historical answers, question text is reconstructed from the current fixed
wizard labels; earlier wording was not stored in the application data.

Malformed answers, missing student links, and inconsistent ownership require
manual review; see `report_application_answer_backfill` in `docs/operations.md`.
Unlinked approved applications are expected until conversion. The backfill
cannot recover data already lost before it ran. Answer rows follow the source
application's and student's deletion lifecycle, and student merges transfer
them only after validating their ownership. Conversion stops with an error if
an experience answer is malformed rather than discarding it during step-key
normalization.

Lead Mentors can configure organization-scoped, free-text questions for a
program, including active/inactive state, required/optional status, and display
order. When an applicant reaches Step 6, the application freezes the active
question set—including exact wording and required status—against its selected
program. Later configuration changes do not rewrite that application's frozen
questions. Switching programs archives the outgoing snapshot and restores a
saved snapshot for the target program; malformed, unbound, or ambiguous state
is retained for staff assistance rather than guessed or discarded.

Applicants answer the frozen questions alongside the existing experience
questions. Required answers are checked by the Step 6 form and again against the
freshly locked application during confirmation; direct submission cannot skip
an unfrozen set or submit an unanswered required question. The confirmation
page shows the saved wording and answers. Step 6 reads legacy fixed experience
answers through the existing key normalizer without rewriting legacy data just
because the page was viewed. New conversions preserve nonblank custom answers
with the exact wording shown, alongside the legacy experience answers.

Staff review renders custom snapshots and flags malformed data. For legacy
applications, the existing JSON editor remains available. The typed answer editor
is available to Lead Mentors only while a profile-workflow application is
submitted and awaiting review; it edits fixed and active-program answers while
preserving frozen wording and archived answers. Required answers remain required,
and stale edits or edits after acceptance are rejected. Answer edits use the
existing application edit audit event without recording answer values. This
editor changes application answers only; it does not edit student or guardian
profiles, and converted applications remain read-only.

### Typed profile workflow and legacy compatibility

New public applications use `profile_workflow_version=1`. Version 1 stores
student and guardian answers in typed, application-owned drafts and typed answer
records; `Application.data` remains the compatibility store for version-0
applications. Existing version-0 applications continue through the legacy JSON
editor and conversion path. Do not remove or backfill legacy JSON without a
separately reviewed migration and recovery plan.

Version-1 drafts may be linked to isolated incomplete `Student` and `Adult`
profiles. Ordinary profile, enrollment, and relationship query paths exclude
incomplete profiles. They do not grant portal access or create live guardian
relationships. Internal lifecycle code may use `all_objects` only with its
organization and lifecycle checks intact. Database and model invariants prevent
linking incomplete profiles to accounts, enrollments, or live relationships.

Wizard writes lock the application row and validate tenant-owned references.
Identity resolution is organization-scoped: ambiguous matches do not expose a
candidate, and proposed identity or relationship changes do not activate until
lead approval. Immediate edits to an existing profile are limited to the
verified, authorized cases in `evaluate_application_profile_edit`; the check is
re-evaluated against the locked profile before writing. Approval rechecks draft
and proposal revisions, profile ownership, email conflicts, required answers,
and relationship endpoints before applying approved changes and activating
incomplete profiles in one database transaction. Version-1 applications cannot
use legacy conversion.

Typed drafts never overwrite confirmed profile values during finalization.
Fixed and custom answers preserve the submitted wording and required status;
malformed, incomplete, or cross-organization data blocks acceptance. Signed
application documents are copied to protected student records during
finalization, while the original submission remains available. Database writes
are transactional, but file storage is not: a failed copy can leave an orphaned
destination file for staff to reconcile, without replacing the original.

Email coordination claims serialize the principal wizard, form, import, merge,
and lifecycle email writers by organization and normalized address; callers
still perform their own conflict checks while holding the claim. Django admin
has a known gap: its separate model-save step is not covered by the form-level
claim. Admin remains superuser-only. The claim is coordination, not a
portal-wide uniqueness constraint.

Maintenance paths preserve the distinction between versions: reminders resolve
version-1 recipients through linked profiles; application deletion removes
only orphaned incomplete profiles; merges preserve application profile links;
email anonymization includes incomplete profiles and typed drafts; and the
legacy answer-backfill report excludes version-1 applications. These are not a
basis for removing version-0 data or relaxing tenant scoping.

### Application reminders

`send_application_reminders --organization <subdomain>` processes a bounded batch for
one active organization. Its `--dry-run` reports only an eligible-message count;
it does not create claims, update application timestamps, or send email. No
automatic scheduler is configured by this feature; operators invoke it on
their own recurring schedule (for example, operating-system `cron`). See
`docs/operations.md` for a documented, illustrative cadence.

New applications start with `applicant_progress_at`. Successful applicant wizard
writes, handoff, submission, and applicant document uploads advance that clock;
OTP activity, staff edits, and reminder delivery do not. Older applications
without the field use `updated_at` as the approximate inactivity clock, which
may reflect OTP or staff activity. Inactivity reminders become due after 48
hours. A deadline reminder is due from three date-days before `applications_close`
through the inclusive closing date, using `timezone.now().date()`; programs with
no close date have no deadline reminder, and applications for closed windows are
not reminded.

Draft student, guardian, and mentor applications are eligible only for a
verified applicant address or an authorized student-to-guardian handoff. A
handoff reminder uses the recorded guardian address and tokenized resume route;
it does not grant browser verification. Submitted student/guardian applications
are eligible only while required forms remain missing, and notices use
`document_recipient` and the protected documents route. Applications merely
awaiting staff review with complete forms and finalized applications are not
reminded. Simultaneous inactivity and deadline triggers are combined into one
message for that application phase. Separate tenant-scoped ledger rows dedupe
each trigger within the draft or missing-documents phase.

Delivery uses synchronous email history and organization tracking. A confirmed
pre-send failure may be retried; accepted delivery is recorded, while a transport
exception or interrupted pending claim is treated as uncertain and must not be
automatically resent. Operators should investigate the delivery history and
provider before resolving an uncertain outcome. This is not an exactly-once
delivery guarantee, and reminder links continue to rely on existing browser and
guardian document verification.

### Application expiration

`expire_applications --organization <subdomain> [--limit <count>]` checks a bounded
batch for one active organization. It is read-only by default; only the explicit
`--execute` option permanently deletes eligible applications and their owned
uploaded files. The default batch size is 200 and the maximum is 500. No
automatic scheduler is configured; see `docs/operations.md` for a documented,
illustrative cadence.

The 30-day clock starts at the last recorded applicant progress. Existing
applications without `applicant_progress_at` use `updated_at` as an
approximation, which may include OTP or staff activity. Eligible phases are
unfinished drafts, student applications awaiting parent handoff, and submitted
student/parent applications that still have at least one active required form
missing. Applications with complete forms that are waiting for staff review,
mentor submissions, and finalized/declined applications are excluded. The
policy applies to applications already in progress as well as new applications;
expired applicants must start over and cannot resume the deleted application.

Execution rechecks the tenant, progress, status, program, and required-document
state under an application-row lock. It removes only files under that exact
organization/application storage prefix, preserving the deletion audit event; an
inconsistent submission, unsafe path, unsupported storage listing, or failed
audit prevents deletion. Database and storage deletion are not atomic: a storage
failure can leave some files already removed while the application remains, so
operators should review failures before retrying. The existing reviewer stale
cleanup is a separate manual path with its own selection behavior and is not the
30-day timeout.

### Tenant isolation

Reviewer lists, filters, details, decisions, edits, conversions, uploads, and deletes require the resolved organization and only load applications owned by it. Review authorization requires a Lead Mentor in that organization or a platform superuser; a global Django reviewer permission does not override tenant roles. Applications linked to a program owned by another organization are treated as inconsistent and are not available in review. Program choices and application KPIs are tenant-scoped.

Stale cleanup only considers applications belonging to the current organization. Review pages read document submissions only when both the submission and its program are owned by that organization; individual deletes and cleanup leave applications with foreign-owned or mismatched document submissions untouched. Staff uploads explicitly assign the current organization and do not overwrite an inconsistently owned submission.

Public wizard routes require a resolved organization and load application IDs only within that organization. New applications are assigned to the request organization; program choices, duplicate-draft actions, and returning student/adult prefill are likewise organization-scoped. A missing tenant context fails closed. Lead notifications go only to active users with an active `LeadMentor` membership in the application organization; if there are no eligible email addresses, no lead notification is sent.

Step 5 student self-prefill and the guardian's existing-student picker require a
unique email match across both Student and Adult records in the application
organization, checking personal and organization email fields. If the address
matches multiple records, or matches both a Student and an Adult, the wizard
withholds the profile prefill or picker rather than selecting one. The student
match is rechecked against the locked application before saving Step 5. This is
limited to these wizard lookup paths: it does not enforce global email
uniqueness, change conversion matching, link profiles, or authorize profile
edits. The application-row lock does not serialize concurrent changes to the
matched profiles, so this is not a portal-wide identity guarantee.

Step 10 displays and accepts documents for submitted student/parent applications before approval, as well as approved legacy applications, only when the application, program, document, and submission ownership are consistent with the request organization. New submissions explicitly inherit the application's organization. Existing mismatched submissions cannot be exposed or overwritten, and duplicate/withdraw deletion is blocked when it would cascade through an inconsistent submission. Applicant downloads and uploads require a fresh, rate-limited email code verified in the same browser session; the grant expires with the OTP lifetime and is bound to the tenant, application, and document recipient. For a student-started application, the recipient is the handoff parent, or the primary parent's saved email for a legacy application without a handoff address. For a parent-started application, it is the application email. After submission, a separate required-document notice and protected link are sent only to that same parent/guardian; the student is never used as a fallback recipient. A missing parent address requires staff assistance, not a fallback to the student. The document challenge is separate from application email verification, and a recipient change invalidates both pending codes and access grants. Staff use a separate download route protected by application-review permission and tenant scoping; staff uploads recheck the application and program under a row lock. Completing uploads while the application is still submitted does not auto-accept it. Previously approved applications with missing required documents retain their approval and can complete uploads; completion preserves the existing `APPROVED_SIGNED` transition.

Approved and later application states are read-only through earlier public wizard steps. An application ID alone is not proof of applicant identity. Other in-progress wizard routes continue to follow the existing email-verification and parent-handoff workflow; this Step 10 challenge is an additional control for signed-document access.

Student photos and signed application uploads are stored under organization-scoped random paths beneath the existing `MEDIA_ROOT`. The path is not an authorization control. The `/media/` handler blocks both these private paths and legacy `photos/students/` and `application_documents/` paths in debug and production, without database access. Existing files remain in place and are streamed from their stored paths only through authorized endpoints; no automatic move or backfill is performed. Deployment proxies, CDNs, and storage origins must not serve these prefixes directly.
