# Email Architecture, Editor Pipeline, and Delivery Tracking

This document outlines the email dispatch mechanisms, development safety safeguards, the rich-text Tiptap editor bundle, HTML normalization, and delivery webhook processing.

## Email Safety & Development Configuration

To eliminate accidental emails to real parents and students in non-production environments:
- **Development Default (`DEBUG=True`)**: Outgoing emails default to the console backend (`django.core.mail.backends.console.EmailBackend`).
- **Local OTP testing**: `EMAIL_BACKEND=console` explicitly selects the existing
  console backend. Use it only with synthetic accounts in an isolated local
  environment: complete email contents, including codes, appear on stdout and
  may be captured by terminal or process logs. Never enable it in production.
  `PRINT_LOGIN_CODE_ALWAYS` does not enable separate code logging. Direct
  localhost login requests also require the separate, opt-in
  `LOCAL_LOGIN_IP_ENABLED` setting; see `docs/operations.md`.
- **Production (`DEBUG=False`)**: Uses the toSend REST API backend (`ToSendEmailBackend` via `TOSEND_API_KEY` or `EMAIL_BACKEND="tosend"`) or standard SMTP.
- **Developer Redirection (`EMAIL_REDIRECT_TO`)**: Staging/testing environments can reroute all outgoing emails to a safe inbox (e.g., `EMAIL_REDIRECT_TO="dev-team@example.com"`). The original recipients are annotated in the subject line.
- **Global Disable (`EMAILS_ENABLED=False` or `DISABLE_OUTGOING_EMAILS=True`)**: Reroutes all outgoing mail to `dummy.EmailBackend`.
- **Database Scrubbing**: In non-production database copies, scrub real email addresses across Students, Adults, Users, and Applications using:
  ```bash
  python manage.py anonymize_emails --domain example.com --force
  ```

---

## Portal Addresses in Email

Login branding and application links use the organization's canonical portal
address: an active, unambiguously routed custom domain, otherwise an
unambiguous Momentum subdomain. Legacy email portal URL overrides remain in
storage but are not used. If no safe organization address is available,
application resume links are omitted instead of using another tenant's host.
Portal hostnames are separate from email sending domains and do not configure
the sending provider, DNS, or HTTPS.

## Team Sending Domains

Organizations can record a request for an email sending domain in Email
Settings. Recording the request does not contact support, register a domain
with the delivery provider, or change the sender. A team must contact Momentum
support separately and arrange the provider's DNS records with its domain
administrator. A platform operator confirms organization authorization,
provider verification, and the sending key's permission before approving the
domain. Approval records an operator review, not live provider status.

Sending-domain approvals are organization-scoped and separate from portal
hostname verification. Custom notification senders and named sender
identities require an approved sending domain. Reply-to addresses can use a
different domain. The configured Momentum sender does not require a tenant
sending-domain approval. Legacy custom-domain preferences do not grant one.

---

## Bulk Email Pipeline & Background Dispatch

Program email filters can target multiple Groups and match students assigned
to **any** selected Group. A selected Team filter applies in addition to the
Group filter; Group targeting includes students and their parents, not mentors.

Bulk email views (`ProgramEmailView`, `ApplicationEmailView`, `ProgramEmailBalancesView`) avoid request timeouts and spam filter penalties:
- **Individual Dispatch**: Constructs individual messages per recipient instead of large BCC lists.
- **Threaded Background Execution**: Uses `send_messages_in_background()` to dispatch batches asynchronously via an in-process thread pool.

Program Messaging scopes program and subgroup choices, sender identities, enrolled students, mentors, and parent relationships to the request organization. Applicant bulk messaging likewise scopes program choices and recipients to applications owned by the request organization, excluding applications linked to a foreign-organization program. Both compose views use the request organization's sender identities and branding for previews without a selected program; requests without a tenant are rejected. Manual and scheduled balance statements scope programs, students, guardians, sender identities, and branding to the relevant organization; inconsistent financial records make affected program statements unavailable rather than generating partial totals. Other bulk email views still require their own tenant-isolation review.

Program Mail Merge is available from Program Messaging when the organization permits Mentor access. Lead Mentors always have access; Mentors must be enabled in Portal Settings and can use only programs they can read. The page selects active, non-graduated local enrollments, validates all submitted student IDs and subgroup filters again, and sends a separate tracked message to each selected student with a usable email address. Senders can optionally include parents; parent copies are separate messages and go only to local linked adults whose account is enabled and who have opted into email updates. Student email and program name remain available as merge fields but are omitted from the data grid. Attendance and outreach fields appear only when the program has the relevant feature and the sender can read that section. Merge values are escaped in HTML, substituted without Django's template engine, and tags in HTML attributes are unsupported. Custom grid data is request-only: drafts and pasted values are not persisted; the grid is limited to 500 students, 20 custom columns, and 1,000 characters per value. Test sends render only the chosen preview row and do not enable delivery tracking or send to parents.

Monthly balance emails are sent separately for each eligible program, with filters applied per program. Mismatched enrollments are excluded and logged without family details. Both balance-email flows use saved organization branding or a Momentum fallback rather than GoS-specific footer and contact defaults; existing GoS details must be saved explicitly to appear. Monthly payment guidance uses the owning organization's validated instructions and optional HTTP(S) destination, with a neutral program-contact fallback when instructions are blank. The parent Payments page uses the same organization-owned settings.

Weekly student and parent digests select recipients and children only through ownership-consistent active enrollments and parent relationships. Outreach signups, shifts, events, travel signups, and required-document submissions are included only when their related ownership chain is local; open outreach capacity counts only valid local signups. The digest uses the tenant-safe balance calculator, and an inconsistent statement is shown as unavailable rather than as a zero or partial balance.

Weekly student, parent, and mentor digests and monthly balance statements use
profile personal email, then profile organization email. They never substitute
the account login address when both profile addresses are blank; the recipient
is skipped and a warning identifies the profile and organization by ID so an
operator can correct the contact details. Other communication paths still
require the same review. Account-security messages continue to use login email.
Mentor weekly digests include an onboarding summary only while the mentor has
incomplete onboarding: completed/total progress, a visual progress indicator,
and the number of pending agreements or custom steps the mentor may complete.
Checklist step names and other mentors' progress are not included. The summary
links to the mentor's own profile only when the organization has a canonical
portal URL. Incomplete onboarding makes the digest eligible even when there is
no other digest content; a complete checklist adds no digest item or separate
email. Existing agreement and clearance reminders remain in place.
Outreach signup, reminder, and cancellation notices follow the same profile
contact rule and refuse notifications when their ownership chain is inconsistent.
Travel student, mentor, and chaperone notifications also use profile contacts;
travel guardians retain their existing eligibility and personal-email rules.
Calendar reminders use a linked local profile's contact address and display
name; missing or ambiguous profiles are skipped. A complete alumni Adult takes
precedence over the same user's complete graduated Student in that organization.

Fee-added and payment-recorded notices keep valid local parent delivery and
ownership checks, but use only the owning organization's validated payment
instructions and optional HTTP(S) destination; blank instructions use the
neutral contact-the-lead-mentors message. Their branding uses saved local
settings or a neutral Momentum fallback. Sliding-scale reviewer emails are
sent only to active local Lead Mentors with usable profile contact addresses and
contain a generic review notice, not student identity or household financial
details. Parent submission and decision notices retain their local content
and tenant branding.

Program Messaging, Mail Merge, applicant messaging, and manual balance statements offer named identities saved by the current organization, not the legacy global named-account fallback. Email Settings lets the organization select a default identity. If there is no selected default, the composer requires a choice. Removing the default identity clears that choice. Sender options display their addresses and reply-to addresses.

When no named identities exist, these composers use the organization's notification-from override, or `NOTIFICATION_FROM_EMAIL` or `DEFAULT_FROM_EMAIL` if no override is saved. Momentum is not offered alongside team identities; saved legacy Momentum choices are not automatically replaced by another identity. Email Settings shows the saved override separately from the effective fallback and does not pin it when saving other settings. Existing saved overrides are not changed automatically. Automated tenant mail, including login codes and guest form confirmations, uses the notification sender and team reply-to, or the platform fallback when the notification sender is absent; named messaging identities do not change that fallback.

Before dispatch, these composers revalidate the selected sender against the current organization's settings. A removed identity, legacy Momentum selection, or default displaced by a newly added identity is rejected instead of falling back to another sender. A settings database error is not treated as an unconfigured organization.

For the default sender's display name, an explicitly saved email sender name takes precedence over the organization's saved portal title, followed by its organization name. Named sender identities retain their own display names. Organizations with an existing sender-name override must clear it to use the portal title instead.

The operator must configure a verified shared Momentum sender with the delivery provider and DNS before relying on it; changing an address here does not configure or verify delivery. Existing deployment defaults may still be GoS-specific and should be reviewed during that transition.

---

## Shared Notice-Email Helper (Announcements & Action Items)

`programs/utils/notice_email.py::send_notice_email()` is the shared, opt-in
"send an email notice" building block used by both Announcements
(`Notification`) and Action Items (`ActionItem`). It follows the same
individual-dispatch, background-thread pattern as the bulk email pipeline
(`send_messages_in_background()`), and stamps the passed-in record's
`email_sent_at` only when at least one address was actually notified.

Standard branded HTML email templates share
`templates/programs/emails/base_notification.html`. Authentication, application,
program-notice, and bulk-message senders remain separate because they have
different recipient rules, tenant context, scheduling, delivery tracking, and
custom-body needs; most render through the shared base, and rich-text messages
use it through `wrap_email_document()`. The common footer builds the linked
Momentum About attribution from the platform root URL, so individual senders do
not need to pass attribution context. Custom message content and organization
branding remain unchanged.

- Tenant Announcements use validated profile contacts from role-matched active
  memberships. Each user must have an unambiguous complete local Adult or
  Student profile. When both are linked locally, an alumni Adult takes
  precedence only if the Student is graduated. Missing, ambiguous, or invalid
  contacts are skipped and logged by ID. Platform-wide Announcements still
  use account addresses and need a separate contact-routing review.
- Action Item emails use validated profile contacts, never login addresses.
  Mentor, Lead Mentor, and alumni memberships use the same local profile
  selection as tenant Announcements. Student and
  parent notices use the matched local profiles directly, including unlinked
  profiles; parent recipients must have email updates and login enabled.
  Targeted enrollments and parent relationships must have a consistent local
  ownership chain, and a targeted group must belong to the enrollment's
  program. Missing, ambiguous, or invalid contacts are skipped with ID-only
  warnings. Personal email takes precedence; an invalid nonblank personal
  address does not fall back to organization email. The same targeted
  enrollment ownership checks apply to in-portal action-item visibility,
  completion, and management rosters.
- Announcements only email when the publisher checks the opt-in "send an
  email notice" checkbox on `NotificationForm`; existing Announcements are
  unaffected since the field defaults unchecked.
- Action Items email on create/update only when the opt-in checkbox is
  checked; deleting an Action Item sends an automatic withdrawal notice only
  when `email_sent_at` was already set for that item, i.e. a notice was
  actually sent at creation or a later edit.
- `email_sent_at` is never re-stamped on a record that is about to be
  deleted; the delete email reads the title and recipients from the live
  object before the row is removed.

Support replies from team or portal administrators send a generic email notice
to the requester's validated contact on an unambiguous, complete profile in the
ticket's organization. Login addresses and foreign or ambiguous profiles are
not used. The notice is dispatched only after the reply transaction commits,
contains no question or reply text, and links to the request using the
organization's canonical portal URL when one is available. If no canonical
URL exists, it asks the requester to sign in and open Help. Email delivery
failures do not undo the saved reply.

---

## Email Compose Pipeline & Tiptap Editor

The compose interface uses a self-hosted Tiptap editor bundled via esbuild (`frontend/email-editor.js` built to `programs/static_built/email-editor.js`).

### Editor Initialization & Form Synchronization
- Compose templates provide `<textarea id="id_body" data-email-editor>`.
- The bundle auto-initializes Tiptap over matching textareas.
- On every editor `update` event, the serialized HTML is synced to `textarea.value` and the form is marked with `data-touched` for unsaved-change warnings.

### Paste Handling (Word / Google Docs / External)
Pasting rich text undergoes double-sanitization:
1. **Client-Side Rewrite**: `wordListHtmlToHtml()` in `frontend/email-editor.js` converts Microsoft Word `mso-list` markup into semantic HTML `<ul>` and `<li>` elements during `editorProps.handlePaste` before ProseMirror strips the styling.
2. **Server-Side Sanitization**: `normalize_email_html()` in `programs/utils/email_html.py` cleans incoming HTML via `nh3`, unrolls spacer paragraphs, unwraps `<li><p>` blocks, and applies standard table styling.

### Embedded Image Pipeline
Pasted images are converted to `data:` URLs by `@tiptap/extension-image` and processed securely on submission:
- Server-side parser temporarily replaces `data:` image `src` attributes with `#gos-inline-img-N` sentinels prior to `nh3` cleaning (preventing `data:` scheme stripping).
- Re-encodes image bytes using Pillow:
  - Max dimension: `EMAIL_EMBEDDED_IMAGE_MAX_DIMENSION = 1600` px.
  - JPEG Quality: `EMAIL_EMBEDDED_IMAGE_QUALITY = 82`.
  - Max size: `EMAIL_EMBEDDED_IMAGE_MAX_BYTES = 2.5` MB.
  - Image limit: `EMAIL_MAX_EMBEDDED_IMAGES = 5`.
- Unembeddable, oversized, or invalid images receive the `#gos-inline-img-drop` sentinel and are cleanly stripped without broken placeholder graphics.

### CSS Styling Single Source of Truth
- `EMAIL_BASE_CSS` in `programs/utils/email_html.py` defines canonical styling for rendered emails.
- `programs/static/css/email_editor.css` mirrors `EMAIL_BASE_CSS` for in-browser editing.
- The editor canvas is bounded (`max-height: 60vh; overflow-y: auto`) with a sticky toolbar (`position: sticky; top: 0`).

---

## Email Delivery Tracking (`EmailDeliveryEvent`)

Tenant delivery issues are visible only after a provider event is correlated with a trusted outgoing-message mapping. The organization identity is carried as an internal attribute on tenant-aware Django email messages; it is not read from a client header, hostname, subject, or recipient address. The `ToSendEmailBackend` records a mapping only after a provider-confirmed successful response and stores the recipient address encrypted with a keyed fingerprint for comparison.

The provider contract was checked against the official [send API](https://tosend.com/docs/api/introduction), [batch API](https://tosend.com/docs/api/batch-emails), and [webhook guide](https://tosend.com/docs/guide/webhooks):

- A successful single send returns a `message_id`, which the webhook repeats as `data.message_id`; bounce/complaint payloads include the actual bare recipient in `data.email`.
- A batch `207` response returns per-email results in request order, so only individual `status: success` items with distinct `message_id` values can be mapped. A multi-email `200` response does not document result ordering; those messages are deliberately left unattributed. A one-item batch has no ordering ambiguity.
- ToSend supports up to 50 `to`/`cc`/`bcc` recipients per message, but its send response does not document per-recipient acceptance. Multi-recipient messages therefore remain unmapped. A send with no provider ID, redirected recipient, or missing internal organization metadata is also untracked.
- Webhooks use `X-ToSend-Signature: sha256=<HMAC-SHA256 of the raw body>`. Provider events can be duplicated and are deduplicated by message ID, event type, and recipient. ToSend documents that failed/slow webhook deliveries are not retried; valid signed events are acknowledged after verification or secure quarantine. ToSend supports `Idempotency-Key` for batch requests only, but the backend does not automatically retry sends; network-ambiguous sends remain unattributable instead of guessing.

After signature verification, the handler matches both provider message ID and exact recipient fingerprint against one unambiguous mapping. Only then is an `EmailDeliveryEvent` stored as verified with that mapping. A message accepted by the provider but whose webhook arrives before the send mapping commits is first quarantined and reconciled after the mapping is persisted. Replays produce one verified event. A later-discovered provider-ID collision makes the mapping ambiguous and hides its events from tenant queries without deleting their history.

Profile and application resolution is limited to unique, ownership-consistent records in the verified organization; shared email addresses do not select a first match. Verified critical alerts go only to active local Lead Mentors with valid profile contact addresses and contain a generic notice, not recipient, profile, or provider diagnostic data. Audit records likewise omit addresses, payloads, and raw provider reasons.

Sliding-scale reviewer notices and critical delivery alerts require a complete,
same-organization Adult profile for each active Lead Mentor. They use personal
email first, then organization email, and never fall back to a login address.
An invalid nonblank personal address is skipped rather than falling back.
Missing or invalid contacts are skipped with an ID-only warning; if no local
Lead Mentor has a usable contact, no notice is sent. Check Lead Mentor profiles
before deployment with the read-only `report_lead_contact_readiness` command
described in `docs/operations.md`; missed critical alerts require manual review
of delivery events.

New-application notices to Lead Mentors use the same validated local Adult
profile contact policy. They still include applicant details, so missing,
foreign, or invalid contacts are skipped rather than using login addresses.
The Lead Mentor contact readiness report also applies to these notices.

Existing delivery events default to unverified and remain unchanged; they are hidden from tenant issue lists, profile badges, counts, resolution actions, and audit summaries until separately reviewed. New unmatched, ambiguous, malformed, or early events are retained in an encrypted quarantine available only to platform superusers on the root domain. Review is read-only. `cleanup_email_delivery_quarantine` is dry-run by default; `--execute` deletes only records received at least 30 days earlier. A separately approved scheduled execution is a release prerequisite; this implementation does not configure a scheduler, and retention is not operationally guaranteed until one is configured.

---

## Organization Email History

Outgoing messages recorded by the history integration are retained per recipient
for 30 days. Lead Mentors can view history only for their current organization;
recipient addresses, subjects, and retained bodies are encrypted in the database.
Exact recipient lookup uses a keyed fingerprint, not a plaintext address index.

Ordinary messages and reviewed bulk categories retain the final rendered body so
personalized values remain available after source data changes. OTP and other
credential messages keep only generic category/status metadata and recipient
address; their subject and body are not retained. Attachments and embedded image
bytes are not included. Saved HTML is displayed as escaped source, not rendered.
Each access to a history entry is audited without including message content or
addresses in audit metadata.

History status distinguishes a recorded attempt, backend acceptance, failure,
and unknown outcome. Acceptance is not proof of delivery or reading, and a
multi-message backend count cannot identify individual outcomes reliably. The
history integration applies only to send paths that provide trusted organization
context; unscoped messages are not assigned to a tenant by guessing.
