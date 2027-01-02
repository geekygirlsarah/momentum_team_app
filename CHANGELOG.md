# Changelog

All notable changes to this project will be documented in this file.

## 2027-01-01

### Added
- Students and applicants can indicate homeschooling without entering a school name; existing school names are unchanged.
- The portal now records each team's monthly active student count, visible to platform admins. No charges are made.
- Platform admins can create tiered billing plans and assign them to teams. Lead Mentors have an Admin > Billing page; once a team has a plan it shows estimates, counted students and past months. No charges are made.
- Platform admins can attach a billing agreement and time-limited discounts to a team, and release monthly statements. Lead Mentors see a banner until they accept, and can view and print statements. No payment is collected.
- Lead Mentors can review and confirm organization-scoped legacy school matches to the NCES catalog, with optional individually selected application drafts.
- Platform admins can manage teams, race/ethnicity options, and mentor onboarding steps in Django admin, and search the read-only NCES school catalog.

### Changed
- School reconciliation hides unused schools by default with an option to show them, displays both addresses for confirmation, and explains how to handle outdated NCES addresses.
- Django admin program creation now requires an organization and limits feature choices to that organization. Student, adult, application, and travel admin forms display more current model fields.
- Student admin can edit organization-scoped legacy school links and NCES matches separately, including clearing a match for reconciliation.
- Student admin saves preserve guardian relationships that are not shown on the form.
- Reconcile Schools now shows only the selected school's review, with a link back to the full list, instead of placing the review below every school.

## 2026-12-31

### Changed
- Private-school imports now accept alphanumeric PPIN identifiers instead of incorrectly rejecting schools whose IDs contain letters.
- The shared NCES school catalog now supports public and private schools, including their separate identifiers, FIPS codes, district fields, and statistical-geography fields. The importer accepts each source CSV separately while keeping existing public catalog links stable.
- Parents can sign up linked students for trips and manage their travel choices without a student login; approval and signed permission forms remain separate.
- Approved typed application answers now appear on the linked student's profile for Lead Mentors, alongside answers from legacy conversions.
- Mentors with attendance access can download a student-only attendance CSV for an accessible program when a Lead Mentor enables the new Attendance export permission. Students can also export their own attendance, including past programs.
- Application student grades now determine graduation year on the server, including when JavaScript is unavailable. Changing a grade in typed application review also recalculates the year.
- Django admin is available only on the configured root hostname, including its login route; it remains restricted to active superusers.
- Guest form confirmations use the team's approved notification sender and reply-to, with the Momentum sender as fallback. Messaging no longer offers the Momentum sender alongside named team identities.
- Form changes have tenant-attributed audit entries without exposing before-and-after values in application log output.
- Team lead mentors can inspect redacted before-and-after audit snapshots for their organization.
- Removed the one-time medical repair command and legacy secret-derived encryption recovery. Key rotation now reports unreadable records without replacing them with older application answers.

## 2026-12-30

### Changed
- New teams created in Platform Admin receive independent program-feature choices without enabling features or copying another team's configuration. Program create/edit forms only offer and accept the current team's feature records.
- Platform Admin and Portal Settings now share one organization name, email brand color, contact email, phone, and email footer. Login help and email footers use the same contact. Subdomain and active status remain platform-controlled and are displayed read-only to teams. Migration `organizations.0031_consolidate_organization_branding` preserves existing team email branding when reconciling obsolete platform overrides.
- Former hardcoded GoS hostnames now resolve only through organization-owned domain configuration; the default-organization environment variable is no longer used. Verify existing custom-domain records before deployment.
- Mentor agreement seeding now requires an organization and policy file, and scopes versioning and deactivation to that organization.
- Shared agreement, guest-review, and installable-app labels no longer use GoS- or CMU-specific branding.
- Organizations now use one Team subdomain field instead of separate slug and subdomain aliases. Migration `organizations.0029_single_portal_address` removes the redundant alias; `0030_rename_organization_slug_subdomain` renames the retained slug to subdomain without changing its values. GoS keeps its `gos` address and legacy domains.
- Platform Admin organization creation now prioritizes team identity, portal address, time zone, support contact, and email reply-to, with optional branding and deferred advanced setup.
- With scoped login enabled, creation prepares the initial Lead Mentor invitation without sending it or matching an existing global account. The organization detail page now shows a launch checklist and prominent invitation preparation/send/retry actions; the first program can be configured after the Lead Mentor joins.
- Quick-start edits preserve unsubmitted school-account and login-email policies, historical allowed-domain values, and unrelated email/payment settings. The unused Allowed Email Domains input and its automatic-routing claims have been removed.
- Organization health diagnostics exclude disabled accounts and foreign-organization profiles, agreements, acceptance records, and clearances. Health status no longer claims end-to-end launch readiness.

## 2026-12-29

### Added
- Signed travel file cleanup can be previewed with `retry_signed_permission_cleanup --dry-run` without deleting files.

### Changed
- Local development can opt into loopback-only login IP resolution without changing the configured email backend.
- The team login page prioritizes code entry after a request, displays notices once, and shows the configured portal support contact.
- Enabled scoped authentication for tenant and platform accounts. Tenant sign-in is available at `/login/` (`/tenant-login/` remains a compatibility alias), while platform sign-in remains at `/platform-admin/login/`; each sign-in is restricted to its appropriate host and scope.
- Tenant sign-in now uses `/login/`; `/tenant-login/` remains available as a compatibility alias, while platform sign-in stays at `/platform-admin/login/`.

## 2026-12-25

### Changed
- Email Settings explains messaging identities and places the add button beside their list.
- Email Settings groups the sender name and reply-to address before custom-domain setup and places the notification sender with sender identities.
- Email Settings separates sending-domain requests from portal addresses; custom email senders require a reviewed organization sending domain.
- Portal Settings explains each area's purpose and important choices in more approachable language for team administrators.
- Email Settings explains why a team might use a custom sending domain and clarifies that saving its details does not submit a setup request.
- Portal Settings explains the DNS and support steps for connecting a custom address and when reserved-domain recovery applies.
- The custom-address instructions open the Help pane with an editable portal-support request for domain setup.
- Platform Admin "Switch-over Readiness" (formerly Account Readiness) opens with a summary grouped into "Fix before the switch-over", "Worth a look", and "Normal", explains each finding type in plain language with how to fix it, links each entry to the page that fixes it, and now flags active team members who have no login address yet. `report_tenant_account_readiness` prints the same grouped summary and accepts `--summary-only`.
- The Set login address, Prepare separate platform account, Convert combined account, and profile review pages explain when to use them in plain language.
- When a login address is refused because a role requires an organization email, the backfill, Set login address, conversion, and login email recovery now name the role and allowed domain and explain how to fix it. Switch-over Readiness flags team members whose verified emails are not allowed for their role, and assigned login addresses that a role requirement no longer allows. The backfill, `assign_account_ownership`, and Convert combined account only apply the requirement for roles the person currently has, so a former mentor who is still a parent is not held to the mentor rule.
- Unticking Mentor, Parent, or Alumni on an adult now removes that role's access right away (previously only turning off "active mentor" did). Ticking a role again, or adding a new student link, restores it; saves that don't change a role never add or remove access, and every change is recorded in the audit log.
- Unticking Parent on an adult with linked students now sticks (saving the form used to tick it again) and keeps the student links, so it is easy to undo. The edit page warns about the kept links, and All Adults shows Lead Mentors "No role" and "Students linked, not Parent" badges.
- Platform Admin "Missing memberships" is now "Memberships out of sync" and can also reactivate a membership for a role the profile has ticked.

## 2026-12-22

### Added
- Platform announcements can include a scheduled public banner for maintenance warnings, visible across the site including to signed-out visitors.
- Platform Admin Account Investigation can now retire a floating duplicate account, remove legacy role groups from an account without memberships, and link an unlinked profile to an account. Each repair shows a preview, requires a reason and confirmation, refuses stale previews, and records the operator in the audit log. Matching `retire_user_account` and `clear_legacy_role_groups` commands preview by default.
- Platform Admin can merge one account into another from Account Investigation, with a side-by-side membership comparison and a link to retire the account when memberships differ.
- Platform Admin Profile Cleanup pages list duplicate parents, converted applications with missing parent links, and missing or outdated organization memberships, and fix one reviewed finding at a time with a reason, a stale-preview check, and an audit entry naming the operator.
- Platform Admin Profile Cleanup also lists likely duplicate students, with a link to each organization's student merge page, and active Student, Mentor, Parent, or Alumni memberships with no matching profile, which can be deactivated one at a time with a reason and an audit entry.
- Platform Admin Account Health reports login addresses shared across accounts or organizations, accounts still relying on legacy role groups, and unused accounts with no profile or membership.
- The Missing memberships preview warns when applying it would end Lead Mentor access that an account gets from the legacy LeadMentor group.

### Changed
- Merge Students and Merge Parents now show a side-by-side preview to confirm before merging, warn when a login account will move to the kept record, refuse if either record changed after the preview, and refuse to merge two records that both have login accounts (which previously left one account behind without a profile).
- `find_disconnected_accounts --fix` accepts an operator actor, a reason, and expected profile revision and account fingerprint, and refuses retired accounts.
- `merge_user_accounts` no longer rewrites profile history snapshots; they keep the source account id.
- `merge_user_accounts` now writes a `RECORDS_MERGED` audit entry, accepts `--reason`, `--actor-id`, and `--expected-fingerprint`, and refuses staff or superuser sources, sources with staged ownership, retired targets, and accounts that both hold a one-to-one record.

## 2026-12-21

### Added
- Platform Admin has read-only Account Investigation pages for accounts and Student/Adult profiles. They show login addresses, memberships, legacy-role fallback, current and historical profile links, the link audit trail, records referencing the account, and which profile the next code login would link. A disconnected-accounts report checks `find_disconnected_accounts` suggestions against profile history.

### Changed
- The navigation bar hides public marketing links when users are logged in.
- Organizations can choose a default messaging identity and opt in to the Momentum sender; messaging forms display sender and reply-to addresses.
- Portal Settings now lets users search section names and keywords in the navigation rail.
- Portal Settings now opens a grouped settings landing page when no tab is provided or an unknown tab is requested, instead of selecting Teams.

## 2026-12-20

### Changed
- Portal Settings' pending sliding-scale badge now counts only applications owned by the requesting organization.
- Portal Settings navigation now badges pending Lead Mentor invitations and domains awaiting DNS verification for the current organization.
- Portal Settings loads one section at a time: the selected section is the only one rendered, and its data is the only data prepared for the page.
- Settings navigation entries are links to each section instead of in-page tab toggles; existing `?tab=` addresses, section links, and redirects are unchanged, and an unrecognized section falls back to Teams.
- Role permission rows are now created when the Permissions section is opened rather than on any Portal Settings visit.

## 2026-12-19

### Changed
- Live code login no longer resolves accounts from profile contact emails or transfers verified addresses; unclaimed profiles link only after successful code authentication.
- The live authentication routes are code-only: password, signup, and email-management routes return 404, and `/admin/login/` redirects to code login.
- Security rate limits and kiosk/sign-out unlock state now use a shared database cache, client IPs resolve only through Cloudflare's header, and unlock codes are stored as keyed hashes.
- Public guest-form submissions are throttled per tenant and client IP and per tenant and email address.
- Student documents serve only PDF and raster images inline; guest-form and application uploads are checked for allowed extensions, signatures, and a 10 MiB default size cap.
- Tenant email settings validate sender domains against the organization's active DNS-verified domains; custom email domains, logo URLs, address formats, and test-email recipients are restricted.
- Django admin is restricted to active superusers; organization-owned program, school, and payment lookups now stay within the request tenant, and unscoped objects fail closed.
- Organization email domain settings now explain that subdomains are included.

## 2026-12-18

### Added
- A default-off scoped-authentication cutover candidate that closes global login paths when enabled and preserves separate tenant and platform sign-in.
- A temporary, default-off platform-superuser tool for checking the public ingress client-IP header.
- Staged tenant first login can create a scoped account for an unambiguous role profile after email verification; scoped routes remain disabled.
- Platform administrators can inspect readiness profiles and prepare reviewed tenant ownership for existing accounts.
- Platform superusers can correct Adult and Student profile contact emails from readiness reviews without changing scoped-login identity.
- Platform superusers can prepare a separate platform account and review a gated conversion of a combined team account.
- A public Getting Started guide with an organization onboarding preparation checklist and pilot-access expectations.

## 2026-12-17

### Added
- Staged Lead Mentor invitation verification can create a separate tenant account after email-code verification; the flow remains disabled until the authentication cutover.
- A Help pane for private team or portal support requests, replies, and administrator queues.
- Email notices for support replies that direct requesters to log into the portal to read them.
- Open-request count badges beside My help requests and administrator support queues.
- Unread support-reply badges that remain until requesters view each conversation, including closed requests.

### Changed
- The account menu now shows the user's first name and, when available, their organization-scoped protected profile photo.

## 2026-12-16

### Added
- Platform administrators can review and filter tenant-account readiness findings and open referenced accounts in User Support.
- Added public Momentum feature and proposed pricing pages, navbar links, and clear pilot, service, and subscription-billing qualifications.
- Outreach student stats now open as a page with hour definitions, links to event-filterable student details, and a matching self-service view for students.

### Changed
- Public marketing and privacy pages now use hello@momentumteam.app as their contact address.
- Replaced the team-specific public privacy notice with a Momentum platform policy, added public Terms of Service, and updated the shared footer links.
- Privacy and Terms footer links open in a new tab when followed from an organization portal.
- Features and Pricing navbar links now appear only on the main Momentum site, not on organization portals.

## 2026-12-15

### Changed
- Past trips now use scannable cards with clearly grouped travel readiness, parent approval and permission-form details, and student sign-up status.
- Travel and outreach event lists now link to individual event pages, keeping trip details, shifts, and sign-up actions off the growing overview lists.
- Individual outreach event pages show every shift immediately, and travel details no longer collapse trip content or repeat a past-trip history section.
- Mentor profiles now show tracking-only onboarding progress, with configurable organization steps and application, active clearance, and agreement status reflected in the checklist.
- Mentor roster onboarding progress now appears in its own column for active and inactive mentors.
- Mentor roster progress uses clear completion indicators and is visible only to Lead Mentors and each mentor for their own profile.
- Lead Mentors can edit all configured onboarding steps and save them together from the settings page.
- Lead Mentors can reorder onboarding steps, and mentor profiles and roster entries show visual progress bars.
- Mentor weekly digests summarize incomplete onboarding progress and steps mentors may complete; completed onboarding is omitted.

## 2026-12-14

### Added
- Balance sheets show past-due and total balances, and Lead Mentors can email only families with past-due amounts.
- Administrators receive sanitized email alerts for logged errors, including errors handled without a server-error page.

## 2026-12-13

### Changed
- Organization invitations now require a verified organization-scoped login address; global, allauth, and profile email values no longer establish invitation identity.

## 2026-12-11

### Changed
- Login codes and recipient addresses are no longer written to application logs, including in debug and staging environments.
- Disconnected-account recovery now rejects conflicting tenant ownership and memberships, requires writers to be stopped, and rolls back if recovery audit logging fails.

## 2026-12-10

### Changed
- Application-submission notices use Lead Mentors' local profile contacts instead of login addresses; missing or invalid contacts are skipped.

## 2026-12-09

### Changed
- Travel reminder email subjects now identify the student and trip.
- Lead Mentors can see when a travel reminder was last sent for each trip.
- Lead Mentors can send a confirmed manual reminder for outstanding travel requirements on an individual upcoming trip.
- Travel reminders can run for all active organizations in one scheduled command, or for a selected organization.
- Reorganized parent trip pages around each student's competition response, permission form, and approval, with clearer form downloads and optional chaperone signup afterward.
- Hide empty parent chaperone sections when signup has closed.
- Optional travel activities can be preselected for new signups without changing existing signups; students can no longer edit travel choices after the signup deadline, while Lead Mentors can.
- Travel emails now focus on changes that affect plans, choices, or amounts owed; decreases preserve approval, while increases and same-total choice changes require approval again.
- Lead Mentors can record or revise a linked parent's explicitly confirmed in-person travel decision from the student's Edit dialog or the roster bulk editor; the bulk editor also updates per-student costs and departures, while regular mentors cannot use it, parent self-service is unchanged, and required signed permission forms remain separate.
- The travel roster bulk editor groups students into expandable summaries with trip choices and parent-decision confirmations in separate sections.

## 2026-12-08

### Changed
- Saving a graduated Student or their linked local alumni Adult no longer changes the account's active state, and uses the Adult's name.
- Tenant announcements, calendar reminders, and mentor/alumni action-item emails use the local alumni Adult contact when the linked Student is graduated.
- Targeted action-item visibility and completion exclude enrollments with inconsistent organization ownership.
- Outreach confirmations, reminders, and cancellation notices use profile contact email instead of login email and skip records with inconsistent organization ownership.
- Travel student, mentor, and chaperone notices use profile contact email instead of login email; missing contacts are logged and skipped.
- Calendar reminders use a single local profile's contact address and name instead of login details; missing or ambiguous profiles are skipped.
- Tenant announcement emails use local profile contacts instead of account login addresses; missing, ambiguous, or invalid contacts are skipped.
- Action-item emails use local profile contacts rather than login addresses and exclude inconsistent enrollment and parent-relationship ownership.

## 2026-12-07

### Changed
- Sliding-scale reviewer notices and critical delivery alerts use Lead Mentors' local profile contact emails, not login addresses. Lead Mentors without usable local profile contacts are skipped.
- Outreach students can confirm signups for overlapping shifts; overlapping scheduled or completed intervals count only once toward hours.

## 2026-12-04

### Changed
- Weekly digests and monthly balance statements now use profile contact email only; recipients without a contact address are skipped and logged instead of using their login email.
- Mentor weekly digests now show the remaining champion and helper openings for each outreach shift and call out when a mentor is still needed.
- Weekly digests now group the week’s outreach, travel, chaperone, and calendar items under “Coming up this week.”
- Weekly digests now prioritize action reminders and upcoming events over progress summaries, with travel listed before general calendar events.

## 2026-12-03

### Fixed
- Restricted clearance-type management and existing-user Lead Mentor selection to the current organization. Invitations no longer change an Adult profile belonging to another organization.

## 2026-12-02

### Changed
- Removed the unused legacy mentor/volunteer/chaperone classification from Adult
  profiles, mentor imports, and the mentor directory. Parent, Mentor, and Alumni
  profile flags remain unchanged.

## 2026-12-01

### Changed
- Monthly balance statement emails now include each organization's saved payment instructions and validated online payment link.

## 2026-11-30

### Added
- Lead Mentors can see each active travel signup's posted trip charge and the student's current program balance on the travel roster; payment status is account-wide, not assigned to a specific trip.
- Lead Mentors can bulk update FIRST account, parent attachment, Consent & Release, and registered-team statuses by program; student profiles show the statuses per program. Existing Student-level values and history are intentionally not carried over.

## 2026-11-28

### Changed
- The announcements inbox now links eligible members to action item creation and the completion roster.
- Action item and announcement emails now explain what the recipient is being notified about.

## 2026-11-27

### Changed
- Competition events now show one student entry form with an attendance response instead of a separate, unusable travel signup form.
- Competition attendance responses and the student selector are sorted by display name.

## 2026-11-26

### Added
- Students, Mentors, and Lead Mentors can publish Action Items — to-do items targeted at a role (Student, Parent, Mentor, Lead Mentor, or Alumni), optionally scoped to one Team or one Group, with an optional due date. Action Items appear alongside Announcements in the same notification inbox and badge count, with an opt-in email notice to matched recipients.
- A student-targeted Action Item can be marked complete by the student themselves or by a linked parent acting on their behalf; completed items show grayed out with a checkmark at the end of the list, and an incomplete item past its due date is visually flagged as overdue.
- Lead Mentors can edit or delete a published Action Item (sending an opt-in update notice, or an automatic withdrawal notice only when an earlier notice was actually sent), and can view and adjust a completion roster for every matched recipient, including pre-marking members as already complete. Mentors can view the same roster read-only.
- Announcements can optionally send an email notice to their matched audience at creation, reusing the same notice-email delivery used by Action Items; existing Announcements are unaffected unless the new checkbox is checked.

## 2026-11-24

### Changed
- New applications now use the redesigned application process by default: student and guardian details are saved directly to an isolated draft profile as each step is completed, acceptance requires required forms and lead review of any new or ambiguous family matches, and a single reviewer approval finalizes the application without a separate "Convert" step.

### Fixed
- A student or adult record is no longer incorrectly treated as a duplicate email because of a same-email record in a completely different organization; email-match checks now only consider records within the same organization.
- Deadline reminders for an unfinished application are now due starting three days before the program's application window closes, matching the originally requested timing, instead of two.
- A profile-workflow application's direct edit to a student or guardian profile is no longer applied if the authorization it relied on (such as an existing guardian relationship) is revoked by another change in the moment between the authorization check and the write; the edit is now left for lead review instead.

## 2026-11-23

### Added
- Lead Mentors can select an organization's IANA time zone in Portal Settings; the calendar page, subscriptions, and weekly digest keep timed recurring events at the same local time across daylight-saving changes.
- Lead Mentors can edit typed student and guardian draft details on submitted profile-workflow applications; edits are conflict-checked, audited without recording sensitive values, and reset dependent identity and relationship decisions for review.
- Student and guardian details entered during a profile-workflow application now save directly to an isolated draft profile as each step is completed, instead of being merged in later from JSON. A uniquely identified returning student's or guardian's authorized edits apply immediately to their existing profile; a new person, an ambiguous match, or another guardian's details wait for lead review before anything changes.
- Deleting an application — whether an applicant withdraws it, a reviewer removes it, or it expires after 30 days unfinished — now also removes any new draft student or guardian profile it created for review, as long as that profile is still unused and not referenced by another application, so an abandoned application can no longer permanently occupy a family's email.
- Missing-document reminders now also reach a guardian linked through a profile-workflow application's draft, not only one found in the legacy application data.
- The safeguard that stops two profile-workflow applications from claiming the same family's email at once now also covers student/guardian records created or edited through staff forms, spreadsheet imports, alumni conversion, and record merges, not only the application itself.
- Merging duplicate student or guardian records now carries over any profile-workflow application's draft link to the surviving record, so a merge no longer disconnects an in-progress or already-reviewed application from its profile.

## 2026-11-22

### Added
- Lead Mentors can edit typed fixed and active frozen-question answers for profile-workflow applications awaiting review, with stale-edit protection and audit events that omit answer values.

### Fixed
- Platform and portal organization settings updates now preserve unrelated shared and structured settings, including email branding, sender identities, and payment instructions.

### Changed
- The travel event form defaults new events to competition, which can be turned off for non-competition trips; the option explains its badge and separate student attendance-response behavior.
- Student, parent chaperone, and mentor roster tables show departure columns only when organized travel is enabled and at least one departure exists.

## 2026-11-21

### Added
- Travel events independently configure organized travel and hotel needs; hotel room charts list numbered rooms and support traveler assignment, while emergency contacts remain available for local events.
- Lead Mentors can record actual hotel room numbers alongside the numbered room assignments shown to trip travelers.
- Lead Mentors can edit a mentor's trip departure, with choices restricted to departures for that trip.
- Lead Mentors can change a student's optional trip costs from the roster; updated costs require guardian approval.
- Travel itineraries use the existing TipTap editor for headings and lists; rendered descriptions are sanitized and calendar feeds receive plain text.

### Changed
- Lead student rosters show current trip totals and included cost items, make pending parent approval explicit, and list required/selected/not-selected cost states in the edit modal.
- Travel readiness follow-up counts use a high-contrast yellow badge with dark text.

## 2026-11-20

### Added
- Travel & Competitions events support explicit student attending/not-attending responses, optional organization-local event times, and signup deadlines; linked guardians and Lead Mentors can record responses, which remain separate from guardian approval and chaperone signups.
- Travel reminder emails for pending approvals and outstanding signed-form/departure actions three days after signup and seven and one days before travel; delivery claims are tenant scoped, reviewable by leads, and not automatically retried when uncertain.
- Travel families now receive separate notices for signup decisions, signed-form uploads, event updates, departure changes, and cancellations; event cancellations notify active families and signed adult attendees without linking to a deleted event.
- Travel signup readiness is shown separately for guardian approval, a current signed form, and required departure on family views, dashboards, and lead rosters; lead views summarize outstanding active signups without implying fees are paid.

### Changed
- Travel chaperone signup, cancellation, and lead-added buttons use higher-contrast gray outline styling.
- Travel event details default to collapsed; student rosters group by approval status and departure, show only outstanding follow-up in high-contrast warnings, and keep staff controls tied to each student.
- Student, parent chaperone, and mentor rosters use responsive tables; interested student rows no longer repeat guardian approval as a pending requirement.
- Travel roster actions use a compact edit modal, approved costs show their current included options to Lead Mentors, and Lead Mentors can remove mentors from trips.
- Parent travel approval, signed-form upload, competition attendance, and chaperone signup use larger controls with clearer spacing.
- Parent travel guidance distinguishes signed permission from portal approval and explains cost-only reapproval and outdated forms.
- Parent permission acknowledgments now explicitly confirm approval for the student to attend and for any listed costs.
- Past trips are grouped under a collapsed history section with outstanding follow-up flagged.
- Travel signup and selected-cost creation now commit atomically; signup notifications run after commit, and delivery failures no longer remove the signup.
- Travel signup transitions now lock and recheck tenant-scoped records; inconsistent linked student, guardian, or adult records do not receive travel notifications.
- Travel Django admin is read-only and available only to platform superusers outside tenant context.
- Lead departure reassignment and edits to a selected departure now require guardian reapproval while preserving the charge and valid signed form; pending families also receive event-change notices.

## 2026-11-19

### Added
- Travel trips can be free, can optionally require students to choose a departure, and let students edit their departure and cost choices with guardian reapproval after actual changes.
- Lead Mentors can change a student's departure without reopening guardian approval; the student and eligible guardians receive a notice.
- Travel rosters show pending parent approval, signed forms, and required departures. Linked guardians and Lead Mentors can upload signed forms, with protected downloads and separate parent approval.

### Changed
- Existing approved travel signups with permission forms, including past trips, return to pending parent reapproval while retaining their current charges. Signed forms remain valid for later reapproval until the blank form is replaced.

## 2026-11-18

### Changed
- Removed the redundant Basic export link from the student export modal; the configurable Export action remains available.
- Added a reminder to protect student information and delete exported files when finished.
- Added tenant-scoped application inactivity and deadline reminders with a read-only dry-run, protected resume/document links, and reviewable delivery outcomes; no scheduler is enabled.
- Added a dry-run-by-default, tenant-scoped 30-day application expiration command for unfinished drafts, parent handoffs, and submitted applications missing required forms; explicit `--execute` deletes eligible applications and their owned uploaded files, with no scheduler enabled.
- Restarting a verified duplicate application now retains older drafts and protected documents as superseded records; resume requires verification for the existing application, and guardian handoffs remain active until the guardian verifies access.
- Step 5 withholds student prefill and the guardian student picker, and Step 7 withholds direct guardian-email prefill and swap discovery, when an email matches multiple people in the same organization. Relationship-derived guardian prefill and student-address fallback require a uniquely identified student or linked guardian; conversion matching remains unchanged.

## 2026-11-17

### Changed
- Lead Mentors can select individual student export columns; existing export defaults and grouped export links are preserved.
- Switching an application to a different program preserves its program-bound custom-question answers and restores them if the applicant switches back.
- Staff application edits now require a signed current-state version and reject stale, missing, or forged form submissions without overwriting newer answers.
- Program-specific questions now appear on the applicant experience step, retain their wording per application, and required answers are checked again before submission.
- Required permission forms are collected before application acceptance; the reviewer rechecks uploads, while existing approved applications and guardian-protected document access remain supported.
- Primary and secondary guardian forms reject matching email addresses, including changes introduced while a form is being saved; blank secondary emails and distinct plus-tag addresses remain supported.

## 2026-11-16

### Added
- Portal announcements support sanitized light formatting, separate unread and read sections, recipient dismissal, and scoped publisher management with non-destructive withdrawal.
- Lead Mentors can add active, organization-local mentors to travel trips.
- Portal Settings can grant mentors read-only or read/write access to trip details; trip deletion and roster management remain Lead-Mentor-only.
- New travel fee options are required by default, and trip fees can be marked required for every traveler.

### Changed
- Announcement menus and publisher workflows consistently use “Announcements”; `/programs/announcements/` and `/platform-admin/announcements/` are canonical, with previous `/notifications/` URLs retained for existing links.
- Travel trip forms are grouped into clearer sections, and edits notify approved participants with a summary of changed details.
- Trip participant lists and their add controls are grouped into separate student, parent chaperone, and mentor cards.
- Mentors with travel read or write access can view student sign-ups; approval details and roster management remain Lead-Mentor-only.
- Trip student rosters group sign-ups by parent approval status and sort students by name within each group.
- Successful trip edits now show an informational notice describing who receives update emails.
- Trip change emails also reach opted-in signed-up mentors and parent chaperones, including when no students are approved.
- Approved travel charges are included in program balances; a changed student total is applied immediately, returns approval to pending, and is emailed privately to that student and eligible guardians.

## 2026-11-15

### Added
- Lead Mentors can view historical application experience answers on student profiles, including answers from separately linked applications.
- Program settings can store custom application questions with required, active, and display-order settings.

### Changed
- Lead Mentors can edit stored custom answers on submitted or approved applications, with stale-edit detection.
- Application review displays stored custom questions and answers in a readable format and flags malformed snapshots.
- The student profile's Application Answers card now also shows existing fixed profile responses and explains when no linked answers are on file.
- Signed-document notices and access codes go to the parent or guardian rather than the student; document verification no longer changes application email verification.
- Application forms show numbered steps instead of a percentage bar; the submission confirmation no longer displays the documents step as the current page.
- Condensed navigation into People, Admin, and Activities menus, and grouped platform operations to leave more room in the navigation bar.
- Mentor digital sign-out pages load individual signature images only when selected.
- Lead Mentors can search and filter their organization's audit activity in the portal instead of Django Admin.
- The audit log shows 50 recent actions per page by default, with options for 100, 200, or 500.

### Fixed
- Application conversion now reports missing or unreadable signed documents instead of silently omitting them from the student profile.

## 2026-11-14

### Added
- Added program-specific Groups as flexible student labels, with multiple assignments per enrollment and order item, multi-group email targeting, and migration of existing Crew/SubTeam assignments.

### Changed
- Group management now lives within each program, with clearer controls and a separate, opt-in Mentor permission.

## 2026-11-13

### Added
- Organization branding supports a team icon, an optional wide account-screen wordmark, and an optional host organization logo for receipts.

## 2026-11-12

### Changed
- Added a direct Email History link to the Lead Mentor Admin menu.
- Tenant resolution and role/membership helpers no longer silently choose GoS when organization context is missing; new organization account and branding defaults are neutral, and the global Django Admin audit view is platform-superuser-only.
- Legacy GoS portal, contact, clearance, and email-branding values are stored on the `gos` organization by migration, and tenant-facing email, calendar, and financial print branding now uses organization settings.
- Downloadable import samples use generic organization account/email headers and reserved example domains. The existing PA/CMU application clearance flow remains unchanged pending its planned redesign.
- Tenant email-history records now protect their organization from deletion while the records exist; platform-wide notifications remain organization-less by design.

## 2026-11-11

### Changed
- Removed Staff as a selectable notification audience. Active Staff members remain eligible for all-member organization updates, but role-targeted updates do not match them.
- Updates now use a compact bell icon with a numeric unread badge; platform administrators can review and manage global updates from the root-domain platform admin area.
- Root-domain platform superusers opening `/programs/notifications/` now go to the platform updates list, with a direct Updates link in platform navigation.
- Portal updates now identify their publisher and show whether they came from an organization or the platform.

### Added
- Added organization-scoped outgoing email history for Lead Mentors, with encrypted per-recipient content and 30-day retention.

## 2026-11-09

### Fixed
- Calendar event details open when an end time is missing, recurring events retain their duration across midnight, and private-link regeneration confirms without violating the security policy.
- Scheduled outreach, weekly digest, and monthly balance messages now exclude inactive organizations and ineligible participants; monthly statements honor adult email opt-in, and weekly digest branding and portal links use organization settings.
- Daily outreach reminders now combine a recipient's same-event shifts into one email with shift-specific details and calendar invites.
- Sliding-scale reviewer emails now go only to active local Lead Mentors with usable account addresses and contain a generic notice without student or household financial details; no global address is used as a fallback.
- Fee-added and payment-recorded notices now use the owning organization's validated payment guidance and neutral fallback, with tenant-safe email branding instead of hard-coded GoS/CMU destinations.
- Delivery issues now appear in tenant surfaces only when a provider event matches a trusted message-and-recipient mapping; unmatched and historical events remain hidden and are retained for restricted review.
- Program Mail Merge choices now include program years, default to active/upcoming programs, and let Lead Mentors opt into past or archived programs.

### Added
- Calendar events can be edited or deleted from the calendar, either individually or as a whole recurring series; repeat options now use clearer controls.
- Attendance kiosks have more sign-in and sign-out greetings for students, mentors, and visitors.
- Attendance kiosk mentor sign-out messages now thank mentors and show their volunteer hours in the current program this week.
- Added near-real-time `SECURITY_ALERT` audit events and tenant-scoped email alerts for unusual student-profile access and rate-limit breaches, with a configurable rolling threshold and six-hour per-user cooldown.
- Renamed the shared student/adult detail throttle settings to `PROFILE_RATE_LIMIT_*` while retaining the former environment variable names as fallbacks; throttling notices now use tenant-specific configured contact details.
- Added the same rolling rate limit for Mentor adult-profile detail requests, with a separate budget from student profiles.
- Added a rolling rate limit for Mentor student-profile detail requests, with a 429 cooldown notice and exemptions for Lead Mentors and superusers.
- Added Program Mail Merge for selected students, with organization-controlled Mentor access, per-student preview/test delivery, built-in attendance and outreach fields, and request-only custom grid values.
- Added an option to send mail-merge copies to linked parents who have enabled accounts and opted into email updates; student email and program name remain merge fields but are hidden from the data grid.
- Added a dry-run-by-default `cleanup_email_delivery_quarantine` command; explicit `--execute` deletes only quarantine rows at least 30 days old. Scheduling remains a separately approved release prerequisite.

## 2026-11-08

### Fixed
- `find_disconnected_accounts` now treats email/name matches as suggestions and requires an explicitly selected, independently verified organization/profile/user pair plus confirmation before linking; it refuses stale, foreign-owned, already-linked, staff, and superuser selections.
- `find_disassociated_parents` now limits recovery to ownership-consistent records in the application organization, assigns ownership to new relationships, and leaves mismatched links for generic manual review.
- Sliding-scale tax-form access now requires a Lead Mentor in the resolved organization or a platform superuser, and parent-derived student, finance, and travel permissions reject inconsistent cross-organization relationships and enrollments.
- Direct Django media URLs now also deny student documents, digital sign-out signatures, tax forms, and legacy mentor photos; existing files and storage paths are unchanged.
- Application conversion now matches profiles within the application organization, explicitly owns newly created records, and stops on foreign or inconsistent linked records without repairing them.
- Parent sliding-scale apply/withdraw, finance notifications, and review queues now fail closed on mismatched owners; local tax forms still clean up while foreign-linked forms are preserved for review.
- Weekly mentor digests and outreach reminders omit cross-organization records, and program-document deletion and duplicate-parent fixes refuse unsafe cross-tenant cascades or merges.
- `merge_user_accounts --execute` now refuses to transfer different organization memberships; matching memberships are consolidated without creating duplicate membership rows.
- Parent Payments now uses each organization's plain-text payment instructions and optional validated HTTP(S) destination from Portal Settings; blank instructions show a neutral contact-the-lead-mentors message, with no inherited GoS defaults.
- Weekly student and parent digests now limit recipients and content to ownership-consistent local enrollments and related records; inconsistent financial statements are labeled unavailable instead of reporting a zero or partial balance.

## 2026-11-07

### Fixed
- Attendance kiosk student lookup now requires an exact case-insensitive first and last name, ambiguous member matches ask for mentor help, and visitor sign-in requires at least two name parts.
- Attendance kiosk member name misses now explain the exact first-and-last-name requirement, and expired unlock cookies return mentors to unlock without being reported as a service outage.
- Program photo, map, sign-out, and school rosters now restrict students and programs to the current organization; travel self-signup requires an active enrollment in that tenant's program, and order shipping choices accept only carriers owned by the current organization.
- The program detail page no longer uses another organization's team records to decide whether to show team-assignment controls.
- Travel trip creation and inline departures/costs now inherit the program organization, travel mentor and parent signups persist their organization, and the dashboard displays the travel event's actual location.
- Application and guest-form review now requires a Lead Mentor in the current organization or a platform superuser; global reviewer permissions no longer cross tenant role boundaries.
- Signed mentor-agreement uploads are no longer served from public media URLs and can be downloaded only by the owner, a same-organization Lead Mentor, or a platform superuser through an audited private route.
- Badge prerequisite choices and displayed links now exclude foreign-organization badges, and program alumni pages no longer reveal a foreign program name.
- Outreach inline shifts and signup collisions, plus travel departures, costs, and adult signup links, are now organization-scoped; mismatched records are left unchanged and are not exposed or notified.
- Guest-form review and counts now require same-organization form/submission links; deletion is blocked before audit or cascade when foreign submissions exist. Parent/emergency-contact directories and mentor relationship edits now ignore inconsistent foreign links, while school choices remain shared.
- Tenant administrative views no longer accept a global Django permission as a grant in another organization; program, student/adult, relationship, and attendance imports scope existing records and explicitly assign new ownership while the shared school catalog remains global.
- Sliding-scale review and student selections are organization-scoped, and payment notifications with inconsistent cross-organization fee data are withheld rather than including foreign financial details.
- Guest forms and submissions now persist their organization without relying on the test-only default hook; signed submissions require an audited tenant-review download, and direct media URLs are blocked.
- Adult photos are served only through a protected endpoint for active members of the photo owner's organization or platform superusers; direct media URLs are blocked.
- Outreach and travel event deletion now refuses foreign-owned cascades; calendar source cleanup preserves rows with foreign exceptions. RFID management hides inconsistent foreign owners and refuses reassignment, outreach overlap validation ignores inconsistent foreign signups, and calendar feed management no longer displays foreign program names.

## 2026-11-06

### Added
- Added an opt-in `MAINTENANCE_MODE` environment variable that serves a non-cacheable `503` page for application requests while preserving static assets and the real health check.

### Fixed
- Organization-scoped non-superuser Lead Mentors can manage local program, student, financial, school, attendance, outreach, badge, order, and organization-account records, and review applications and guest forms. Related object lookups now enforce tenant boundaries; import access remains unchanged until those paths are safely scoped.
- Student and parent merges and alumni conversion now stay within the current organization; inconsistent cross-organization relationships block changes before records are transferred or deleted.
- Non-superuser Lead Mentors can manage travel trips and signups using their organization-scoped role; travel program lookups are tenant-scoped, and calendar event forms show the Feeds breadcrumb to authorized Lead Mentors.
- Support impersonation continuation pages now preserve same-origin metadata needed for HTTPS CSRF validation while withholding referrers from cross-origin requests.

## 2026-11-05

### Changed
- Monthly balance emails are sent separately for each eligible program, with neutral guidance to contact the program for payment instructions.
- Balance emails use saved organization branding or Momentum fallbacks; monthly command logs and dry-run summaries no longer include family identities or balances.

### Fixed
- Calendar source synchronization and reminder emails now respect organization ownership; reminders use each organization's branding and canonical calendar address.
- Private calendar feeds fail closed when ACL rows belong to another organization; ACL editing and feed deletion no longer expose or cascade foreign-owned records. Calendar pages and event APIs reject missing tenant context.
- Calendar event and exception operations validate the ownership chain, exclude foreign exceptions from recurrence and subscriptions, and prevent event deletion from cascading to foreign-owned exceptions.
- Program Messaging now limits programs, sender choices, subgroups, and broadcast recipients to the current organization.
- Applicant bulk messaging now scopes program choices, sender identities, branding, and recipients to the request organization, including all-program sends.
- Manual and monthly balance statements use tenant-scoped selections, contacts, sender settings and validated financial records; inconsistent program statements are not sent, and the fixed debugging BCC has been removed.
- Application review actions and stale cleanup now scope applications and program choices to the request organization; inconsistent foreign-owned document submissions are not exposed, overwritten, or cascaded away.
- Student/adult profile details, edits, linked relationships, and sensitive background-check/document paths now enforce the request organization's ownership; mismatched objects are denied before role permissions are evaluated.
- Portal Settings now scopes team, crew, subteam, program, and kiosk configuration data to the current organization; new child configurations require a local program, and deletes preserve foreign-owned enrollments.
- Email Settings now distinguishes an organization's sender override from the shared default, so unrelated settings saves do not pin the current default.
- Attendance kiosks now isolate kiosk, person, RFID, and attendance data by organization. Unlocking requires an eligible active account, rate-limited one-use codes, and a signed tenant-bound cookie; previously unlocked kiosks must be unlocked again.
- Digital sign-out stations now enforce organization ownership, require eligible accounts for rate-limited one-use unlock codes, and use signed station-bound cookies; previously unlocked stations must be unlocked again.

## 2026-11-04

### Changed
- Portal settings now show each organization's Momentum address separately from email sender settings, and email branding has its own tab. Custom sending-domain preferences are clearly identified as requests that do not configure DNS or change delivery.
- Authenticated tenant access now requires an active membership in that organization, except for platform superusers and limited sign-in, invitation, and integration routes. Legacy group-only accounts and suspended memberships must be reviewed before deployment.
- Email branding no longer has a separate portal URL override. Login and application emails use the organization's canonical portal address; previously saved overrides remain stored but are ignored.
- Support impersonation now uses a one-use, five-minute tenant-host handoff with explicit organization selection and confirmation; platform superuser sessions are not transferred to tenant hosts.

### Fixed
- Mentor agreement settings, acceptance, enforcement, and digest action items are scoped to the current organization; mismatched adult profiles cannot accept another organization's agreements.
- Tenant routing now uses Django-validated hostnames, ignores organization-routing headers, constrains subdomains to the configured root or `.localhost`, and returns 404 for unresolved non-platform hosts instead of applying session/default organization fallbacks.
- Cached host mappings are checked against the organization's current active state and domain configuration before reuse.
- Scoped team assignments, school directories and merges, dashboard data, and navigation to the current organization. Global legacy lead groups no longer override existing organization memberships.

### Added
- Added a custom portal-domain registry with normalized unique hostnames, DNS TXT ownership checks, tenant-facing setup instructions, and operator-gated activation after DNS, HTTPS, and trusted host admission are confirmed. Existing legacy domain routes are retained temporarily and are not auto-migrated as verified.

## 2026-11-03

### Fixed
- **Marketing portal links and dashboard logging**:
  - Team directory links now use each active organization's configured custom domain or tenant subdomain, and the displayed/searchable destination matches the link.
  - Alumni dashboards without a linked student record now receive an empty program history instead of resolving a missing template variable.
  - Django template and other core Django log records no longer propagate to the root console handler and appear twice.

## 2026-11-02

### Fixed
- **Organization-scoped role resolution for legacy accounts (`programs/permission_views.py`, `programs/signals.py`)**:
  - Users with no `UserOrganizationMembership` rows (accounts predating per-organization memberships) once again resolve roles from their Adult/Student profile and legacy role groups — including for org-scoped checks — so existing logins are no longer locked out. Users who do have membership rows remain strictly scoped to the organization being checked, so cross-organization access stays denied.
  - Saving an Adult or Student profile now creates the matching organization memberships automatically (mirroring organizations migration 0003). Deactivating a profile flag (e.g. `mentor_active`, `graduated`) deactivates the matching membership; profile saves never re-activate a membership that a platform admin suspended.
  - Platform Admin organization health now counts distinct people (not membership rows) for mentors, fixing inflated "mentor(s) missing accepted agreements" numbers for users holding both `LeadMentor` and `Mentor` memberships.

### Added
- **Backfill command for legacy profiles (`programs/management/commands/backfill_profile_memberships.py`)**: `python manage.py backfill_profile_memberships` idempotently creates missing `UserOrganizationMembership` rows for existing Adult/Student profiles. Optional at deploy; see `docs/operations.md`.

## 2026-10-31

### Added
- **Multi-Tenant Institutional Email & Organization Account Customization (`organizations/models.py`, `GoSAdminPortal/adapter.py`, `programs/views/portal_settings.py`, `templates/programs/settings.html`, `templates/account/login.html`)**:
  - Replaced hardcoded CMU Andrew ID assumptions with customizable institutional / organization email domains (e.g., `@somewhere.pa.k12.us`, `@scienceyrobotics.org`, or `@andrew.cmu.edu`) and customizable account identifier names (e.g., "Andrew ID", "School Account", "Sciencey SSO").
  - Added organization-level configuration for enabling/disabling institutional accounts (`org_account_enabled`), primary email domain(s) (`org_email_domain`), and account label (`org_account_name`).
  - Added granular role-based login enforcement toggles (`force_mentor_org_email`, `force_student_org_email`, `force_parent_org_email`, `force_alumni_org_email`) allowing organization administrators to decide whether mentors, students, parents, or alumni must log in using an institutional address or can use their personal email.
  - Added dedicated "Org Accounts" tab in Portal Settings (`/programs/settings/?tab=org_accounts`) and corresponding Platform Admin form controls allowing lead mentors and platform admins to manage organization account policies.
  - Enhanced the login interface (`templates/account/login.html`) to dynamically display role-based email requirements based on active organization account settings.
  - Updated member detail profiles and form views across adults, mentors, and students to render custom account names and respect organization account visibility settings.
  - Added comprehensive automated test suite in `organizations/tests/test_org_account_customization.py`.
- **Model Field Renaming & File Reorganization for Organization Emails (`programs/models/`, `programs/views/org_emails.py`, `programs/migrations/0126_rename_andrew_fields_to_org_email.py`, `templates/programs/org_email_management.html`)**:
  - Renamed institutional account and email fields on `Adult` and `Student` models (`andrew_id` -> `org_account_id`, `andrew_email` -> `org_email`, `andrew_id_expiration` -> `org_email_expiration`, `andrew_id_sponsor` -> `org_email_sponsor`), with backward-compatible model property getters, setters, and constructor kwarg mappings.
  - Created migration `0126_rename_andrew_fields_to_org_email` to rename the columns cleanly across `Adult` and `Student` tables.
  - Renamed view module `programs/views/andrew_ids.py` to `programs/views/org_emails.py` (with re-export proxy for backward compatibility) and renamed template `templates/programs/andrew_id_management.html` to `templates/programs/org_email_management.html`.
  - Added route `org-emails/` in `programs/urls.py` alongside backward-compatible `andrew-ids/` route.
  - Added validator `validate_org_account_id` in `programs/validators.py`.
  - Created dedicated automated test suites in `programs/tests/test_org_emails.py` and `programs/tests/test_org_email_extension.py`.

## 2026-10-30

### Added
- **Platform Admin Domain Isolation & Dedicated Context Navbar (`organizations/platform_views.py`, `templates/base.html`, `GoSAdminPortal/context_processors.py`, `GoSAdminPortal/middleware.py`)**:
  - Enforced strict domain boundary isolation in `SuperuserRequiredMixin`: platform admin views (`/platform-admin/`) return HTTP 404 when requested through tenant subdomains (e.g., `team-name.momentumteam.app`), tenant custom domains, or tenant routing headers, ensuring platform management is only accessible via the primary root domain (`momentumteam.app` / `localhost`).
  - Added dedicated Platform Admin navbar layout in `templates/base.html` that automatically replaces team-specific dropdowns with platform administration items (Overview, Organizations, Usage Metrics, System Health, User Support, Audit Logs, and Django Admin) when browsing platform admin views, preventing cognitive overlap for users holding dual superuser and Lead Mentor roles.
  - Added "Return to Team Portal" action in the navbar and account dropdowns on platform admin pages, and updated tenant portal navigation to link platform superusers directly to the root domain platform dashboard.
  - Added `is_platform_admin` and `site_base_url` to `navbar_context` context processor and added `/platform-admin/` to `EXEMPT_PATH_PREFIXES` in middleware.
- **Momentum Marketing Home Page & Subdomain Routing**:
  - Implemented public marketing landing page on the root platform domain (`momentumteam.app`, `www.momentumteam.app`, and explicit `/landing/`, `/about/` routes) presenting platform overview, core feature pillars (applications, kiosk attendance, badging, purchase orders, outreach, and travel), active team directory, and direct portal login controls.
  - Enhanced homepage copy using marketing taglines, core value propositions ("Build season is chaotic enough", "Parents as partners, not unpaid finance dept", "Attendance hours are real data, not vibes", "Orders deserve a system", "Visible mentor coverage"), detailed operational module deep-dives, and an FAQ accordion, while strictly omitting tentative pricing/tiers.
  - Configured organization resolution (`organizations/utils.py`, `GoSAdminPortal/middleware.py`) to keep the root domain un-scoped (`request.organization = None`) to serve the public marketing page, while routing subdomains (e.g., `gos.momentumteam.app`) and CNAME aliases (e.g., `portal.girlsofsteelrobotics.org`) directly to their respective tenant organization.
  - Enhanced marketing landing page accessibility matching WCAG AAA standards with solid high-contrast buttons, pilot preview / coming-soon status notices, and a real-time searchable, scrollable team portal directory that scales cleanly as organization counts grow.
  - Added dedicated team portal login buttons on the marketing page and in the navbar for anonymous visitors.
  - Updated `ALLOWED_HOSTS` with default wildcard support for `momentumteam.app` and `girlsofsteelrobotics.org` subdomains.
  - Added comprehensive automated test suite in `organizations/tests/test_marketing_home.py`.
- **Multi-Tenant Platform Admin Dashboard & Impersonation (Phase 7)**:
  - Added dedicated platform administration portal (`/platform-admin/`) strictly restricted to active superusers via `SuperuserRequiredMixin`.
  - Added Executive Overview Dashboard (`PlatformDashboardView`) presenting real-time tenant counts, user totals, active program rosters, health summaries, and recent platform audit logs.
  - Added Tenant Organization Management (`PlatformOrganizationListView`, `PlatformOrganizationCreateView`, `PlatformOrganizationDetailView`, `PlatformOrganizationUpdateView`, `PlatformOrganizationToggleStatusView`) supporting custom subdomain configuration, branding, time zone and theme color overrides, active status toggling, and membership management with direct role assignment and invitations.
  - Added Organization Health & Readiness diagnostics evaluating lead mentor staffing, active program availability, and mentor compliance rates (background clearances and signed agreements).
  - Added Platform Usage Metrics (`PlatformMetricsView` at `/platform-admin/metrics/`) displaying multi-tenant activity aggregates for attendance hours/sessions, application pipeline volumes, purchase orders, outreach events, and role distributions.
  - Added System & Tenant Isolation Health Monitor (`PlatformHealthCheckView` at `/platform-admin/health/`) scanning all domain tables across apps for unscoped records (`organization__isnull=True`), probing database connectivity, and flagging tenant compliance issues.
  - Added Global User Support Directory (`PlatformUserSupportView` at `/platform-admin/users/`) enabling cross-tenant user lookups by name, username, email, phone number, and Andrew ID, with account status toggling.
  - Added User Support Impersonation workflow (`PlatformImpersonateUserView` at `/platform-admin/impersonate/<id>/` and `PlatformStopImpersonationView` at `/platform-admin/impersonate/stop/`) enabling superusers to troubleshoot user issues directly from their perspective with session protection, audit logging (`USER_IMPERSONATED`, `IMPERSONATION_ENDED`), persistent top warning banners, and one-click exit controls.
  - Added Cross-Tenant Audit Log Explorer (`PlatformAuditLogView` at `/platform-admin/audit/`) allowing superusers to search and filter platform-wide security, administrative, and access events.
  - Added comprehensive automated test suite in `organizations/tests/test_platform_admin.py`.
- **Organization-Scoped Lead Mentor Role & Management (`programs/views/portal_settings.py`, `templates/programs/settings.html`, `programs/permission_views.py`, `organizations/migrations/0004_convert_lead_mentors_to_memberships.py`, `organizations/services.py`, `templates/organizations/emails/invitation.html`)**:
  - Invented an organization-level Lead Mentor role decoupled from Django server-level `superuser` and `staff` flags, reserving `is_superuser` and `is_staff` for system administrators.
  - Added a dedicated "Lead Mentors" tab in Portal Settings (`/programs/settings/?tab=lead_mentors`) displaying active Lead Mentors and providing an interface to assign and revoke Lead Mentor status.
  - Added direct email invitation workflow (`Invite by Email`) alongside existing user assignment (`Assign Existing User`), enabling Lead Mentors to invite new leadership directly by email address with automated templated invitation notifications and tokenized acceptance links.
  - Unified the "Assign Existing User" workflow with the invitation acceptance flow, dispatching a formal Lead Mentor invitation email with role details and authority explanation that the selected user must review and accept before administrative access is enabled.
  - Added recipient email verification on invitation acceptance (`OrganizationInvitation.matches_user`), ensuring only the intended recipient can accept an invitation and preventing other logged-in users from consuming tokens, with account mismatch notices and a direct "Sign Out & Switch Account" action.
  - Added "Pending Lead Mentor Invitations" management table tracking pending invitations, 14-day expiration timestamps, inviter attribution, and controls to resend (with a fresh 14-day extension) or revoke pending invitations.
  - Refined the Lead Mentors table to present Name (via profile-aware user lookups), Email, Assigned On, and Last Logged In timestamps, removing the internal username column and server-level "Admin" badges for a uniform, organization-focused roster.
  - Positioned the "Lead Mentor Security & Authority" information callout box prominently at the top of the Lead Mentors management tab above the active roster.
  - Built safety confirmation workflow for Lead Mentor assignment and email invitations with a 3-second delay countdown and explicit confirmation acknowledgement before granting full administrative access.
  - Added self-removal lockout protection preventing the sole remaining Lead Mentor from accidentally stripping their own administrative access.
  - Added data migration `0004_convert_lead_mentors_to_memberships.py` converting all existing staff and superuser accounts to organization Lead Mentors for Girls of Steel.
  - Added `user_is_lead_mentor(user, org=None)` helper and integrated organization-level Lead Mentor role detection across all permission mixins, clearance models, Andrew ID management, forms, audit admin, and dashboards.
  - Added comprehensive test suite in `organizations/tests/test_lead_mentor_role.py`.

## 2026-10-29

### Fixed
- **Calendar Feed Recurring Event UNTIL Normalization (`calendar_feeds/utils.py`, `calendar_feeds/forms.py`, `calendar_feeds/migrations/0006_normalize_rrule_until.py`)**: Resolved `ValueError: RRULE UNTIL values must be specified in UTC when DTSTART is timezone-aware` errors during weekly digest generation and calendar feed event expansion by normalizing naive and date-only `UNTIL` parameters in RFC-5545 recurrence rules to standardized UTC timestamps (`UNTIL=YYYYMMDDTHHMMSSZ`), validating custom rules in forms, and sanitizing existing database records with a data migration.

### Added
- **Multi-Tenant Auth, Onboarding & Dynamic Organization Resolution (Phase 6)**:
  - Added `UserOrganizationMembership` model connecting users, organizations, and roles (`LeadMentor`, `Mentor`, `Parent`, `Student`, `Alumni`, `Staff`), with `OrganizationManager` (`OrganizationQuerySet`) scoping and unique `(user, organization, role)` constraints.
  - Added `OrganizationInvitation` model supporting secure invitation tokens, expiration dates, status tracking (`pending`, `accepted`, `declined`, `expired`), and acceptance workflows.
  - Enhanced `OrganizationMiddleware` and `resolve_organization_from_request` (`organizations/utils.py`) to resolve active tenant organizations dynamically from HTTP headers (`X-Organization`, `X-Org-Slug`, `X-Org-Subdomain`), subdomains (`<subdomain>.momentumteam.app`, `<subdomain>.localhost`), custom domains, and user session memberships, falling back gracefully to the default organization.
  - Integrated Momentum root domain configuration (`MOMENTUM_ROOT_DOMAIN = "momentumteam.app"`), `get_organization_url` helper, and updated `ALLOWED_HOSTS` wildcards.
  - Enhanced `get_user_role` and role check helpers (`user_is_parent`, `user_is_mentor`, `user_is_alumni`, `user_is_mentor_or_lead`) in `programs/permission_views.py` to evaluate against `UserOrganizationMembership` when scoped to an organization.
  - Added invitation review and acceptance view (`AcceptInvitationView` at `/organizations/invitations/<token>/`), exempting invitation paths from mandatory authentication so invited users can land and log in/register cleanly.
  - Registered `UserOrganizationMembership` and `OrganizationInvitation` in Django Admin (`organizations/admin.py`).
  - Added database migration `0003_organizationinvitation_userorganizationmembership.py` with data backfill for existing users in the default GoS organization.
  - Added comprehensive test suite in `organizations/tests/test_phase6.py` verifying memberships, invitations, subdomain routing, org-scoped roles, and invitation acceptance.
- **Multi-Tenant Permission System Scope (Phase 5)**:
  - Added nullable `organization` foreign key and `OrganizationManager` (`OrganizationQuerySet`) to `RolePermission`, with `unique_together = ("organization", "role", "section")` and database migration backfilling existing permissions to the default GoS organization.
  - Enhanced `can_user_read`, `can_user_write`, and `can_user_delete` in `programs/permission_views.py` to accept an `org` parameter and query `RolePermission.objects.for_organization(org)` (prioritizing org-scoped overrides over unscoped fallback records) while inferring `org` from `obj.organization` or `obj.program.organization` when omitted.
  - Preserved global `get_user_role` mapping while isolating role permission evaluation per organization.
  - Updated `DynamicPermissionMixin` and `_can_edit_bg` in `programs/views/mixins.py` to pass `request.organization` to permission checks.
  - Updated template tags `{% can_read %}`, `{% can_write %}`, `{% can_delete %}` (`programs/templatetags/permission_tags.py`) to automatically evaluate within `request.organization` context.
  - Updated Portal Settings (`PortalSettingsView`, `PortalPermissionsUpdateView`) in `programs/views/portal_settings.py` to initialize and update role permissions scoped to the active organization.
  - Added comprehensive test suite in `programs/tests/test_scoped_permissions.py` covering model scoping, custom organization overrides, view mixins, template tags, and settings management.
- **Extract Hardcoded Organization Constants to OrganizationSettings (Phase 4)**:
  - Extracted hardcoded GoS constants (organization name, "Champion" and "Helper" outreach labels, "Lead Mentor" label, default clearance types, sliding scale calculation configuration, email settings, and feature flags) into `OrganizationSettings` and `DEFAULT_ORGANIZATION_SETTINGS` with `SettingsDict` dot-attribute dictionary access.
  - Enabled dynamic template and view access via `request.organization.settings.<key>` and `request.organization.name`, falling back gracefully to defaults.
  - Added helper methods `get_setting` and `set_setting` on `Organization` and `OrganizationSettings`, plus `get_organization_setting` and `get_organization_settings` utilities in `organizations/utils.py`.
  - Added comprehensive test suite in `organizations/tests/test_phase4.py` verifying fallback behavior, dot-attribute lookups, custom setting overrides, and template rendering.
- **Month and Day Dropdowns for Student Clearance Age Cutoff Date (`templates/programs/settings.html`, `programs/forms.py`, `programs/views/portal_settings.py`, `programs/models/adults.py`)**:
  - Replaced the full date picker input with clean, intuitive Month (January–December) and Day (1–31) select dropdowns for configuring annual student clearance cutoff dates in Portal Settings.
  - Eliminated confusing year displays and date picker widgets when setting annual birthday cutoff rules (e.g. Age 17 by September 1).
- **Configurable Student Age Criteria for Background Clearances (`programs/models/adults.py`, `programs/views/portal_settings.py`, `templates/programs/settings.html`, `programs/forms.py`, `programs/migrations/0124_backgroundchecktype_age_criteria.py`)**:
  - Expanded student clearance applicability beyond fixed Sept 1 cutoffs to support both "Minimum age by cutoff date" (with customizable annual cutoff date) and "Minimum age during program enrollment" (evaluating whether an actively enrolled student reaches or turns the target age during an active program).
  - Organizations can configure either rule individually or combine both with OR logic in Portal Settings → Clearances.
  - Updated Portal Settings modals and clearance type badges to display the active age criteria clearly.
- **Multi-Tenant Dynamic Background Clearance Requirements (`programs/models/adults.py`, `programs/views/portal_settings.py`, `templates/programs/settings.html`, `programs/forms.py`)**:
  - Replaced hardcoded state clearance types with an organization-scoped, configurable `BackgroundCheckType` model supporting custom validity duration (years), applicable roles (students, mentors, lead mentors, parents, alumni), minimum student age requirements on Sept 1 of the academic year, and active status toggling.
  - Added a dedicated "Clearances" tab in Portal Settings (`/programs/settings/?tab=background_checks`) enabling Lead Mentors to create, edit, activate/deactivate, and delete clearance types.
  - Converted `BackgroundCheck` records to reference `BackgroundCheckType` foreign keys, with database migration `0123_background_check_type` migrating all prior student and adult clearances cleanly.
  - Updated Student and Adult profile cards (`templates/students/detail.html`, `templates/adults/detail.html`) and list badges (`templates/adults/list.html`, `templates/mentors/list.html`) to dynamically evaluate and display compliance status across all active clearance requirements.
  - Optimized queries and added cached clearance lookups across roster and list views to prevent N+1 queries.
- **Multi-Tenant Scoping by Default for New Features (Phase 3)**:
  - Added `OrganizationScopeMixin` in `organizations/mixins.py` (and re-exported via `programs/views/mixins.py`) that automatically scopes class-based view querysets to `request.organization` and assigns `request.organization` on newly created model instances in `form_valid()`.
  - Added `OrganizationFormMixin` and `limit_choices_to_organization` helper in `organizations/forms.py` (and re-exported via `programs/forms.py`) to automatically restrict `ModelChoiceField` and `ModelMultipleChoiceField` querysets to the current organization.
  - Added comprehensive test suite in `organizations/tests/test_phase3.py` verifying view query filtering, instance creation auto-tagging, form field choice restrictions, and un-scoped fallback behaviors.
  - Documented development patterns and guidelines across `AGENTS.md` for new models, views, and forms.
- **Multi-Tenant Scoping via OrganizationManager and OrganizationQuerySet (Phase 2)**:
  - Implemented `OrganizationQuerySet` and `OrganizationManager` (`objects = OrganizationManager.from_queryset(OrganizationQuerySet)()`) in `organizations/models.py` with `.for_organization(organization)` filtering.
  - Applied the manager across all models carrying an `organization` foreign key across `programs` (Program, Student, Adult, Enrollment, Fee, Payment, SlidingScale, FeeAssignment, BackgroundCheck), `applications` (Application, ApplicationDocumentSubmission), `attendance` (KioskConfig, KioskDevice, RFIDCard, AttendanceEvent, AttendanceSession, DigitalSignoutConfig, StudentPresence, DigitalSignout), and `outreach` (OutreachLocation, OutreachEvent, OutreachShift, OutreachSignup, OutreachMentorSignup).
  - Updated views and utility functions (`active_students`, `active_parents`, `active_mentors`, `active_alumni`, `students_in_running_programs`, student/adult directory views, dashboard KPIs, review queue, and attendance entries) to scope queries cleanly by `request.organization`.
  - Added full test coverage for manager/queryset organization filtering and multi-tenant view isolation in `organizations/tests/test_organization.py`.
- **Outreach Event Cancellation Email Notifications (`outreach/services.py`, `templates/outreach/emails/`, `outreach/views.py`)**: When an outreach event is deleted/cancelled, automated notification emails are dispatched to all registered champions, helpers, and supporting mentors with event details, scheduled dates/times, venue location, role labels, and links to upcoming events in the portal.
- **Enhanced Weekly Digest Metrics & Content (`send_weekly_digest`, `programs/services/digest.py`, `templates/programs/emails/`)**:
  - **Attendance Averages & Recent Activity**: Surfaced total logged hours, average weekly hours (matching the attendance chart season-to-date calculation), and days/hours logged in the past X days (`--days-ahead`, default 7) with multi-program breakdowns.
  - **Career & Season Outreach Summary**: Added career/season outreach totals including total completed hours, completed events count, and number of events championed.
  - **Calendar Integration**: Added upcoming team and organization-wide calendar events for the next X days from active calendar feeds visible to students, parents, and mentors.
  - **Action Items & Alerts**: Added actionable reminders for outstanding program balances due, missing/unsubmitted program documents, and PA background clearance alerts for students reaching age 17 and mentors.
  - **Mentor Operational Enhancements**: Added pending mentor agreement alerts, background clearance status, and travel/trip chaperone/driver commitments to mentor digests.
  - **Strict Parent Opt-In Enforcement**: Guaranteed that parents and guardians only receive weekly digests if they have explicitly opted in via `email_updates=True` on their profile, eliminating fallback overrides to protect family inbox preferences.
  - **Exclusion of Inactive/Unenrolled Students Without Content**: Ensured that the parent digest excludes linked students who are not participating in active programs and have no upcoming shifts, attendance, or action items, preventing empty student cards from cluttering family emails.
  - **Date-Formatted Subject Lines & As-Of Date Control**: Updated email subject lines to include the target date with ordinal formatting and team branding (e.g. `Your Girls of Steel Portal Update for November 1st`, `Your Girls of Steel Family Update for November 1st`, and `Your Girls of Steel Mentor Update for November 1st`) rather than individual names, and added `--date YYYY-MM-DD` option to `send_weekly_digest` for custom as-of date runs.

### Changed
- **Smart Filtering & Paid-Off Program Suppression for Monthly Balance Notices (`send_monthly_balances`, `programs/services/balances_digest.py`)**: Enhanced monthly balance statement command (`send_monthly_balances`) to avoid sending reminders to parents with a $0 balance unless they had a recent transaction (such as a payment or fee) within the past month (configurable via `--days-back` and `--date`). Statements also automatically exclude older, fully-paid-off programs with no recent activity so notices focus solely on programs with outstanding balances or recent transactions.
- **Dynamic Month/Year in Monthly Balance Statement Subject & Header (`send_monthly_balances`, `templates/programs/emails/monthly_balance_update.html`)**: Appended the statement month and year (e.g. `Monthly Balance Statement for Jane Doe - October 2026`) to monthly balance notification emails to ensure unique conversation threading across billing cycles and prevent email clients (like Gmail) from folding repeated statement content.

## 2026-10-28

### Fixed
- **Dynamic Organization Portal & Outreach Links in Emails (`outreach/services.py`, `templates/outreach/emails/`)**: Replaced hardcoded portal URLs with dynamic absolute links derived from the tenant's configured organization domain / portal settings (`portal_url`), falling back to the active site domain and branding name for multi-organization compatibility.

### Added
- **Outreach Sign-up Confirmation Emails with iCalendar (.ics) Attachment (`outreach/services.py`, `templates/outreach/emails/`)**: When students sign up as Champions or Helpers (directly or when added by mentors/staff), or when mentors volunteer to support an outreach shift, they automatically receive a confirmation email with event details, shift times, venue location, attendee roster (champions, helpers, supporting mentors), a direct link to the Girls of Steel Portal, child-friendly calendar invite messaging, and an attached standard `.ics` calendar file.
- **Automated Daily Outreach Reminder Command (`send_outreach_reminders`)**: Added a management command (`python manage.py send_outreach_reminders`) that finds outreach events happening the next day (or on a configured `--days-ahead` / `--date`) and sends automated reminder emails with complete event details, team attendee rosters, portal login links, and attached calendar invites to all signed-up students and supporting mentors.
- **Email Attachments Support in `send_templated_notification` (`programs/utils/notifications.py`)**: Enhanced `send_templated_notification` with an optional `attachments` parameter for seamless file attachment dispatch across all notification services.

### Utilities & DRY
- **Shared Spreadsheet Generation (`programs/utils/spreadsheets.py`)**: Extracted unified CSV and Excel (.xlsx) export utilities (`export_csv_response` and `export_xlsx_response`) with built-in styling, auto-column-width fitting, and currency formatting. Refactored roster exports (`ProgramStudentExportView`), attendance exports (`AllAttendanceView`), order request exports (`_OrderExportMixin`), and audit log exports (`AuditLogAdmin`) across apps to eliminate duplicate file construction boilerplate.
- **Standardized File Upload Paths (`programs/utils/files.py`)**: Introduced `build_upload_path` and `scoped_upload_path_builder` utilities for clean, standardized path generation across all model `FileField` and `ImageField` definitions (photos, signed waivers, tax forms, program documents, mentor agreements, guest permissions, and digital signout signatures).
- **Consolidated Record Merge Services (`programs/utils/merges.py`)**: Extracted atomic merge helper workflows (`perform_parent_merge`, `perform_student_merge`, `perform_school_merge`, `perform_visitor_merge`, and `carry_over_missing_fields`) consolidating relationship reassignment, duplicate cleanup, and field carryover across `ParentMergeView`, `StudentMergeView`, `SchoolMergeView`, `VisitorManagementView`, and the `find_duplicate_parents` management command.

### Testing & Quality
- **Modularized Model Test Suites (`programs/tests/test_models/`)**: Refactored the monolithic `programs/tests/test_models.py` into focused domain test suites (`test_programs`, `test_students`, `test_adults`, `test_finances`, `test_permissions`) mirroring the modular `programs/models/` package architecture.
- **Expanded Multi-Role Test Suite (`programs/tests/test_multi_role.py`)**: Added comprehensive test coverage for complex multi-role user scenarios (Parent+Mentor, Parent+Alumni, Mentor+Alumni, Parent+Mentor+Alumni, LeadMentor+Adult), role priority resolution, helper flag checks, object-level finance scoping, and active/inactive mentor transitions.
- **Expanded Financial Edge Cases Suite (`programs/tests/test_financial_edge_cases.py`)**: Added exhaustive test coverage for half-down rounding precision, fee assignment applicability filters, sliding scale date window boundaries, cross-program isolation, overpayments and account credits, zero-dollar fee cases, and model clean validations.

### UI Refresh
- **Consolidated Student Profile Actions (`templates/students/detail.html`)**: Removed redundant duplicate "View Contact & Personal Details" and "Edit Profile" buttons from the top navigation bar and hero header, scoping these primary actions cleanly within the dedicated "Personal & Contact Records" quick-action card.
- **Student Membership Inception ("Member Since [Year]") (`programs/models/students.py`, `templates/students/detail.html`)**: Added a calculated `member_since_year` property on the `Student` model that identifies when a student first joined the team (derived from earliest program start date, earliest enrollment creation, or student record creation), and surfaced "Member since [year]" in the profile hero banner and Participation Snapshot summary card.
- **Student Profile Overview & Progressive Disclosure (`templates/students/detail.html`, `programs/views/students.py`)**: Redesigned the student profile page to prioritize everyday participation and engagement metrics while placing confidential personal and emergency contact information behind a dedicated progressive disclosure action ("View Contact & Personal Details"). Surfaced preferred names first in the hero banner, aggregate and weekly attendance hours with direct drilldown links to attendance logs and charts, community service and outreach commitments (finalized hours, pending hours, shifts championed, and upcoming shifts), team/crew/subteam badges, and awarded badges in the default overview.
- **Streamlined Student Directory Actions (`templates/students/list.html`)**: Simplified student directory table rows by consolidating navigation into a clear primary "View Profile" action that navigates directly to the student's central participation hub.
- **Modernized Schools Directory (`templates/schools/list.html`)**: Refreshed the master schools directory with Bootstrap 5 cards, navigation pills between schools and districts, summary KPI metric cards (Total Schools, In District, Unassigned, Districts), sorted table with action icons, and an informative empty state.
- **Modernized School Districts Management (`templates/schools/district_list.html`)**: Enhanced school districts listing with summary KPI metric cards, navigation pills, badge-based school counts, and action buttons for editing and deleting districts.
- **Modernized Data Imports Dashboard (`templates/imports/dashboard.html`)**: Redesigned the imports dashboard with a guidance banner, category-specific card headers and accent borders, file upload inputs, overwrite controls, and direct CSV sample template downloads across students, parents, relationships, mentors, schools, and attendance imports.
- **Modernized Schools Forms & Modals**: Refreshed school and district create/edit forms (`schools/form.html`, `schools/district_form.html`), district delete confirmation (`schools/district_confirm_delete.html`), and school merge interface (`schools/merge.html`) with consistent card layouts, clear help banners, and styled action buttons.

### Architecture & Cleanup
- **Modularized `attendance/views.py` into `attendance/views/` package**: Refactored the monolithic `attendance/views.py` (1,680+ lines) into focused domain submodules (`sessions`, `hours_chart`, `visitors`, `rfid`, `imports`) while preserving complete backward compatibility and re-exports via `attendance/views/__init__.py`.
- **Modularized `orders/views.py` into `orders/views/` package**: Split `orders/views.py` (1,140+ lines) into modular submodules (`requests`, `orders`, `vendors`, `carriers`, `exports`, `mixins`) with re-exports via `orders/views/__init__.py`.
- **Decoupled Portal Settings Views from `programs/permission_views.py`**: Extracted portal administration settings views into `programs/views/portal_settings.py` to cleanly separate authorization logic/mixins from UI form handling views.
- **Modularized `programs/models.py` into `programs/models/` package**: Refactored the monolithic `programs/models.py` (2,500+ lines) into domain-focused submodules (`adults`, `agreements`, `communication`, `enrollments`, `fields`, `finances`, `geocoding`, `groups`, `permissions`, `programs`, `schools`, `students`) while maintaining complete backward-compatible re-exports and API parity via `programs/models/__init__.py`.
- **Removed Orphaned Review Templates**: Deleted legacy `templates/programs/application_review_detail.html` and `templates/programs/application_review_list.html` which were superseded by the dedicated `applications` app review workflow.

## 2026-10-27

### Security
- **Student Signed Document and Digital Sign-out Signature Encryption at Rest**: Student signed document uploads (`StudentDocument.file`) and digital sign-out signature images (`DigitalSignout.signature`) are now encrypted at rest in storage using symmetric Fernet encryption (`EncryptedFileField`) with key management tied to `FILE_ENCRYPTION_KEY`.
- **Authenticated Access Endpoints for Sensitive Documents and Signatures**: Direct media storage links for signed student waivers and digital sign-out signatures have been replaced with authenticated endpoints (`student_document_download` and `program_digital_signout_signature`) with strict role-based and relationship-based access controls (Lead Mentors, authorized Mentors, linked Parents, and the Student themselves).
- **Audit Trail Sensitive Data Sanitization**: Added automatic recursive redaction across the audit logging service (`audit/service.py`), ensuring that sensitive keys (such as passwords, secret tokens, API keys, and medical/allergy information) are sanitized and replaced with `[REDACTED]` in `before` and `after` audit log snapshot payloads.

### Removed
- **Redundant Invite-Only Calendar Feed Visibility**: Removed the redundant `"invite_only"` calendar feed visibility setting in favor of two distinct visibility tiers: **Public (no login required)** and **Members (logged-in users)**. Feed access for portal members continues to be configured via role-based access permissions (`Mentor`, `Parent`, `Student`, `Alumni`), ensuring full privacy control without confusing duplicate settings.
- **Program Hours Auto-Synced Calendar Feed Choice**: Removed the unused `"Program hours (auto-synced)"` source choice (`program_hours`) from calendar feed models and forms. Scheduled workshops and meeting hours are managed using manual calendar feeds with recurring events.

### Fixed
- **iCalendar Timezone Serialization (Thunderbird/External Calendar Sync)**: Fixed an issue where events imported into external calendar clients (Thunderbird, Apple Calendar, Google Calendar, Outlook) appeared with shifted times. iCalendar feed generators now convert timestamps to the configured portal timezone (`America/New_York`), emit explicit `DTSTART;TZID=...` and `DTEND;TZID=...` parameters, format recurring instance exceptions with timezone specifiers, and include `X-WR-TIMEZONE` headers.
- **Calendar Feed Creation Subscription Token Constraint**: Resolved a database integrity error (`NOT NULL constraint failed: calendar_feeds_calendarfeed.subscription_token`) when creating new calendar feeds. An automated idempotent schema migration (`0003_drop_subscription_token`) drops the obsolete legacy `subscription_token` column and index from databases migrated during early prototype development, aligning the schema with the tokenized `UserCalendarToken` architecture.
- **Calendar Feed Access Control (per role) Form Initialization**: Resolved an issue where creating a new calendar feed or editing a feed without saved permissions displayed an empty "Access control (per role)" table with no interactive inputs. The ACL formset now dynamically initializes form rows for all four system roles (`Mentor`, `Parent`, `Student`, `Alumni`) with recommended default permissions on new feeds and ensures all roles remain visible and configurable when editing existing feeds.
- **Calendar Feed Access Control (per role) Table Presentation**: Streamlined the access control table on calendar feed creation, edit, and permissions pages. Roles are now clearly printed as standard text labels with hidden form inputs rather than redundant dropdown selectors, and the non-functional deletion column and checkboxes have been removed since all standard roles are permanently present and managed via their read/write permission toggles.

### Added
- **Public Calendar Subscription Modal & Client Setup Instructions**: Anonymous and public visitors can now open the "Subscribe (ICS)" modal directly from the public calendar page. The modal provides a copyable public feed URL, quick one-click clipboard copying, setup guides for Apple Calendar, Google Calendar, and Outlook, direct `.ics` file downloads, and a quick login shortcut for members to access their personal unified calendar feeds.
- **Active and Upcoming Program Grouping for Calendar Feeds**: Calendar feed creation and editing forms now automatically group programs into Active, Upcoming, and Past optgroups. By default, active and upcoming programs are shown while past/archived programs are collapsed and accessible via the standard "Show past & archived programs" checkbox toggle.
- **Calendar Feeds Visual & Theme Standardization**: Modernized calendar feed and event management pages (event creation/edit, feed creation/edit, feed management list, access control permissions, and recurring exception forms) to match the portal's standard Bootstrap 5 theme with breadcrumb navigation, card headers, and responsive tables.
- **Personal Tokenized Calendar Subscriptions (ICS)**: Added secure personalized ICS calendar feeds (`/calendar/my/<token>/feed.ics`) and tokenized individual feed endpoints (`/calendar/<slug>/<token>/feed.ics`). Students, parents, and mentors can subscribe directly in Apple Calendar (iPhone/Mac), Google Calendar, or Outlook to automatically sync all meetings, outreach shifts, workshops, and competition trips they are authorized to view without interactive browser login.
- **Calendar Subscription Modal & Link Regeneration**: Added a subscription dialog on the main calendar view with one-click clipboard copying, setup instructions for major calendar apps, and the ability to regenerate private subscription tokens on demand.
- **One-Click Google Calendar Event Links**: Event details on the web calendar view now feature an "Add to Google Calendar" button, allowing quick one-off additions of specific meetings or trips to personal Google calendars.
- **Event Creation from Main Calendar View**: Added an "+ Add Event" button and feed selector directly on the main calendar page for mentors and staff who have write permissions on active calendar feeds.
- **Friendly Recurrence Builder for Recurring Events**: Enhanced the calendar event creation and edit forms with an intuitive recurrence builder (daily, weekly with day-of-week checkboxes, monthly, and interval / end-date / count controls) that automatically constructs valid RFC-5545 iCalendar rules (`rrule_ical`).
- **Automated Competition & Travel Trip Calendar Synchronization**: Added automated background sync for travel events and departures (`TravelEvent` / `TravelDeparture`). Trips and travel itineraries automatically populate and update on matching travel calendar feeds.
- **Initial Feed Synchronization on Creation**: Creating or editing source-managed calendar feeds (such as Outreach or Travel feeds) now automatically triggers initial data synchronization for all existing program records.
- **Development Calendar Seeding**: Added default calendar feeds (Public Events, Team Meetings, Mentors & Staff, Outreach, and Competitions & Travel) and sample events to `seed_db` for streamlined local development and testing.

## 2026-10-26

### Changed
- **Runtime vs dev Python dependencies**: `requirements.txt` now lists only first-party production packages (Django, gunicorn, etc.). Linters, coverage, safety, and pre-commit live in `requirements-dev.txt`. Production `build.sh` still installs runtime only; local `run_ci` scripts install the dev file.
- **OSV PR scan is runtime-only**: The GitHub OSV workflow now scans `requirements.txt` only (not `requirements-dev.txt`). Runtime pins include patched `certifi`, `idna`, and `h11`.

### Added
- **Portal URL link in automated email footers**: Outgoing automated notifications and transactional emails now link directly to the team's admin portal in the footer notice (`This is an automated notification from the [Team Portal](url).`). Organizations can customize their portal web address under Portal Settings → Email tab, or have it automatically resolve from their configured custom domain or site base URL.

### Fixed
- **PostgreSQL test connection stability during email dispatch**: Synchronous email dispatch used by tests no longer closes the active database connection, preventing subsequent tests and requests from failing with a closed-connection error. Background email workers continue to clean up their own database connections.

## 2026-10-25

### Fixed
- **toSend REST API email attachment delivery**: Fixed an issue where emails sent via toSend containing attachments (such as embedded inline images or files) were rejected by the toSend v2 API with HTTP 422 due to missing required `name` and `type` (MIME type) properties on attachment payloads. Serialized attachment payloads now provide both `name` and `type` attributes (alongside `filename`, `content_type`, and `disposition`) across all attachment formats.

## 2026-10-23

### Added
- **Multi-Tenant Master Email Templates & Branding Customization**: Added an organization-level master email template architecture and visual customization settings under Portal Settings → Email tab:
  - **Master Email Template (`base_notification.html`)**: Standardized all transactional notifications, application updates, and staff alerts around a responsive master layout shell enclosing modular body content. The shell provides responsive email client compatibility (Outlook, Apple Mail, Gmail), dark-mode styling, and structured organization branding.
  - **Portal Settings Email Branding Controls**: Organization admins can customize their primary brand colors (with interactive color pickers), header text colors, organization title, upload custom team logo files (PNG, JPG, SVG, WebP) or specify image URLs, manage address lines, configure program contact names/emails, and set custom footer notes/taglines.
  - **Live Interactive Email Preview**: Added a real-time email preview in the Portal Settings Email tab that immediately updates as admins adjust colors, logos, and organization contact information.
- **Automated Weekly Email Digest (`send_weekly_digest`)**: Added an automated Sunday morning digest system summarizing the week ahead tailored per role:
  - **Students**: Confirmed outreach shifts with dates, times, venue locations and addresses; open outreach opportunities in enrolled active programs needing Champions or Helpers; attendance hours snapshot; and upcoming travel commitments.
  - **Parents / Guardians**: Student schedules and outreach commitments, open volunteer opportunities, attendance summary, and travel highlights for their enrolled students. Guaranteed delivery ensures at least one guardian per active student receives notifications even if updates are disabled on secondary contacts.
  - **Mentors / Staff**: Confirmed mentoring and outreach support shifts, events needing mentors or student leads, and logged mentoring hours.
  - **Smart Suppression**: Empty digests with no upcoming commitments or attendance activity are automatically suppressed to minimize inbox fatigue.
- **Automated Monthly Balance Statements (`send_monthly_balances`)**: Added an automated monthly statement dispatched on the 1st of each month to parents and guardians for students with outstanding program fees or balances due across running programs, complete with itemized dues, sliding-scale adjustments, recorded payments, and a direct link to pay online.
- **toSend Webhook Receiver & Email Delivery Issue Monitoring**: Added an automated webhook receiver (`/api/webhooks/tosend/` and `/programs/webhooks/tosend/`) to capture email delivery failures, permanent/hard bounces, and spam complaints from toSend's API. Webhooks are secured with HMAC-SHA256 signature verification (`TOSEND_WEBHOOK_SECRET`). Incoming events are stored in `EmailDeliveryEvent`, automatically linked to matching Student, Adult, or Application records, and logged in the immutable audit log (`AuditEvent.EMAIL_DELIVERY_FAILED` and `AuditEvent.EMAIL_COMPLAINT`).
- **Immediate Lead Mentor Alerts for Critical Delivery Issues**: The portal automatically dispatches an immediate email alert to Lead Mentors whenever a hard bounce or spam complaint occurs, providing diagnostic reasons and recipient details so staff can reach out by phone or correct contact info.
- **Visual Profile Badges & Delivery Warning Banners**: Displayed prominent warning banners on Student and Adult profile detail pages and warning badges on directory rosters when an email delivery issue is detected.
- **Lead Mentor Command Center & Issue Resolution Tool**: Integrated unresolved delivery issue counts into the Lead Mentor dashboard and added a management view (`EmailDeliveryIssueListView`) allowing Lead Mentors to review, filter, and mark delivery issues as resolved once contact details are updated.
- **Audit Digest Integration**: Updated `python manage.py audit_digest` to summarize recent email delivery failures and spam complaints alongside security anomalies.

### Changed
- **Reliable organization logo display in email templates**: Uploaded logo files and relative logo paths now automatically resolve to full absolute URLs and use inline CSS dimensions and styling attributes, ensuring organization logos render reliably in Gmail, Outlook, Apple Mail, and mobile email clients without being stripped or broken.
- **Clean email message layout & sent timestamp in footer**: Removed the artificial notification title, date, and horizontal divider bar from the top of standard email messages, creating a clean, professional email layout. The sent timestamp is now cleanly positioned alongside the automated portal notice in the footer. Formal receipts and balance statements can continue to utilize custom letterhead blocks when itemized billing headers are needed.
- **Master template layout & branding unified across all outgoing emails**: Connected staff-composed bulk messaging (`ProgramEmailView`, `ApplicationEmailView`), portal and applicant login verification codes (`login_code_message.html`), guest form submission confirmations, and balance sheet statements (`balance_sheet_email.html`) to the tenant's master branded email template (`base_notification.html`). All outgoing communications now consistently render with organization branding (brand headers, logo, primary theme colors, physical address, and automated portal footer notices).
- **Email template address moved to footer & automated portal disclaimer**: Reorganized the master notification email template (`base_notification.html`) to place the organization's physical address, contact details, and custom footer notes in the email footer rather than at the top letterhead. Added a clear automated notification disclaimer (`This is an automated notification from the [Organization Name] Portal.`) in the footer, improved mobile readability for transactional notifications, and provided an optional letterhead block placeholder for formal receipts.
- **Clear, accessible wording for Email Settings and Custom Domains**: Updated the Email Settings page in Portal Settings to use friendly, non-technical explanations for all email delivery and sender configuration options. Replaced technical references (such as toSend engine and email delivery protocols) with straightforward language clarifying that messages are sent from the system's email address by default and can be customized with a friendly sender name, reply-to address, or custom sender profiles. Added a clear guidance box explaining custom sending domain setup (using verification records with domain registrars without needing changes to existing MX records or email inboxes).

## 2026-10-22

### Added
- **Organization email settings and sender identity management in Portal Settings**: Added a dedicated "Email Settings" tab in Portal Settings for configuring tenant sender branding, primary Reply-To routing, and team broadcast sender identities (e.g. Leads, Info, FLL). Staff can manage custom sender identities with display names and tailored reply-to addresses, ensuring high deliverability across transactional notifications and bulk broadcast features.
- **toSend REST API email backend integration**: Integrated native support for toSend v2 REST API (`ToSendEmailBackend`) for sending transactional and bulk emails via `POST /v2/emails` and `POST /v2/emails/batch` with automatic chunking of up to 100 messages per HTTP payload. Configurable via `TOSEND_API_KEY` (or `EMAIL_BACKEND=tosend`), with full support for `RedirectEmailBackend` dev routing and per-account sender identities.
- **In-process background email dispatcher**: Added an asynchronous non-blocking email task dispatcher (`send_messages_in_background`) using a bounded worker thread pool, ensuring database connection safety and eliminating web request timeouts for bulk messaging without requiring external queue infrastructure like Celery or Redis.
- **Dedicated notification sender identity and Reply-To routing**: Added support for distinct notification and broadcast sender configurations (`NOTIFICATION_FROM_EMAIL`, `DEFAULT_REPLY_TO_EMAIL`, and `DEFAULT_FROM_NAME`). Transactional notices, login OTP codes, and public application verification emails now send from a dedicated notifications identity while attaching Reply-To headers directed to the team or admin email address (`leads@girlsofsteelrobotics.org`). Bulk messaging views allow selecting sender identities with aligned Reply-To addresses.

### Changed
- **Individual recipient delivery for bulk emails**: Refactored bulk announcements (`ProgramEmailView`), applicant review messaging (`ApplicationEmailView`), and dues balance notices (`ProgramEmailBalancesView`) to construct individual messages per recipient addressed directly in `To:` rather than bundling 125+ recipients into a single `BCC` list. This prevents email provider spam flags, avoids BCC recipient caps, and dispatches in the background with immediate UI confirmation.

## 2026-10-21

### Changed
- **Dues owed page shows separate dues and balance columns**: The balances due (Dues Owed) page now displays two distinct columns for each student: "Dues Owed" (net program fees after sliding-scale discounts) and "Balance" (remaining balance due after payments). Summary totals for both columns are displayed directly following the active students table, and inactive/graduated students are excluded from the totals.
- **Unified templated OTP verification and login emails**: All OTP and verification code emails (including portal login codes, public application verification codes with resume links, and notification verification emails) now share a unified, standardized template format with both HTML and plain-text alternatives, removing all hardcoded message strings.
- **Program student list table width**: Expanded the program detail page's student roster and header layout to use the full standard container width with equal margins on both sides, matching the layout of the adult, parent, and student directory pages.
- **Travel pages sort students, parents, and mentors by preferred name**: Student sign-ups, mentor sign-ups, parent chaperones, staff sign-up forms, and parent view student listings on travel pages are now consistently sorted using the standard name order (preferred first name, falling back to legal first name, followed by last name).
- **Payment form payment type default**: The payment recording form now defaults the "Paid via" payment method dropdown to "Credit Card" instead of "Cash", matching the most commonly used payment method.
- **Mentors no longer see inactive students on program pages**: Inactive students (those marked inactive in a program or graduated) are now hidden from mentors when viewing a program's detail page, ensuring mentors only see currently active participants. Admins and Lead Mentors continue to see the "Students No Longer Active" section to manage inactive enrollments.
- **Roster export active status and mentor isolation**: Student exports for mentors are now strictly limited to currently active enrolled students (basic Name and Grade export). For Lead Mentors, the detailed student export includes all enrolled students and features an additional "Active" column ("Yes"/"No") indicating their active enrollment status.
- **Attendance charts exclude inactive students**: The program attendance hours chart and student attendance summaries now strictly exclude students who are inactive in the selected program or graduated, ensuring attendance statistics accurately reflect only active participants.

### Fixed
- **Adult list and merge screens sort by preferred name**: The parent merge screen, all adult lists (All Adults, Parents/Guardians, Mentors, Alumni), and attendance mentor selectors now consistently sort by preferred first name (falling back to legal first name if no preferred name is set) and then last name, rather than sorting strictly by legal first name.
- **Attendance kiosk bounds student lookup and sign-in to active program members**: The attendance kiosk lookup and sign-in endpoints now strictly filter students by active enrollment in the kiosk's specific program, preventing past or un-enrolled students with matching names or RFIDs from appearing in member lookup suggestions or recording attendance for that program.
- **Outreach: Overlapping shift sign-up prevention**: Students can no longer be signed up for conflicting or overlapping outreach shifts on the same date. The system now validates shift times on sign-up to prevent double-booking students across concurrent outreach events.
- **Sliding scale: Expiration date validation**: Added validation preventing sliding scale discount expiration dates from being set earlier than their effective start dates, protecting student balance sheets and fee calculations from date anomalies.
- **Digital Sign-out: Required student selection and presence validation**: Hardened the digital sign-out kiosk station backend to strictly validate student selections upon submission, preventing empty or absent student sign-out requests from processing.
- **Applicant review: Resilient application conversion**: The application conversion pipeline now defensively handles malformed or incomplete applicant and guardian data payloads, surfacing clear error messages rather than unhandled server errors during staff reviews.
- **Balance emails only target active students**: Sending program balance emails (such as emailing all students with an outstanding balance) now strictly excludes inactive and graduated students, ensuring balance notifications and statements are only dispatched to currently active students and their families.

### Added
- **Digital Sign-out kiosk station unlocking directly from the tablet**: Mentors can now unlock digital sign-out stations directly from the kiosk station itself using mentor email verification codes (OTP) without needing to navigate through the admin portal. When signed in as a mentor on the station device, a one-click unlock option is also available, and stations can be locked directly from the active sign-out view.
- **Edit and delete payments directly from the portal**: Lead Mentors and authorized staff can now edit or delete recorded payments straight from within the portal without needing Django admin. From the Payment Details page (accessible from a student's balance sheet), "Edit Payment" allows updating payment details, amount, payment method, check number, and notes; and "Delete Payment" prompts for confirmation before removing the entry, recalculating student balances automatically and logging the action in the audit trail.
- **Overlapping sliding scale notices and review indicators**: Added visual indicators and warnings across the portal when a student has multiple approved or pending sliding scale discount records. The sliding scale review queue highlights students with active discounts or multiple active records; the decision screen warns staff of existing approved records and clarifies that discounts do not stack; and student balance sheets display an informational notice explaining the date-precedence rule and which discount percentage is applied.
- **Expanded negative and edge-case test coverage**: Added comprehensive automated test cases across applicant conversions, digital signature decoding, order quantity/pricing boundaries, calendar recurrence error recovery, batch imports, and sliding scale date boundaries to ensure system stability.

## 2026-10-19

### Added
- **Inline image attachments (preventing Gmail message clipping)**: Pasted and inserted images in emails are now automatically extracted and attached as inline MIME attachments (`cid:`). This keeps the raw HTML message payload under a few kilobytes rather than hundreds of kilobytes, eliminating Gmail's 102 KB "Message clipped / View entire message" truncation while displaying images immediately.
- **Proactive composer payload size warnings**: The email compose editor now features a live message payload size counter and status indicator in the editor footer. If a message approaches or exceeds Gmail's size limit (e.g. from very large data tables or extensive text), an advisory warning flags the message before it is sent.

## 2026-10-15

### Added
- **Lead Mentors can export richer student lists**: The "Export Students" action on a program now opens a small window for Lead Mentors where they can choose an Excel or CSV file and tick exactly what to include - the usual names and grades, plus student contact details (email, phone, school), parent/guardian contacts (separate first/last name, each guardian's relationship, specific relationship like mother/stepdad, contact details, and whether they've agreed to receive updates), and balance information (fees, discount, payments, balance due). Everything is ticked by default, so "export" gives the full picture in one click, and the plain name-and-grade export is still available to every other staff member as before.
- **Every delete now asks "are you sure?" and is recorded**: Destructive actions across the portal — deleting an order, item, vendor, shipping company, outreach event or location, travel event, calendar feed or event, school district, program document, application, guest form, tax form, team/crew/subteam, kiosk configuration, mentor agreement, attendance entry, or a sliding-scale application — now show a confirmation prompt before anything is removed, so a stray click can no longer wipe data. Each confirmed deletion is also written to the audit log (a new "Record deleted" event type), capturing who deleted what and a snapshot of the record, so there is always a trail for the things that are gone.

### Fixed
- **Deleting a mentor agreement version from Portal Settings now works**: The Delete button in Portal Settings → Agreements posted the wrong identifier, so clicking it silently failed with "Agreement not found." It now deletes the chosen version as expected.

## 2026-10-13

### Changed
- **Students are marked inactive instead of being removed from a program**: The "Remove" button on a program's student list now reads "Mark Inactive" and simply moves the student to the "Students No Longer Active" section while keeping all of their records (enrollments, fees, attendance, history) intact. Students in that inactive section get a "Mark Active" button to bring them back, so a student who returns to a program can be reactivated without anyone having to re-add them. Graduated students don't show the reactivate button.

## 2026-10-06

### Fixed
- **Photo pages no longer risk overloading the database**: A page full of photos (like a program's photo grid) loads each image with its own request, and every one of those requests used to check who's logged in by reading the database. Enough photos loading at once could use up every connection the database allows, which then caused confusing "connection slots" server errors across the whole portal. Image, font/style/script, and health-check requests now skip all sign-in and session lookups, so browsing photos never touches the database.
- **The "Something went wrong" error page now shows even when the database is down**: The 500 error page previously tried to render the signed-in user's navigation menu, which needs the database — exactly what's unavailable during a database outage. The page now renders on its own without the site menu, so visitors get the friendly error message instead of a blank page.

### Changed
- **Removed an unused hidden step on every page**: A leftover internal setting (a per-user timezone preference that was never actually set anywhere) caused an extra database read on every single request. Nothing changes visually — times continue to display in the portal's home timezone as before.

## 2026-10-04

### Fixed
- **Email compose pages now build their editor in CI**: The automated test run previously failed on "The email editor bundle is missing" because CI installed Python dependencies but never installed Node packages or compiled the email-editor bundle that the compose pages load. Continuous integration now installs Node and runs the frontend build before the Django checks and tests, matching the local and production build scripts.
- **Attendance "Hours Chart" day filters and calendar (ICS) feed tests no longer expire**: A handful of automated checks hardcoded specific calendar dates (early September 2026) while the pages they exercise only show a rolling window of recent events (the last 30 days). Once that window moved past the fixed dates, the checks failed even though nothing was actually broken. These checks now pick dates relative to the day they run, so they keep testing the same behavior indefinitely instead of silently expiring.
- **Demo data always includes programs that are running "now"**: The `seed_db` demo-data command gave each program a fixed set of calendar months, so the four current-season programs only overlapped "today" between mid-June and late October. Outside that window the demo database had no current programs at all — dashboards and rosters looked empty and an automated check failed (the first of which would have started failing on November 1, 2026). Those programs are now positioned relative to the day you seed, so you always get the same useful mix of past, current, and upcoming programs no matter when you run it.
- **More date-sensitive checks no longer expire**: Several other automated checks used fixed dates for programs, birthdates, graduation years, and background-check clearance dates. Because those values are validated against the current date (a program has to be running, an applicant has to be 18 or younger, a clearance stays valid for five years), the checks would have started failing as the calendar moved on. They now derive those values from the day they run and keep testing the same behavior indefinitely.

## 2026-09-28

### Added
- **New rich-text editor for composing emails**: The message body on the "Email Program", "Applicant Messaging", and (optional) balance-sheet email pages now uses a new self-hosted editor (Tiptap) that keeps Word and Google Docs pastes readable — pasted lists stay lists (real bullets) instead of turning into run-together text, tables keep their borders, and line breaks no longer balloon into extra blank lines. Emails are sent as clean HTML with a readable plain-text fallback, and the preview shown before sending matches what recipients receive.
- **Paste and insert images in emails**: You can now paste a picture straight into a message (copy an image from a browser, screenshot tool, or file manager and hit Ctrl/Cmd+V) or add one with the new "Insert image" button in the editor toolbar. The picture is shrunk to a sensible size, converted to a lightweight JPEG, and embedded directly in the email so it displays for everyone — no broken icon placeholders. Up to 5 images per message; an image's alt text is used in the plain-text version for recipients who can't see images.
- **Longer emails stay comfortable to write**: The compose box no longer grows to the full length of your message — it keeps a comfortable height and scrolls as you type — and the formatting toolbar stays pinned to the top so bold, lists, and the "Insert image" button are always one click away instead of scrolled off-screen.

## 2026-09-26

### Added
- **Digital Sign-out: see team, crew, and subteam badges when marking attendance**: The "Who's Here Today?" list on a program's Digital Sign-out page now shows each student's Team, Crew, and Subteam badges (in their group colors) next to their name, so mentors taking attendance can tell groups apart at a glance — the same badges you see on the program Students page and photo grid.

## 2026-09-25

### Added
- **Local Development Email Safety & Redirection**:
  - **Console backend default in development**: In local development (`DEBUG=True`), `EMAIL_BACKEND` now defaults to `django.core.mail.backends.console.EmailBackend`. Outgoing emails (including login OTP codes and notification emails) print directly to the developer terminal rather than attempting live SMTP delivery, preventing real students or parents from being inadvertently emailed during testing.
  - **Email redirection backend (`EMAIL_REDIRECT_TO`)**: Added `RedirectEmailBackend` (`GoSAdminPortal.mail_backends.RedirectEmailBackend`) to safely reroute all outgoing emails to a designated developer or team inbox (e.g. `EMAIL_REDIRECT_TO="dev-team@example.com"`). The subject line is automatically prepended with `[DEV to: <original_recipients>]` and original recipient headers are preserved in `X-Original-To`.
  - **Outgoing email disable switch**: Support for disabling outgoing emails completely via `EMAILS_ENABLED=False` or `DISABLE_OUTGOING_EMAILS=True`, routing all messages into Django's silent dummy black-hole backend.
  - **Backend alias support**: `EMAIL_BACKEND` environment variable now supports friendly aliases: `console`, `smtp`, `dummy`, `locmem`, `filebased`, and `redirect`.
  - **Database email anonymization command (`anonymize_emails`)**: Added `python manage.py anonymize_emails` with `--domain` (default `example.com`), `--dry-run`, and `--force` flags to quickly scrub all real email addresses on Students, Adults, Users, and Applications in imported databases.

## 2026-09-24

### Added
- **Orders: Prompt for shipping cost and tax when marking an order as placed**: When Lead Mentors or administrators place a vendor order and click "Ordered" / "Mark as Ordered", a confirmation dialog now allows them to record the final shipping cost and sales tax right when placing the order. When mentors bundle items together initially, shipping and tax are optional and can be left blank. Teams can also view and edit shipping cost and tax at any time from the order's Shipping & Cost Details section.

### Fixed
- **Orders: Student and Mentor read permissions in Portal Settings**: Fixed a bug where the permissions settings page failed to display the "Read" radio option as selected for viewable order sections (`orders-view`). This previously caused read permissions to be inadvertently cleared whenever permissions were saved, blocking students from viewing order pages or submitting item requests even when write permissions were configured.

## 2026-09-18

### Added
- **Outreach: Lead Mentors can manage which mentors support a shift**: Beyond the existing student "Sign-ups" editing, Lead Mentors now have a **Mentor Sign-ups** button on each shift that lets them add or remove the mentors supporting it from a picker — handy when someone needs to be swapped in for a shift or a roster needs correcting after the fact. Regular mentors can still only sign themselves up or out.
- **Outreach: mentor support is always visible on event cards**: Each shift now always shows its **Mentors** line (with a count), listing who's supporting it — and when nobody has signed up yet it reads *"No mentors have signed up yet"* instead of hiding the section, so it's easy to spot a shift that needs support.
- **Outreach: "Needs Support" summary for mentors**: The summary tile that used to just show the program name now shows how many **upcoming events** still need at least one **Champion**, one **Helper**, and one **Mentor** — at a glance, mentors and Lead Mentors can see which roles are understaffed across all upcoming outreach.
- **Outreach: mentors listed by name everywhere**: The mentors shown on event cards and in the Lead Mentor "Mentor Sign-ups" picker are now sorted by display name instead of appearing in a random order, so it's easy to find who you're looking for.
- **Outreach: no more duplicate mentor names in the Sign-ups picker**: Fixed a bug where a mentor supporting more than one shift anywhere in the program could appear more than once in the "Mentor Sign-ups" picker — each mentor now shows up exactly once, in both the "All Active Mentors" and "Supporting Mentors" lists.

### Changed
- **Outreach: friendly dates in sign-up messages**: The confirmation messages after saving student or mentor sign-ups (and the messages when you sign up to support a shift) now show the shift date in a friendly format like "Oct. 24, 2026" instead of raw "2026-10-24".
- **Outreach: success messages no longer appear twice**: The confirmation after saving sign-ups (and the check-in page messages) used to show up both at the top of the page and again lower down — each message is now displayed exactly once.

## 2026-09-15

### Changed
- **Under the hood: an organization foundation (no visible change yet)**: The portal now keeps track of which "organization" each program, student, application, attendance record, and outreach item belongs to. For now there is exactly one — Girls of Steel — and existing data is automatically assigned to it when you upgrade. Nothing looks or behaves differently today, but this lays the groundwork so the portal can eventually host and keep separate more than one robotics team (each with its own programs, students, and settings) in the future.

## 2026-09-14

### Added
- **Parent cleanup commands**: Two new administrator commands make it easier to find and fix records left behind by old application-wizard bugs. `python manage.py find_duplicate_parents` reports parent/guardian records that look like the same person (same email plus name, or same name plus phone when no email is on file), separating unambiguous duplicates from cases that need a human (unnamed `(unknown)` records, or parents sharing an email with similar names). `python manage.py find_disassociated_parents` replays every converted application against its resulting student and reports parents that were captured but never linked (or linked in the wrong slot). Both are read-only by default; the reported IDs can then be fixed by hand in the portal. Pass `--fix` to `find_duplicate_parents` to merge only the unambiguous groups (reusing the exact logic of the Merge Parents page, keeping the most complete record), and to `find_disassociated_parents` to re-link unambiguous orphaned parents into the correct slot. All `--fix` actions are recorded in the audit log.

## 2026-09-11

### Added
- **Outreach: saved locations you can pick from instead of retyping**: Outreach event forms now start with a **Saved location** picker listing venues we've used before (name and address). Picking one fills in the location name and address automatically, and organizers can type a brand-new venue as before. Mentors and Lead Mentors can add a new location right from the event form (a "➕ Add a new location…" option), and manage the whole list — add, edit, or delete venues — from a new **Saved Locations** page (the "Saved Locations" button on the Outreach Events page). Each event keeps its own name/address, so editing or deleting a saved location never rewrites past events.
- **Calendar with subscribable feeds**: The portal now has a **Calendar** page (linked from the main menu, and open to visitors at `/calendar/`) that shows upcoming events across multiple color-coded calendars. Teams can manage feeds and events from the new "Calendar" section in Portal Settings (or the Calendar page for Lead Mentors): create **public** feeds anyone can view or **member** feeds readable by specific roles (Lead Mentors, Mentors, Parents, Students, Alumni — each can be given read and/or edit rights). Each feed has its own **ICS link** (e.g. `https://portal.../calendar/<name>/feed.ics`) you can subscribe to in Google Calendar or Apple Calendar, plus one combined public link. Events can be one-time or **repeating** (enter any standard recurrence rule, e.g. every week on Wednesdays) and can be **changed or moved on a single date** without affecting the other occurrences. **Outreach events now appear automatically** in an "Outreach" calendar on the Calendar page whenever outreach shifts are created or updated anywhere in the portal. A **reminder email** command (`send_calendar_reminders`) can notify everyone about events happening in the next week (run weekly by your system administrator). Student leadership, outreach, and other team calendars can be created by Lead Mentors from Portal Settings, then shared with families.

## 2026-09-10

### Added
- **Travel: parents can sign up as chaperones**: Parents of students in a program can now volunteer to help chaperone a trip from the Travel page ("I'd like to chaperone" button, with a departure picker when a trip has multiple). Once signed up they're shown on the trip with the other chaperones, get a confirmation email, and can back out any time ("I'm no longer available", which emails them). Lead Mentors can also add an eligible parent directly and remove anyone. Only parents who have at least one student actively enrolled in the program can sign up.
- **Travel section for programs**: Program pages now have a **Travel** section (turned on per program from the Features manager, like Outreach and Orders). Lead Mentors create trips that can have **as many departures as needed** (e.g. "Bus 1", "Airport 6:00 AM" — use the "Add Another Departure" button on the add/edit screen), a checklist of **cost items** (the "Add Another Cost" button lets you add any number, e.g. "Hotel (2 nights)" at a fixed price), an optional uploadable **permission form**, and a location/link. Students sign up for themselves (adding trips also on their dashboard), optionally picking a departure; their parents are emailed and must **approve** or **decline** the trip, ticking a box to confirm they've seen the permission form if one is attached. Parents can change their mind afterwards via "change decision", and students can withdraw and sign back up (parents are re-emailed). Students who were approved show the total cost they're responsible for, and a student's parents are always the only ones who can approve/decline for them. Mentors and volunteers can sign up to **go on the trip** (Lead Mentors mark who's driving, shown with a car badge), and everyone on the trip gets a status email at every step. Only Lead Mentors can add, edit, or delete trips; everyone else sees them read-only. Older trips stay listed at the bottom for reference once they've ended.
- **Kiosk: big full-screen success/failure confirmation**: When someone taps or signs in at the attendance kiosk, the whole screen now flashes green with a giant check mark and the greeting (or red with an X on a problem) instead of just a small message at the bottom. Easy to see from across the room, so students know right away whether their tap worked.
- **Kiosk: harder to confuse members and visitors**: The kiosk no longer uses tabs to hide visitors behind a menu. Members (blue side, left) and Visitors (green side, right) are now two big, always-visible columns side by side, so there's no "which tab am I on?" confusion. Visitors are told to use the left side if they're a GoS student or mentor.
- **Kiosk: RFID fobs recognized even on the wrong side**: If someone taps an RFID fob while the visitor box has focus, the kiosk recognizes it as a fob, routes it to the members sign-in, and signs the student/mentor in correctly instead of recording the number as a visitor name.
- **Kiosk: name check before entering as a visitor**: If a visitor types a name that matches a GoS student or mentor, the kiosk stops them and says "This name matches a student/mentor �?" please use the Members side," instead of creating a duplicate visitor entry.
- **All Program Entries: "Unique Attendees" summary tile**: The "Total Logged Hours" tile (redundant with the per-row durations) was replaced with a **Unique Attendees** count that shows how many distinct people have sessions matching your current program/date/status filters, broken down in the small text by **students, mentors, and visitors** (e.g. "3 students · 1 mentor · 2 visitors"). Great for a quick "who showed up" answer.
- **Faster attendance pages: smarter database indexes**: Student attendance now uses a `(student, check-in time)` index so the Students' attendance list and charts load faster, skipping a full-table sort. Two unused `(program, ...)` indexes on the raw attendance-event log were removed (nothing queries them) and one redundant `check-out` index was dropped — all less work for the database on every tap with no visible behavior change.
- **Hours Chart: "Days" column**: The Student Hours table on the attendance hours chart now shows how many distinct days each student attended, alongside the existing Hours, Avg Hrs/Wk, and Sessions columns. It counts the number of different calendar days a student checked in, so tapping in and out several times on the same day counts once. The count respects the same date-range and "Filter by Days" settings as the rest of the page.
- **Hours Chart: "Swap Axis" button**: The attendance hours chart can now switch between names along the left (the default tall view, so every student's name is visible and comparable even in a huge program) and names along the bottom (a wide view that first squeezes all bars into the available width, with an **expand** icon to widen it so every name stays legible by scrolling left/right). Both the sort buttons and the axis choice are preserved. The **Download PNG** button saves whichever orientation is on screen.

### Changed
- **Dashboard: "Active Students" now means students in running programs**: The Active Students card in the Lead Mentor overview now counts students who are actively enrolled in at least one program that is currently running (an active program whose dates are happening now) instead of every ungraduated student in the system. This makes the number a true "who's active right now" figure rather than a total roster count.
- **Program Messaging: the "Show past & archived programs" switch is now Lead Mentor-only**: Mentors can already only see current and upcoming programs in the dropdown, so the (useless) toggle to reveal past &amp; archived programs is now hidden for them and only shown to Lead Mentors.
- **Program Messaging: only shows teams, crews, and subteams that actually have students**: The subgroup filter lists now hide any team, crew, or subteam with no currently-enrolled, active students assigned (inactive enrollments and graduated students don't count). This keeps stale groups like old FLL Challenge teams from cluttering the messaging form for older-student programs.
- **Attendance hours charts are now one shared page**: The "Hours Chart" (from the Attendance menu) and "Program Hours" (from a program's Attendance menu) now use the exact same page and features — date-range and day-of-week filters, average-hours reference lines, sort by hours or name, "include students with no logged hours", summary stats, and PNG download. Opening "Program Hours" just lands you on the same chart with that program pre-selected in the dropdown. This also fixes student names showing up as "None [last name]" in the program view for students without a preferred first name — the shared page always shows the student's display name. The old `/attendance/program-hours/<id>/` URL still works; it now redirects to the shared chart.

### Fixed
- **Photo cropping now actually shows and works on profile edit pages**: The crop tool on the student form (and the mirrored mentor form) looked like a dead gray box because the image was wrapped in Bootstrap's `.ratio` container, which CropperJS's own container positioning overrode — pushing the real crop area below the visible modal where it overflowed behind the "Crop & Use" button (so nothing was clickable). The image is now wrapped in a simple `.cropper-wrap` that keeps the crop box inside the modal, and the modal body scrolls if the image is tall. The same fix also ships locally-vendored CropperJS assets (`/static/vendor/cropperjs/`) in favor of the CDN links, so the cropping tool can never be blocked again by CDN availability or Content Security Policy.
- **Mentors, parents, and adult volunteers can now crop their profile photos too**: The adult edit form (used by mentor/adult/parent profiles) previously offered a plain photo upload with no cropping. It now has the same "Crop Photo" dialog as the student form — square crop with circular previews, drag-to-position, scroll/pinch to zoom — consistent with the rest of the portal.

## 2026-09-09

### Changed
- **Streamlined the public application wizard (`/apply/`) to reduce confusion and wordiness**:
  - **Clearer field labels (`applications/forms.py`)**: Updated student and adult form labels to explicitly identify whose information is being collected (e.g. "Student's legal first name", "Adult's email address", "Student's personal email", "Adult's street address"). Added a clarification to the student email field that it's the student's own address, not a parent's, and that under-13 students don't need one. This directly addresses mistakes like a parent's name landing in a student field or a parent's email being used for the student.
  - **Anti-confusion callouts (`step5_student_info.html`, `step7_primary_parent.html`, `step8_secondary_parent.html`)**: Added friendly info banners making it clear that the student step is for the student only (adult contacts come later), and that the adult steps are for the adult contact's own details rather than the student's.
  - **Visual section headers on form steps**: Grouped the student form into labeled sections (Student name & identity, Student address, Student contact, School & grade, Demographics, Health & medical) and the adult forms into relationship/contact & address sections, using the same icon + uppercase-label styling as the rest of the portal.
  - **Modernized Review &amp; Submit step (`step9_confirm.html`)**: Converted each review section into a card with a header and an "Edit" button that jumps back to the relevant step, matching the portal's card-based layout, so applicants can correct mistakes before submitting.
  - **Condensed the Welcome page (`step1_welcome.html`)**: Replaced the wordy "Who can apply?" bullet list with three clean hoverable cards (Students, Parents/Guardians, Mentors/Volunteers), matching the portal's KPI-card aesthetic.
  - **Trimmed program selection copy (`step4_program.html`)**: Condensed the long sliding-scale paragraph into a compact info note.
  - **Refined progress bar (`_wizard_base.html`)**: Cleaner, thinner rounded progress bar with clearer "Step X of Y" labeling (removed the striped animation).

### Added
- **Follow-up refinements to the public application wizard (`/apply/`)**:
  - **Start / Resume action cards (`step1_welcome.html`)**: Replaced the stacked "Start" and "Resume" forms with two side-by-side cards — a prominent "Start a new application" card and a compact "Resume an application" card — so it's obvious how to both begin a fresh application and jump back into an in-progress one.
  - **"My school isn't listed" option on the school step (`forms.py`, `steps_student.py`, `services.py`, `step9_confirm.html`)**: The school field is now a searchable dropdown of schools already on file with a final "My school isn't listed" choice; parents who pick it can still submit (no school is created), and the Review step shows "My school isn't listed — we'll confirm the details with you." instead of a blank school.
  - **Application deadlines on the program lists (`step1_welcome.html`, `step4_program.html`)**: Each open program now shows "Applications close on [date]" right under its run dates (hidden when no close date is on file), so families can see at a glance when they need to apply.

### Changed
- **Follow-up refinements to the public application wizard (`/apply/`)**:
  - **Welcome message is now static (`step1_welcome.html`, `applications/models.py`, `applications/views/welcome.py`)**: Removed the admin-editable `SiteSettings` custom welcome message (and its admin screen and migration `0015_delete_sitesettings`) in favor of polished, hard-coded welcome content, eliminating one more place to maintain configurable copy.
  - **Grade label references July 1 (`forms.py`)**: The school &amp; grade step now asks for "Grade going into the program as of **July 1, <year>**", matching how grade eligibility is calculated for the season.
  - **Draft autosave on form steps (`_wizard_base.html`, step form templates)**: Wizard step forms (student info, experience, primary and secondary parent) now record entered values to the browser's session storage and restore them into empty fields, so parents who click **Back** mid-step no longer lose what they typed.
  - **Tidied up the Welcome step (`step1_welcome.html`)**: Unified all cards on the page (Start/Resume and the "Who can apply?" trio now share the same white, colored-accent style), tightened the intro copy and section spacing, and cleaned up the program rows so run dates and application deadlines sit on a tidy meta line.

## 2026-09-08

### Added
- **Modernized and streamlined Programs landing page (`/programs`)**:
  - **Programs Hub & Responsive Cards (`templates/home.html`, `programs/views/programs.py`)**: Replaced flat list groups with modern responsive cards displaying clear status badges (Active, Upcoming, Inactive), season year and grade-range badges, active student enrollment counts, enabled feature module tags, and direct quick-action buttons (`Open Program`, `Roster`, `Message Program` for current programs, and streamlined `Open Program` action for upcoming programs).
  - **Summary KPI Metric Tiles**: Added top KPI summary cards across program cohorts: **Total Active Programs**, **Active Students** enrolled, **Upcoming Programs**, and **Archived Programs** spanning historical seasons.
  - **Live Search & Status Filtering Toolbar**: Added an interactive filter toolbar supporting real-time search across program names, season years, and grade ranges, alongside one-click status filter buttons (`All Programs`, `Current`, `Upcoming`, `Past`).
  - **Structured & Collapsible Past Seasons Archive**: Organized historical cohorts into collapsible school-year accordion groups with program counts, an `Expand / Collapse All` toggle, and direct archive access, keeping 16 years of historical records accessible without cluttering the main screen.
- **Status-Based Temporal Program Grouping with Archived Programs Toggle**:
  - **3-Tier `<optgroup>` Dropdown Structure (`programs/utils/programs.py`, `templates/programs/email_form.html`, `templates/applications/review/list.html`, `templates/attendance/all_attendance.html`, `templates/attendance/hours_chart.html`, `templates/attendance/hours_visualization.html`)**: Organized program selection menus into three distinct status tiers: **Active Programs** (alphabetically ordered current cohorts), **Upcoming Programs** (chronologically ordered by earliest start date), and **Past / Archived Programs** (reverse-chronologically ordered by newest historical season first).
  - **Past & Archived Programs Toggle Switch (`programs/static/js/program_select.js`)**: Cleaned up the program selection interface by hiding past and archived cohorts behind a toggle switch (`Show past & archived programs`) by default across forms and filter dropdowns, preventing accidental messages and actions on past seasons while automatically revealing archived programs when viewing or pre-selecting a historical record.
  - **Shared Program Grouping Utilities (`programs/utils/programs.py`, `GroupedProgramChoiceField`, `GroupedProgramModelChoiceIterator`, `group_programs_by_status`, `get_grouped_program_choices`)**: Encapsulated reusable status grouping and form field classes across Program Messaging, Email Balances, Order Creation, Application Review filtering, and Attendance Analytics.

### Fixed
- **Fixed student and mentor photo cropping tool**: Removed corrupted integrity hashes from CropperJS assets in `templates/students/form.html` and `templates/mentors/form.html` that caused browsers to block photo crop initialization under Content Security Policy (CSP).
- **Resolved Content Security Policy (CSP) blocking on print buttons and interactive scripts**:
  - Replaced inline `onclick="window.print()"` attributes on the Program Emergency Contacts (`templates/programs/emergency_contacts.html`), Medical & Allergy Info (`templates/programs/medical_info.html`), Schools Breakdown (`templates/programs/schools.html`), and Signed Student Documents (`templates/programs/student_documents.html`) pages with nonced JavaScript event listeners so print buttons work reliably across all browsers under strict CSP settings.
  - Added CSP nonces to script tags in Order Request and Order Creation forms (`templates/orders/item_form.html`, `templates/orders/order_form.html`).
  - Replaced inline event attributes (`onclick`, `onsubmit`, `onchange`) with nonced event listeners and standard `js-confirm` handlers in Kiosk sign-in (`templates/kiosk/signin.html`), Who's Here Now (`templates/attendance/who_is_here.html`), Attendance Hours Visualization (`templates/attendance/hours_visualization.html`), RFID card management (`templates/attendance/rfid_management.html`), Andrew ID management (`templates/programs/andrew_id_management.html`), Duplicate application handling (`templates/applications/step3_duplicate_found.html`), and Team/Crew assignment tag removal (`templates/programs/assignment.html`).

### Changed
- **Streamlined Audience Selection & Test Email Workflow on Program Messaging**:
  - **Audience Mode Switcher (`templates/programs/email_form.html`, `programs/forms.py`, `programs/views/programs.py`)**: Replaced the bottom test email input with a prominent audience type selection card at the top of the form, letting senders choose upfront between **Broadcast to Program** (enrolled contacts with program and subgroup filters) and **Send Test / Preview Email** (sending a single sample email exclusively to a specified test address).
  - **Parent Subgroup Targeting Clarification**: Updated recipient group descriptions and subgroup helper copy to clearly explain that selecting subgroup filters (Teams, Crews, SubTeams) restricts both students and their parents/guardians to those subgroups.
  - **Modernized Dispatch Bar & Confirmation Modal (`templates/programs/email_form.html`, `programs/static/js/email_send_confirm.js`)**: Updated the bottom dispatch action bar to dynamically display summary details and button labels for broadcast versus test sends, and updated the pre-send confirmation modal to clearly highlight test sends.
- **Unified and modernized Program Messaging with Subgroup Filtering**:
  - **Unified Messaging Workflow (`templates/programs/email_form.html`, `programs/views/programs.py`, `programs/forms.py`)**: Consolidated global program messaging (`/programs/messaging/`) and program-scoped messaging (`/programs/<pk>/email/`) into a single, cohesive interface with pre-selection support and role-based program access (Lead Mentors can select from all programs; Mentors only see readable active and upcoming programs).
  - **Granular Subgroup Targeting**: Added optional subgroup filters across **Teams** (e.g. FRC 3504, FTC 8911), **Crews / Projects** (e.g. Mechanical, Software, Business), and **SubTeams** (e.g. Chassis, Intake, Shooter). Broadcast messages can now target specific subgroups of students and parents or the entire program when unselected.
  - **Dynamic Subgroup UI & Live Program Filtering**: Client-side JavaScript dynamically updates available Crews and SubTeams when switching between programs in the dropdown and ensures CSP nonce compliance.
  - **Management Command Enhancements (`programs/management/commands/get_program_emails.py`)**: Added `--team-id`, `--crew-id`, and `--subteam-id` command-line flags to `get_program_emails` to filter email output for BCC generation.
- **Streamlined Portal Settings Permissions Matrix & Program-Grouped Crews/SubTeams**:
  - **3-Tier Permission Control (`templates/programs/settings.html`, `programs/permission_views.py`)**: Replaced the 8-column checkbox matrix with a streamlined 3-state segmented pill selector (`None: No Access`, `Read: View Only`, `R / W: Full Management`) per role (Mentor, Parent, Student), with Lead Mentor clearly marked with Full Access.
  - **Program-Grouped Crews & SubTeams (`templates/programs/settings.html`, `programs/permission_views.py`)**: Grouped Crews/Projects and SubTeams into program cards ordered by active season, with count indicators, editable names and color pickers with live color previews, and program-specific inline quick-add forms.
- **Modernized and streamlined Portal Settings and Program Settings interfaces**:
  - **Portal Settings Hub (`templates/programs/settings.html`)**: Replaced flat tab navigation with modern, categorized navigation pills (`Permissions`, `Agreements`, `Kiosk Sign-In`, `Teams`, `Crews`, `SubTeams`, `Sliding Scale`, `Imports`), added role header color badges (`Lead Mentor`, `Mentor`, `Parent`, `Student`) and clear toggle switches to the permissions matrix, modernized team, crew, and subteam rosters with live color preview chips, streamlined the batch data import center into a clean 3-column card grid with direct sample template downloads, and refreshed kiosk configurations and mentor agreement management.
  - **Program Settings & Creation (`templates/programs/form.html`)**: Structured program create and edit settings into 5 logical card sections (General Information, Schedule & Application Timeline, Eligibility & Fees, Feature Modules & Capabilities with interactive card switch toggles, and Required Documents to Sign), paired with helpful configuration guidance in the sidebar.
  - **Program Fees & Documents (`templates/programs/fee_select.html`, `fee_form.html`, `_disclosure_documents.html`, `program_document_form.html`)**: Streamlined the fee management list with fee count badges, modernized fee create/edit forms with clear applicability guidance, and refreshed disclosure document listings and upload forms.
  - **Sliding Scale Review Queue & Decision Detail (`templates/programs/sliding_scale_review_list.html`, `sliding_scale_review_detail.html`)**: Added top KPI summary metric cards (Pending Review, Active Discounts, Past Records), modernized applicant review details, encrypted document preview, and side-by-side Approve/Decline action cards.
- **Modernized and streamlined Program Operations & Safety pages**:
  - **Program Medical & Allergy Info (`templates/programs/medical_info.html`, `programs/views/programs.py`)**: Added top summary KPI metric tiles (Students with Notes, Allergy Alerts, Dietary Restrictions, Medical Notes), a print roster action button with print-friendly layout styles, confidential security callouts, and clean badge columns for allergies, dietary needs, and medical directives.
  - **Team/Crew Bulk Assignment (`templates/programs/assignment.html`, `programs/views/programs.py`)**: Added top KPI summary cards (Team, Crew/Project, and Subteam placement ratios), a 3-step segmented assignment form with live selection counter badges, an interactive filter toolbar with quick buttons (`All`, `Needs Team`, `Needs Crew`, `Needs Subteam`) and instant student name search, and a collapsible section for inactive students with clear-tag actions.
  - **Program Emergency Contacts (`templates/programs/emergency_contacts.html`, `programs/views/programs.py`)**: Streamlined the layout by removing statistical KPI summary cards to prioritize immediate access to student and guardian contact information during field trips, competitions, and emergencies; maintained one-click print roster support, direct click-to-call and click-to-email shortcuts, and relationship badge pills.
  - **Signed Student Documents (`templates/programs/student_documents.html`, `programs/views/programs.py`)**: Added summary metrics (Enrolled Students, Required Documents, Complete Submissions ratio), modernized submission status matrices with clear visual icons and document requirement tags, and print layout support.
  - **Schools Breakdown (`templates/programs/schools.html`, `programs/views/programs.py`)**: Added summary KPI cards (Total Active Students, Schools Represented) and clean school group cards with graduation year badges and profile shortcuts.
- **Modernized and streamlined Student & Adult Directory Hub**:
  - **Student Directory & Views (`templates/students/list.html`, `emergency_contacts.html`, `by_grade.html`, `by_school.html`, `photo_grid.html`, `programs/views/students.py`)**: Added top KPI summary cards (Total Students, Active Students, Alumni / Graduated, and Schools Represented), unified sub-navigation pills between directory views, added a consolidated `Manage ▾` dropdown for Lead Mentors (Merge Students, Convert to Alumni, School & District Directory), and modernized tables and mobile emergency contact cards with avatar thumbnails and direct communication links (`tel:`, `mailto:`).
  - **Student Profile Detail (`templates/students/detail.html`)**: Introduced a modern profile hero banner with photo avatars, pronouns, graduation year, school name, and quick contact shortcuts, alongside an organized 2-column layout dividing primary contacts, address, program enrollments, and documents from confidential medical notes, safety clearances, and identity details.
  - **Adult, Parent, Mentor, and Alumni Directory Hub (`templates/adults/list.html`, `detail.html`, `templates/parents/list.html`, `templates/mentors/list.html`, `templates/alumni/list.html`, `programs/views/adults.py`)**: Added top KPI summary cards across adult rosters (Total Adults, Parents, Active/Inactive Mentors, Background Clearances Needed, Alumni, and Email Subscriptions), integrated directory navigation tabs, and refreshed tables and profile views with clean status badges and communication shortcuts.
- **Modernized and streamlined Applicant Intake and Review Pipeline**:
  - **Applications Queue (`templates/applications/review/list.html`, `applications/views/review.py`)**: Added top KPI summary cards for the intake pipeline (Pending Review, Awaiting Signatures, Ready to Convert, and Converted this season), streamlined the search and filter toolbar with status and program selectors, converted the destructive stale cleanup button into a consolidated `Manage ▾` dropdown with a safe modal confirmation dialog, and polished the application tables with semantic status badges and responsive styling.
  - **Application Review Detail (`templates/applications/review/detail.html`)**: Introduced a 4-stage visual progress stepper (`Submitted` → `Approved` → `Signed Docs` → `Converted`) tailored to Student and Mentor applicant lifecycles, structured the overview hero banner with click-to-email links and key metadata, organized captured data with friendly thematic section titles (`Student Information`, `Robotics & Experience`, `Primary Parent / Guardian`, `Secondary Parent / Guardian`, `Mentor Information`), and unified application decision actions and communications email resend tools into a clean sidebar command card.
- **Condensed and modernized Dashboard Program Cards**:
  - **Mentor & Lead Mentor Program Cards (`templates/portal/dashboard.html`)**: Removed lengthy program descriptions from the dashboard view to reduce clutter and uneven card heights. Program cards are now arranged in a modern responsive 3-column grid with subtle status accent borders, clean date indicators, and streamlined full-width "View Roster & Details" action buttons.
  - **Student & Parent Program Card Polish (`templates/portal/dashboard.html`)**: Modernized student and parent active program cards with sleek rounded containers, compact date and status badges, integrated team/crew/subteam pills, streamlined balance owed badges, and high-density attendance and outreach metric summaries.
- **Modernized and streamlined Attendance and Outreach interfaces (Phase 3 UI Refresh)**:
  - **Attendance Master Entries (`templates/attendance/all_attendance.html`)**: Added summary KPI metric cards at the top (Total Sessions Logged, Total Logged Hours, and Open Sessions), streamlined the multi-column filter bar into a responsive toolbar card with preset selectors, combined CSV and Excel exports into a single `Export ▾` dropdown, and modernized the attendance log table and inline edit forms.
  - **Live Attendance & Stale Session Management (`templates/attendance/who_is_here.html`)**: Introduced live presence KPI cards (Currently Signed In breakdown by students/mentors/visitors, Stale Session compliance status, and Tracking Scope), polished the stale session resolution callout with quick default duration inputs, and added clear duration badges and streamlined sign-out actions.
  - **Outreach Events & Shift Management (`templates/outreach/event_list.html`, `templates/outreach/_event_card.html`)**: Refreshed student and mentor summary KPI tiles (Events Championed, Completed Hours, Pending Hours, and Upcoming/Past Event counts), modernized outreach event cards with clear status pills and Google Maps integration, and streamlined shift accordions with capacity progress bars, role indicators, and one-click signup workflows.
- **Modernized and streamlined Portal Dashboard across all roles (Phase 2 UI Refresh)**:
  - **Multi-Role View Switcher & CSP Security Fix**: Users with multiple roles (e.g. Lead Mentor + Parent, Mentor + Parent) now have an interactive role pill filter bar at the top of the dashboard, allowing them to switch smoothly between role-specific views or view all sections at once. Script execution is compliant with the portal's Content Security Policy (CSP) nonce requirement.
  - **Student Dashboard Enhancements**: Active student program cards now display assigned Team, Crew, and Subteam pills with contrast color badges, quick action links for Order Requests and Carpool Maps, and clean attendance and outreach metric indicators without nested box-in-box cards.
  - **Lead Mentor Command Center**: Added a high-signal overview for Lead Mentors featuring operational KPI cards (Active Programs, Active Students, Application Review Queue, and Order Requests) along with a quick actions shortcut bar.
  - **Parent Financial Overview**: Added a family total balance due summary with a direct "Pay Dues" action button for parents with active dues owed across their children.
  - **High-Density Metric Layout & Clean Card Hierarchy**: Streamlined Student and Parent dashboards by modernizing program stat blocks, highlighting upcoming outreach events with clear attendance/availability badges, and polishing badge showcase strips and alumni profile history.
- **Context-aware metric cards, group breakdown, and health alert callout on Program Detail**:
  - **Active Students Card Group Breakdown**: The Active Students summary card now displays the student count alongside a multi-dimensional group count subtitle (`A teams · B subteams · C projects`), accompanied by colored badge pills showing the student member counts across all assigned teams, subteams, and projects (crews).
  - **Health & Dietary Alert Callout**: Displayed as an actionable warning callout banner above the student roster for Lead Mentors and Mentors when students have medical, allergy, or dietary restrictions on file, with a quick link to the Medical Info page.
  - **Context-Aware Metric Card Priority**: Replaced static cards with an adaptive priority hierarchy for regular mentors (and Lead Mentors viewing programs without background check requirements): Pending Orders (`X Items Pending`) → Team/Subteam Placement (`X / Y Assigned`) → Today's Attendance (`X Present Today`) → Program Status (`Active` / `Upcoming`), adapting cleanly with fewer cards when features are inactive.
- **Streamlined and refreshed Program Detail and Parent Payments pages (Phase 1 UI Refresh)**:
  - **Program Detail Hub (`templates/programs/detail.html`)**: Consolidated scattered action buttons into structured dropdowns (`Manage Roster`, `Views`, and `Finances`), added top summary KPI metric cards (Active Students, Clearances/Safety, Program Status), embedded the "Add Existing Student" form into a clean collapsible section right in the student roster card, and organized active and inactive students into distinct, easily scannable sections.
  - **Parent Payments & Balances (`templates/parents/payments.html`)**: Replaced confusing multi-column balance tables and redundant helper text with a prominent family balance summary card, student-centric payment cards with integrated sliding-scale status and application/withdrawal flows, and simplified `Status / Balance` indicators.
  - **Program Balance Sheet (`templates/programs/balance_sheet.html`)**: Modernized the balance sheet view with KPI summary cards for Total Fees, Sliding Scale Discounts, Payments Received, and Current Balance, alongside a crisp transaction ledger table.
- **Streamlined and modernized Order Requests and Order Management pages**: Simplified the layout and reduced visual clutter across the Order Requests, Order Detail, and Order Archive views. Top actions are now consolidated into dedicated navigation pills and dropdowns for Export (CSV/Excel) and Management (Vendors/Shipping Companies). Added summary KPI tiles at the top of the requests page, streamlined the requests table down to 5 high-signal columns, introduced a visual 4-stage lifecycle progress stepper on order detail pages, and made adding pool items into orders collapsible.
- **Order items now use student Team, Crew, and Subteam labels**: Replaced the separate item tags with direct selections for existing student teams, crews/projects, and subteams. When requesting an item, students and mentors can specify which team, crew, or subteam needs the item, and these labels appear as colored badges on the order list, order detail, and order archive pages, as well as in CSV and Excel exports.

## 2026-09-07

### Added
- **Students can now follow their order requests**: A student can open any grouped order their items went into and see its status (Ready to Place, Ordered, Shipped) plus the shipping details — tracking number, delivery estimate, and so on — without being able to change anything themselves. Lead Mentors control who can see or touch the Order Requests pages from Portal Settings → Permissions: the new **"Orders" rows** have independent switches for students and mentors — **See requested orders**, **Place item request**, **Place new orders**, and **Add shipping** — so each team can tune exactly who can view, request, group orders, or record tracking without code changes. Parents and alumni don't see orders at all.
- **Orders and requests are now grouped by vendor**: The Requests list lines up the items that belong together — by the vendor they're meant to come from — so a mentor can see at a glance which parts share a supplier and group them into one purchase. The "Orders Ready to Place" section works the same way. Items or orders with no vendor sit under "No vendor specified" at the bottom.
- **The "Order Requests" link now shows up for students**: The student menu already had the link, but it only appeared when a program had its "Orders" feature turned on — and the sample/dev data never enabled it, so ordering looked unreachable to students. The dev seed now registers the "Orders" feature and turns it on for the current flagship program ("Girls of Steel FRC"), so a freshly-seeded student sees **Order Requests** in their menu. For any existing program, Lead Mentors can enable it from Portal Settings → Features.
- **Request an Item now lets you pick a vendor**: When a student or mentor puts in an item request, they can tag it with the vendor they'd like it from (chosen from the shared vendor list, or "Not listed" to type one). The request list, order pages, and exports all show that vendor, so the mentor grouping orders can see at a glance where a part is meant to come from. The vendor name/website are saved with the request, so it survives even if the vendor is later renamed or removed from the list.
- **Order requests and orders now track status and shipping**: Each requested item shows a status as it moves along — **Pending** while it's a new request in the Requests list, **Ready to order** once it's been grouped into an order waiting to be placed, and **Ordered**/**Shipped** once that order has gone out the door. Orders themselves now have a three-stage status (**Ready to Place** → **Ordered** → **Shipped**), and once an order is placed you can record its shipping details — company, tracking number, shipped-on date, and estimated delivery — right on the order's page. The archive lists every placed order (ordered or shipped) with its status and tracking number at a glance, the detail page shows one badge per line item, and the CSV/Excel exports carry each item's status too.
- **Shipping companies are now a managed list**: Lead Mentors can manage a shared list of shipping companies (from under the "Shipping Companies" link on the Order Requests pages), and each company can carry a tracking link template. When a tracking number is entered on an order that came from one of these companies, the number automatically becomes a clickable link that opens that company's tracking page — no more copying the number into a web search.
- **Order items can be tagged with a label**: The team's "badges" are now reusable **item labels** managed from the "Item Labels" link on the Order Requests pages (e.g. Drivetrain, Electrical, Marketing). Students and mentors can tag each request with a label, and the requests list, order pages, and exports show the label as a colored pill, so mentors can quickly tell which subsystem or team an item belongs to.
- **Orders can now include shipping costs and tax in their total**: When placing an order, mentors and Lead Mentors can record estimated **shipping cost** and **tax**, and the order's total then reflects the authentic amount (items + shipping + tax) instead of just the parts. Existing orders without these figures are unaffected.

### Changed
- **Orders are now grouped: requests and orders are separate**: Students and mentors request the items they want (a part number, a link, how many, an estimated price), and those requests pile up in an "Requests" list. A mentor or Lead Mentor then groups the requests they're going to place at the same time — with the same vendor — into a single **Order**. Orders track the vendor, a running total, and which items are in them, and any item can be moved in or out until the order is finalized. This replaces the old one-row-per-item "orders" page, so budgeting is now done per line item (exported with which order each item went into, which vendor, and who requested it). Deleting a grouped order returns its items to the Requests list instead of throwing them away. Students and mentors can edit their own requests while they're still ungrouped, but only mentors and Lead Mentors create and manage the grouped orders.
- **Orders stay on the active list until they're received**: Placing an order (Ordered) or recording that it shipped (Shipped) no longer moves it to the archive. Orders now follow a four-stage lifecycle — **Ready to Place → Ordered → Shipped → Received** — and move to the archive only once a mentor marks them **Received**. If a received order was moved up by mistake, a Lead Mentor can still move it back to pending, which returns it to the active list. Shipping details (carrier, tracking number, delivery estimate) can still be recorded while an order is Ordered or Shipped.
- **Shipping details on the order page line up properly**: The carrier, tracking, shipped-date, delivery-estimate, and Save button fields are now aligned on the same row instead of looking staggered.

## 2026-09-06

### Fixed
- **Signing in no longer fails with a server error when two accounts have the same verified email**: If a student or parent's login email was also registered (verified) on an older, unlinked account, trying to sign in could crash the code-entry (OTP) page with a "duplicate key" database error instead of letting them in. When a profile is matched at sign-in, the portal now reuses the existing verified email on the correct account rather than trying to create a second one, so affected users can sign in again (contact a Lead Mentor if this happened to you and you run into a stale login).
- **Signing in with either of a person's emails works even if they have two user accounts**: A person could end up with a separate user account for their personal email and their Andrew email. Signing in with one while the other was already registered could crash with the same "duplicate key" error. Both emails now land on the single account that's linked to their student/parent profile, no matter which email they use to sign in. (If you still have an older duplicate account, a Lead Mentor can clean it up — run `python manage.py find_disconnected_accounts` to find any.)

### Added
- **New `merge_user_accounts` command**: Lead Mentors can now run `python manage.py merge_user_accounts --source <pk> --target <pk>` to fold a duplicate login account into the surviving one when one person has two accounts (one for their personal email, one for their Andrew email). It moves any attached email addresses (keeping exactly one primary), groups and permissions, re-points every reference (orders, badges, audit history, etc.), backfills empty name fields, and removes the duplicate account. Read-only by default; add `--execute` to actually apply it.
- **Vendor management for Order Requests**: Lead Mentors can now manage a shared, org-wide list of vendors (name, website, contact email/phone, notes) from under the "Vendors" link on the Order Requests pages. Order forms now include an optional "vendor" dropdown, so requesters can tag their request with a known vendor instead of (or in addition to) typing a link. If the right vendor isn't listed, students and mentors can pick "Not listed — I'll specify below" and type the vendor's name and website themselves. Orders always keep a snapshot of the vendor's name and website (even if the vendor record is later renamed or deleted), and the CSV/Excel exports now include Vendor and Vendor Website columns.

### Changed
- **Login screen cleanup**: The email sign-in page and the "login code" step now share a single page design, so the instructions and help text never drift out of date. (The mentor hint on the code step now correctly reads *@andrew.cmu.edu* again.) No user-visible change beyond that.
- **Internal account-maintenance cleanup**: Repeated login/account-linking code was consolidated — the "are you a mentor or lead mentor?" check, transferring a sign-in account between merged records, and keeping a student/parent's name and active status in sync on their login account now all live in a single shared helper instead of several copies.
- **The touchscreen sign-out station is now more compact**: The station content is narrower and the student picker buttons are smaller, so on a tablet the page no longer stretches edge-to-edge. This gives some breathing room to scroll without accidentally tapping a neighboring student or part of the signature area.

## 2026-09-05

### Added
- **Account link changes are now audited**: Whenever a student or adult's linked login account is set, removed, or switched to a different account, the change is recorded in the audit log (including which user made the change when it happened through the portal).
- **New `find_disconnected_accounts` command**: Lead Mentors can now run `python manage.py find_disconnected_accounts` to see any login accounts that are no longer linked to a student or adult profile (the aftermath of the bug below), plus students/adults whose profile lost its account. It finds clear-cut matches by email or name and shows them as proposed re-links. Run it with `--fix` to re-link only the unambiguous, previously-empty links — it never overwrites a working link or reassigns an account that already belongs to someone.

### Changed
- **Digital sign-out attendance now assumes students are absent until marked present**: Previously, any student without an explicit absent/present mark was treated as "present" on the tablet sign-out station, so a fresh day showed every student as already present with nothing to check in. Now students on the "Who's Here Today?" list are absent by default and only appear on the tablet as sign-out options once a mentor marks them present. Marking present/absent still happens from the program page's "Who's Here Today?" card. (This does not affect the Attendance Hours or Printable Sign-out Sheet features.)

### Fixed
- **Editing a student no longer unlinks their login account**: When a Lead Mentor (or the portal superuser) edited a student through the Edit Student page, the "sign-in account" field was hidden on the page but still cleared the student's linked login — so the student ended up unable to sign in. The portal form no longer carries that hidden field at all, and the Django admin remains the place to manage the account link.
- **Unlinked students no longer crash outreach pages**: A student account whose login link is broken or missing could crash the outreach permission checks (a 500 on the program's outreach page). Those checks now treat a missing profile safely.
- **Outreach check-in no longer 500s on an empty student selection**: Submitting the check-in/check-out or "walk-up" form without picking a student returned a server error; it now shows a friendly "please select a student" message instead.
- **Editing a sliding scale's effective dates no longer wipes them out**: The Review/Approve page could overwrite an existing sliding scale's effective start date and expiration with blank/today values when a Lead Mentor approved or edited it, so a scale that was supposed to expire (so a family could reapply) silently stayed active with no expiration. The review page now only works on pending applications, keeps the existing dates when the date fields are left blank, and shows the current dates on the form so you can see what you're changing.
- **Editing an older application no longer duplicates the student's information**: Applications started before the wizard's step-data keys were renamed could end up with two "Student information" sections after a Lead Mentor used the "Edit captured data" page — the form saved under the new key name while the old key stayed behind, and converting the application could use the wrong (mostly empty) copy. Old keys are now merged into the current names automatically whenever the application is viewed, edited, or converted, with the most complete copy kept and the duplicate removed.

## 2026-09-04

### Added
- **Order Requests**: Students and mentors can now place requests for parts, tools, and supplies right from the portal (item, quantity, estimated unit price, link, and notes) under the new "Order Requests" pages, instead of using a separate Google Form. Every program controls whether its students can use it via the new "Order Requests" program feature; mentors and Lead Mentors always have access. The pending list is org-wide and grouped by program with an estimated program total. Students/mentors can edit their own pending requests (never delete), Lead Mentors can edit anything, mark items as ordered (moving them to an archive kept for budget purposes), reopen archived items, delete requests, and export the pending or archived list as CSV or Excel. An "Order Requests" button appears on the program detail page and in the navigation for mentors/Lead Mentors.

## 2026-09-03

### Added
- **No-fees warning on program pages for Lead Mentors**: When a program doesn't have any fees attached yet, Lead Mentors now see a warning banner on the program page reminding them to add fees, since programs cost money for parents. The warning is only visible to Lead Mentors (not students, parents, or mentors).

### Changed
- **Fee applicability is now set right on the fee form**: Adding or editing a fee now includes a "which students does this fee apply to?" selector on the same page (a move students between Available and Applying lists), instead of requiring a separate applicability step. This makes setup and editing easier and means parents are only emailed about a new fee for the students it actually applies to. After saving, you're returned to the fee list with a confirmation message.

### Fixed
- **Editing a student returns you to where you came from**: After saving changes on the Edit Student page, you're now taken back to the All Students screen or the Program screen you were viewing before, instead of always landing back on the student's profile page. (Redirect URLs continue to be validated so malicious or external links are never followed.)
- **Form field labels no longer disappear when a submission has an error**: If you submitted a form with a missing or invalid required field (for example, leaving the fee's name or amount blank), the offending field's label and error message could vanish, making it hard to tell what went wrong. Labels and inline error messages now stay visible so you can correct the field.

## 2026-09-03

### Fixed
- **Historical sliding scales apply properly to past programs and balances**: When viewing past programs or historical balance sheets, sliding scales active during the program's timeframe now correctly discount applicable program fees even if the sliding scale has an expiration date in the past.

## 2026-09-02

### Added
- **Active Sliding Scales & School-Year Grouped Past Scales**: The sliding scale applications page now separates active sliding scales from past/historical ones. Current active discounts are sorted by most recent date, showing effective date ranges and creator/reviewer details. Expired or past sliding scales are grouped by school year under an accordion.
- **Effective date ranges on sliding scale tables**: Sliding scale tables now display effective dates (e.g., "Jan 1, 2026 – Jun 30, 2026", "From Sep 1, 2026", or "No expiration") to easily distinguish multiple time periods for a student.
- **Creator attribution for manual sliding scales**: When a mentor or lead manually creates a sliding scale, their account is recorded as the reviewer/creator and shown in the review list.
- **Day-of-week filter for attendance hours chart**: The Attendance Hours Chart now includes checkboxes to filter student hours by specific days of the week (e.g., only Tuesdays, or only Monday through Friday).
- **Participated badge and priority sorting for past outreach events**: On the Outreach Events page, past events that a student participated in are now sorted to the top of the past events list/accordion, and each past event they participated in features a distinct "Participated" badge so students can easily find and review their event history.

### Changed
- **CI test suite and workflow speedups**: Accelerated automated test runs in CI by configuring Django to use `MD5PasswordHasher` during testing (substantially speeding up user creation and authentication in tests), running PostgreSQL with in-memory `tmpfs` and non-durable write flags (`fsync=off`, `synchronous_commit=off`, `full_page_writes=off`), removing redundant migration runs in CI, and using `uv` for fast dependency installation.

## 2026-09-01

### Added
- **Option to include students with no logged hours on attendance hours chart**: Mentors viewing the Attendance Hours Chart can now check "Include students with no logged hours" to show all actively enrolled students on the graph and table even if they haven't logged any hours yet (displaying with 0 hours).
- **Student Merge Feature**: Lead Mentors can now merge duplicate student records from the "Merge Students" page (`student_merge`, accessible via a "Merge Students" button on the All Students page). The merge preserves the surviving student's records and copies over all missing profile, demographic, contact, and medical information, while transferring all parent relationships (and primary/secondary contact assignments), program enrollments (and team/crew/subteam assignments), fee assignments, payments, sliding scale applications, signed documents, background checks, RFID cards, attendance sessions/events, daily presence records, digital signouts, applications, outreach signups, and earned badges.

### Changed
- **Clickable program titles on mentor dashboard**: Program titles for current and upcoming programs on the mentor dashboard now link directly to the program roster and details page, matching the behavior of the "View Roster & Details" button.
- **Sorted students by display name on team/crew/subteam assignment page**: On the Assign teams/crews/subteams page (`/programs/<id>/assignment/`), active and inactive students are now sorted alphabetically by their display/full names (preferred or legal first name, then last name) instead of database ID order.
- **Comprehensive data preservation when merging parent records**: When merging duplicate parent entries, all missing profile data (including pronouns, notes, emergency contacts, college/career details, mentor credentials, and photo) and associated records (clearances, agreements, attendance, sliding scale applications, and RFID cards) are now seamlessly transferred from the merged parent into the kept parent record so no valuable information is lost.

### Fixed
- **Flaky check-in test due to midnight rollover**: In `outreach/tests/test_checkin.py`, the upcoming and past shifts created dynamically in `setUp` could roll over midnight depending on the execution time of day, causing shifts to be treated as ended and failing `test_champion_can_check_early_setup_before_shift`. Test shift setup now uses fixed dates and times.
- **Student/Adult/Mentor edit pages no longer crash with an error** ("'Script' object has no attribute 'decode'"): The form pages for editing a student, adult, or mentor pulled the JavaScript file from the form's media in a way that broke with a recent Django change, causing the page to error out instead of loading. The script path is now extracted cleanly so the page renders as before.

## 2026-08-31

### Fixed
- **The hours calendar no longer shows the wrong month in the first hours of a new month**: The attendance hours page (both the per-student calendar and the program hours chart) decided which month and "today" to show using UTC time instead of the Portal's local timezone. In the first few hours after midnight UTC, a visitor could see a calendar for a month that hadn't started yet locally (and a "today" highlight on the wrong day). It now uses local time for the month, year, and today's-day highlighting.

### Added
- **See allergy and medical info for a whole program in one place**: A new "Medical Info" page under each program lists active students who have any allergy, dietary, or medical notes on file, next to their info. Students with no info on file are left off the list. Mentors and Lead Mentors can reach it from the program menu in the navbar (it follows the Health & Medical permission setting).

### Changed
- **Removed the redundant "Overview" item from the program menu**: The current-program dropdown on the navbar no longer shows a separate "Overview" link, since the program's name already links back to the same overview page.
- **Correct attendance times right on the check-in page**: If someone forgets to check in (or a wrong time gets recorded), whoever is running the event can tap the pencil next to a student on the Check-in page and set or clear the recorded check-in/check-out times — no Django admin needed. Mentors and Lead Mentors can always fix times; a student champion can too while their normal check-in access is still open (until everyone's stamped or 4 hours after the shift ends). A check-out can't be saved without a check-in, and a check-out won't be accepted before the check-in.
- **More filters on the "All Program Entries" attendance page**: Besides the existing program filter, you can now filter sessions by:
  - **Type** — only students, only mentors, or only visitors.
  - **Status** — only open sessions, only closed sessions, or both.
  - **Date range** — a quick pick for Today, Yesterday, Past Week, or Past Month, or a custom From/To date range.
- **Export the attendance list to a file**: The "All Program Entries" page now has "Export CSV" and "Export Excel" buttons that download the currently filtered/sorted list — handy for further analysis in a spreadsheet.

## 2026-08-30

### Added
- **Per-shift check-in/out page**: A phone-first station at `/programs/<id>/outreach/shifts/<shift_pk>/check-in/` lets mentors and a shift's champion record who actually showed up. Each signup has `checked_in_at` and `checked_out_at` timestamps; hours are credited based on the actual window between them, not the full scheduled shift, so a student who shows up late or leaves early is credited only for attended time. Champions can operate the check-in page until every signup is stamped or until 4 hours after the shift ends, whichever comes first; mentors can always revise. Walk-up students can be added on the spot (they're created as Helpers and bypass the normal helper capacity limit). Bulk "Everyone's here" and "Shift's over" buttons stamp all remaining students in one tap. Past shifts render the roster as read-only for champions.
- **"Unconfirmed" column in the Student Stats modal**: Mentors can now see which students have signed up for past shifts but haven't had their attendance recorded yet, so they know who still needs attention before those hours move from Pending to Completed.
- **Unconfirmed count surfaced on the student card**: A small hint line appears next to Pending Hours when there are past signups without recorded attendance.

### Changed
- **Shift cards are now collapsed by default**: Instead of listing every shift's full roster inline, each event card now shows a compact "N shifts available" summary with the date/time for the first three shifts; tapping it expands the full roster. Past events also use this collapsed pattern, so long event lists stay scannable.
- **Long event descriptions are tappable**: When an event description is longer than 20 words, it's truncated to 20 words and becomes a link that opens the full text in a modal. Short descriptions are rendered in full as before.
- **Location name is now a Google Maps link**: Tapping the venue name opens Google Maps, same as the existing map icon. A small clipboard button next to the address lets anyone copy the address to their clipboard with a brief "Copied" confirmation.
- **Students are view-only once a shift ends**: After a shift's scheduled end time, the signup/cancel buttons are hidden for students (including champions) and replaced with a "This shift has ended" note. Mentors and Lead Mentors keep full control of rosters and check-in data after the event.
- **Hours tracking uses actual attendance instead of scheduled shifts**: Completed hours are now the sum of `attended_hours` across finalized signups (both check-in and check-out recorded on a past shift). Pending hours are the scheduled hours of upcoming shifts plus any past shifts where attendance hasn't been recorded yet. This prevents banking hours for events that were signed up for but not actually attended.
- **The manage-signups modal shows a note on past shifts**: A short note reminds mentors that attendance is recorded at the event via the Check-in page, and that signed-up students without recorded attendance still count toward Pending hours until their attendance is recorded or they're removed.
- **The view-level roster is gated per-shift on past events**: Past shifts now show a muted note instead of signup/cancel forms in the event card. The manage-signups button remains visible to mentors and Lead Mentors on past shifts, but is hidden for student champions whose shift has ended.

## 2026-08-29

### Added
- **Digital sign-out for parents/guardians**: A new public sign-out page (`/signout/<id>/`) lets a parent on a tablet pick their student and draw their signature in a box (using the `signature_pad` JavaScript library) to digitally sign the student out. Like the existing kiosk pages, it's login-exempt and controlled by an admin-managed "Digital Sign-out Station" row that links a label to a program. Each submission is recorded with the student, the parent-entered name, the drawn signature image, and a timestamp, and is viewable in the Django admin (Attendance → Digital sign-outs). Program pages can link to the station's public URL so it's easy to reach.

### Changed
- **Signing out no longer re-prompts / shows "resend form data"**: The sign-out page now uses a redirect-after-submit flow, so pressing "Done" (or refreshing) returns to a clean form to sign out the next student without the browser nagging about resubmitting or creating a duplicate record. Only one student can be signed out at a time, and the same student can't be signed out twice in a day.
- **Signature canvas now aligns with your finger or stylus**: The drawing pad's internal resolution is matched to its on-screen size, so strokes no longer drift away from where you draw (no more "zoomed-in" line).
- **Already-signed-out students are dimmed on the station**: Students signed out today show a dimmed "Signed out" badge so parents can see who's already been picked up. Tapping a dimmed name reveals "…signed out. Click here to undo" and, after confirming, undoes (deletes) that sign-out so a mistaken check-out can be corrected.
- **The confirmation page's "Done" button is now a plain link**: It reliably takes you back to a fresh form to sign out the next student (no JavaScript or re-submission involved), and picking a different student now clears the previous one's "click here to undo" hint.
- **Signatures are previewed on the program's sign-out page**: The "Recent Sign-outs" table now shows a thumbnail of each drawn signature right below the parent's name instead of just a "View" link; clicking it opens the full-size image.
- **Undoing a sign-out from the tablet is more reliable**: Tapping an already-signed-out student's "Click here to undo" now sends the undo request directly (instead of submitting a hidden form), so mistaken check-outs can be corrected on more tablet browsers.
- **The station stays unlocked for 8 hours**: A mentor who arms the sign-out station keeps it open on the tablet for 8 hours (was 7 days), so it can't be left unlocked indefinitely.
- **Parents pick who's signing out from a dropdown**: On the tablet, after choosing a student, the parent selects their own name from a dropdown of that student's linked parent/guardian accounts, or types a name for anyone not on file. The chosen name is saved with the sign-out.
- **Mentors can mark who's here today**: The program's sign-out page now has a "Who's Here Today?" card where mentors can mark active students Present or Absent for the day (one record per student per day). Students marked absent are hidden from the tablet's picker, so they can't be signed out; unmarked students are treated as present.
- **One "Parent sign-outs" setting turns on both the printable sheet and the digital station**: The program feature previously named "Printable Sign-out Sheet" has been renamed "Parent sign-outs" and now also controls whether the "Digital Sign-out" button appears on the program page — enabling it shows both, disabling it hides both.

## 2026-08-28

### Added
- **Re-encrypt encrypted fields and files after a key rotation**: A new `python manage.py reencrypt_encrypted_data` command re-encrypts every encrypted model field (currently Student medical fields and `TaxForm.file` uploads) when `SECRET_KEY` or `FILE_ENCRYPTION_KEY` is rotated. Old keys can be supplied via `--old-file-key` / `OLD_FILE_ENCRYPTION_KEY` and `--old-secret-key` / `OLD_SECRET_KEY`, and a rotation can be pre-encrypted to a brand-new key with `--new-file-key` / `NEW_FILE_ENCRYPTION_KEY` before it becomes the configured value. The command also falls back to the converted Application source data for Student medical fields that no key can open, and `--dry-run` previews changes without writing.

### Changed
- **Database migrations moved to a Render pre-deploy step**: `python manage.py migrate` was removed from `build.sh` and moved into a new versioned `pre_deploy.sh` at the repo root. Migrations now run once after the build and before the new release goes live, so schema changes apply per deploy (not per build instance) and only once the new code is live. Point Render's Pre-Deploy Command at `./pre_deploy.sh`; `build.sh` now only installs dependencies, runs the deployment-mode check, and collects static files.
- **Deployment-mode system check moved to the Render build step**: The `python manage.py check --deploy` step was removed from GitHub Actions (where it can't pass, since CI has no production environment variables) and added to `build.sh`, where Render supplies the real production settings it's designed to validate. This clears a wall of false-alarm security warnings in PR checks while still catching genuine misconfigurations at deploy time.
- **Email backend no longer defaults to the console backend**: Django 6.1 added a system check that rejects development-only email backends in the default mailer, which broke `python manage.py check` in environments without SMTP credentials (like CI). The default mailer now uses the SMTP backend directly; local developers who want emails printed to the console can still set `EMAIL_BACKEND` explicitly.

### Changed
- **Web server now recycles workers to prevent memory exhaustion (deployment hardening)**: The Render "Start Command" moved from the dashboard into a versioned `start.sh` script at the repo root. The production server now recycles its worker every ~1000 requests (with jitter) instead of running one long-lived worker that never returns memory to the OS. This prevents slow memory buildup from eventually pushing the instance over its memory limit — which had caused a few server crashes. The server also logs one line per request so traffic can be correlated with resource usage. Point Render's Start Command at `./start.sh`.

### Fixed
- **Deploy warning when `OLD_SECRET_KEY` is not set**: `SECRET_KEY_FALLBACKS` no longer defaults to the insecure `django-insecure-...` development key, which triggered Django's `security.W021` warning on every deploy build. The fallback list is now empty unless `OLD_SECRET_KEY` is configured (as it should be when `SECRET_KEY` has been rotated).
- **Audit log admin no longer uses a deprecated Django API**: The `AuditLogAdmin.get_actions()` override now accepts the `action_location` argument, removing the `RemovedInDjango70Warning` that was failing the Audit Logs admin page and CSV export during CI.
- **Quieter test output**: Tests that deliberately trigger `/health` "unhealthy" responses now suppress the expected `Service Unavailable` error logs, and the test runner creates the `staticfiles/` directory when it's missing so WhiteNoise no longer complains about it on fresh CI checkouts.

## 2026-08-27

### Changed
- **Upgraded Django version**: Upgraded from Django 5.2 to Django 6.1
- **Email configuration now uses Django 6.1's `MAILERS` setting**: The legacy `EMAIL_*` settings were replaced with a single `MAILERS` dict, migrating the project off Django's deprecated email-backend settings (required for Django 6.1). Sender-account mailboxes (`EMAIL_SENDER_ACCOUNTS`) are now wired through their own mailer aliases, and the health check, notification sending, and bulk email pages use the new mailer API. Admins are now configured as a list of email strings as Django 6.1 requires.
- **Middleware updated to Django 6.1 style**: All five project middleware classes (login-required, apply rate limiting, timezone, mentor agreement, active program) were converted from the removed `MiddlewareMixin` pattern to modern `__call__`-based middleware.
- **Tests now fail on deprecated Django APIs**: The test runner escalates Django's "removed in the next version" deprecation warnings to test failures, so our code can't silently drift toward the next Django upgrade. The PostgreSQL connection also enables `CONNECTION_HEALTH_CHECKS` (pairs with the existing `CONN_MAX_AGE` pool), and the local SQLite database no longer overrides the primary-key type, keeping generated migrations consistent with production.

### Fixed
- **Tests updated for the email-setting migration**: Test-only overrides of the legacy `EMAIL_BACKEND` setting were removed, and the async middleware tests now invoke the new-style middleware the way Django's request handler does.

## 2026-08-26

### Added
- **Consistent Name Fields & Display Name Property**: Both Student and Adult models now use the same field names: `legal_first_name`, `preferred_first_name`, and `last_name`. Previously, `first_name` meant "preferred" on Student but "legal" on Adult — the same field name had different meanings on each model. A new `display_name` property on both models automatically shows the preferred first name (falling back to legal) plus last name, replacing the manual `first_name|default:legal_first_name` fallback chains scattered across ~30 template files.
- **Mentor Team Assignments (with toggle)**: Mentors can now be granted access to assign Teams/Crews/SubTeams to students from the “Assign Teams/Crews” page. Access is controlled by a new Portal Settings → Permissions toggle “Programs - Team Assignments” (Mentor Read/Write). When enabled, mentors can bulk-assign or clear teams/crews/subteams for active students; the inline Active toggle remains Lead Mentor-only. Past/inactive programs stay hidden — mentors are blocked from opening or editing them, even with the toggle on. Lead Mentors always have access. The “Assign Teams/Crews” button on the program page now respects the same toggle.
- **Badge Permissions Split into Two Toggles**: Portal Settings → Permissions now has “Badges - Award” and “Badges - Create / Manage” so mentor access can be granted separately. “Award” controls awarding a badge to a student from the badge detail page; “Create / Manage” controls creating, editing, deleting badges and revoking an awarded badge. Both are off by default for Mentors; Lead Mentors always have access. The toggles are created automatically the first time a Lead Mentor visits Portal Settings.

### Changed
- **Badge Pages Now Respect Permissions**: Creating/editing/deleting badges, awarding a badge, and revoking a badge are now gated by the new toggles (previously award was hard-coded to any Mentor, and create/edit/delete/revoke was hard-coded to LeadMentor only). In-page buttons (“Add Badge”, “Edit”, “Delete”, “Award”, “Revoke”) hide when the mentor lacks the relevant permission.
- **Badge Navigation Now Permission-Gated**: The “Badges” link in the program dropdown (when the current program has the Badges feature) now hides for mentors who have neither “Badges - Award” nor “Badges - Create / Manage” enabled. Students’ “Badges/My Badges” links are unchanged.

### Fixed
- **Attendance Hours Chart**: Fixed an issue where the attendance hours chart was not displaying correctly.
- **Badge Count in Navigation Bar**: The Badges link in the navigation bar now shows a count of how many badges the student (or a parent's child) has earned. The count appears as a small badge indicator next to the link in the main nav, account dropdown, and mobile menu.
- **Broader Badge Visibility**: The Badges navigation link now appears whenever the student has earned badges in any program, not just when the current program has the badges feature enabled. This means students who earned badges in a past program can still access them from the navbar.
- **Page footer and hamburger menu**: Fixed footer alignment issues and the navbar not collapsing sometimes when it was too long to be visible.

## 2026-08-25

### Added
- **Attendance Hours Chart**: A new mentor-facing page (`/attendance/hours-chart/`) that shows a bar chart of total hours per student for a selected program, with configurable average-hours/week reference lines (default: 3, 6, 9 hrs/wk). Mentors can filter by date range, add/remove/customize average lines (value and color), and download the chart as a PNG image. Accessible from the Attendance dropdown in the navigation bar.
- **Badge Count in Navigation Bar**: The Badges link in the navigation bar now shows a count of how many badges the student (or a parent's child) has earned. The count appears as a small badge indicator next to the link in the main nav, account dropdown, and mobile menu.
- **Broader Badge Visibility**: The Badges navigation link now appears whenever the student has earned badges in any program, not just when the current program has the badges feature enabled. This means students who earned badges in a past program can still access them from the navbar.
- **New Navigation Links for Previously Hidden Pages**: Three pages existed in the portal with no way to reach them by clicking anything — "Create New Program", the bulk Import Dashboard (CSV/XLSX imports for students, parents, mentors, schools, relationships, and attendance), and the "All Student Photos" grid. Lead Mentors can now reach all three from the navigation bar (New Program and Import Dashboard under Admin, All Student Photos under Students).
- **Easier Navigation for Students and Parents**: "Dashboard" is now a top-level navigation link for Students and Parents, so their main hub (hours, balances, outreach highlights, badges, carpool map) is one click away instead of only reachable from the account menu. Students now also have a "Carpool Map" link next to My Hours/Outreach/Badges (previously only reachable via a button on the Dashboard). Parents can now see "Outreach" and "Carpool Map" in their program dropdown as well, matching the access they already had and the info already shown on their Dashboard.

### Changed
- **Faster Pages**: The Students, Parents, and Mentors lists and the Student, Parent, and photo grid pages now issue noticeably fewer database queries per page load, so they render faster on large rosters. The navigation bar also resolves program features (like the Badges and Outreach links) once per page instead of repeatedly. One small side effect: the "My Badges" account-menu link is now shown based on the user's role — students see it as before, and everyone sees it when the current program has the badges feature enabled.
- **Reorganized Navigation Bar**: The navigation bar had grown a long, flat list of links, so it's now grouped into clearer menus. For Mentors and Lead Mentors, the current program's links (Overview, Students, Outreach, Badges, Emergency Contacts, Dues Owed, Email Program) are now combined into a single dropdown named after the program instead of sitting side-by-side. The Lead Mentor "Admin" menu, which had grown to about 15 items, is now split into four focused menus: Students, Adults, Applications, and Admin (Messaging/Settings/Audit Logs). The Attendance menu also gained a "Visitor Management" shortcut and clearer grouping, and the redundant "All Programs" link (a duplicate of the existing "Programs" link) was removed.
- **"Carpool Map" is now its own navigation menu**: Instead of a single link tied to whichever program happened to be in view, "Carpool Map" is now a standalone top-level dropdown for Students and Parents, listing each of their currently-active (not past, not future) programs as a menu item, so it's clearer at a glance and works the same way for both roles.
- **"Applications" menu now only has application reviews**: The Lead Mentor "Applications" dropdown previously mixed real application-review pages (Program Applications, Sliding Scale Applications) with two data-management tools (Manage Guest Forms, Manage Andrew IDs) that didn't fit the "Applications" theme. Those two tools now live in a new "Manage Data" menu, so "Applications" only contains actual application reviews.

### Fixed
- **Badges Link No Longer Duplicated for Students**: Students whose current program had the Badges feature enabled previously saw the "Badges" link appear twice in the navigation bar. It now appears once.
- **Badges/Outreach Links Now Show Correctly for Auto-Selected Programs**: When a Student, Parent, Mentor, or Alumni only had one program (so it was automatically selected rather than chosen from a program-specific page), the navigation bar could incorrectly hide the Badges and Outreach links even when those features were enabled for that program. This is now fixed.
- **Carpool Map Link No Longer Lists Every Program**: The Student navigation bar previously listed a "Carpool Map" link for every program the student had ever been enrolled in, including past and future ones. It now only appears for the program currently in view, matching how the Parent version already behaves.

## 2026-08-24

### Added
- **Badges Feature Toggle**: Added a new `badges` Program Feature that can be enabled per-program. When enabled, students in that program see a "Badges" link in the navigation and a "Badges earned" section on their dashboard. Students and parents can also access "My Badges" from the account dropdown. Badges are global — earned badges follow students across programs — but the navigation and dashboard sections only appear for programs with the feature enabled. Lead Mentors can toggle the badges feature from the program edit page.

### Fixed
- **No More Fee Emails for Inactive Students**: When a new fee is added to a program, parents of students who have graduated or whose enrollment has been deactivated no longer receive the "New Fee Added" email. Only families of active students are notified.
- **Phone Numbers with a Leading "1" Now Accepted**: The guest forms (and other phone fields) previously rejected numbers entered with a leading country code, like "+1 412 555 1234" or "1-412-555-1234", even though the number itself was correct. These now work; only genuinely wrong digit counts are rejected.

### Changed
- **One Guest Form Type**: Guest permission forms no longer have to be set up separately as "student" or "adult" forms — there is now just one kind of form. When filling one out, the guest simply picks whether they are submitting as a student or an adult, and that choice is shown on the submission when staff review it.
- **Optimized Sliding Scale Performance**: Improved the database speed when looking up active sliding scale discounts and reviewing pending applications. Added a new composite index (`slidingscale_active_lookup_idx`) that speeds up the calculations for student balances and ensures the sliding scale review queue loads quickly, even with many records on file.

## 2026-08-22

### Added
- **Inline Editing on Andrew IDs Page**: On the Andrew ID management page, each name in the "Currently Assigned" list is now a link that expands an edit form right in the table row, so you can update the expiration date or sponsor without searching for the person first.
- **Confirm Before Sending Bulk Emails**: The "Send Email" buttons on all email pages (program messaging, applicant messaging, and balance-sheet emails) now open a confirmation pop-up first. It recaps exactly who the message will go to (students, parents/guardians, mentors, or a test send to yourself), which outgoing address it will come from, and the subject line, and shows a preview of the message. The "Confirm & Send" button stays disabled until you also tick a box confirming the message is written on behalf of Girls of Steel Robotics.
- **Mentor Access to Upcoming Programs**: Mentors can now see and open upcoming (future) programs from the Programs page and their dashboard, with the same access they have for currently running programs. This lets mentors review rosters before a program starts. Past and inactive programs remain hidden.
- **Mentors Can Send Program Emails**: Mentors can now send emails to a program's students, parents, and mentors — for current and upcoming programs alike. A "Send Email" button now appears on the program page and an "Email Program" link appears in the navigation bar for mentors.
- **Programs Link in Mentor Navigation**: Mentors now have a "Programs" item in the top navigation bar, so they can always get back to the program list. The list shows all active programs: past programs are listed with their dates but shown as plain text (not clickable), while current and upcoming programs open as before.
- **Current/Upcoming Badges on Mentor Dashboard**: Program cards on the mentor dashboard now show a "Current" or "Upcoming" badge so it's easy to tell which programs are running now versus starting later.
- **Mentor Support Signups for Outreach Events**: Mentors can now volunteer to support outreach event shifts. A "Sign up to Support (Mentor)" button appears on each shift card for mentors, and mentor names are visible to everyone on the event cards. Unlike student signups, there is no limit on the number of mentors who can support a shift, and mentors can cancel their own signups at any time.
- **Outreach Signups on Mentor Dashboard**: The mentor dashboard now has a "My Outreach Signups" section listing the upcoming outreach shifts each mentor volunteered to support, with quick links to view the events or cancel a signup.

### Fixed
- **"Add Another Shift" Button on Outreach Event Form**: Fixed the "Add Another Shift" button on the outreach event create/edit form not responding when clicked. The issue was a missing security nonce on the button's script, the same class of issue previously fixed for the outreach Sign-ups button and Visitor Management tool.

## 2026-08-21

### Added
- **Manual Outreach Signup Management**: Mentors and Lead Mentors can now manually add or remove students as champions or helpers for an outreach event. A new "Sign-ups" button on each event card opens a modal with a dual-list interface, making it easy to manage large groups of students while respecting event capacity limits and role exclusivity.

### Fixed
- **Outreach Sign-ups Button**: Fixed the "Sign-ups" button on outreach event cards not responding when clicked. The issue was due to the JavaScript being placed in an incorrect template block and missing security nonces.
- **Visitor Management Fixes**: Corrected template block names and added security nonces to the Visitor Management tool to ensure consistent behavior across all portal features.

### Changed
- **Outreach Events Now Support Multiple Shifts**: Instead of a single start/end date and time, an outreach event can now have one or more "shifts" (e.g. a morning shift and an afternoon shift for an all-day event). The event's overall start and end are automatically determined by the earliest and latest shifts. Existing events were automatically converted so their original start/end became their first shift. Students now sign up as a champion or helper for a specific shift (rather than the whole event), and each shift has its own champion/helper capacity.
- **Refreshed Outreach Info on Dashboards**: The student dashboard now shows a quick summary of career outreach stats (events championed and hours completed) with a link to the Outreach page for more details, instead of a duplicate list of upcoming events. The parent dashboard now shows the outreach events their student is already signed up for, plus up to two upcoming events they haven't signed up for yet, to make it easier to encourage their student to join.
- **Smart Sorting for Adults**: All adult list views (Parents, Mentors, Alumni, and All Adults) now sort by first name then last name, and prioritize preferred first names over legal names. This same smart sorting is also used in the parent merge tool and student profile dropdowns to keep names consistent across the portal.
- **Improved RFID Management Search**: Searching for mentors on the RFID management page now includes preferred names, making it easier to find and assign cards to mentors who go by a different name.
- **Consistent Adult Redirections**: Saving or canceling an adult, parent, or mentor record now correctly redirects you back to your starting page (e.g., "All Adults" or "Mentors") instead of jumping to a default role page.

## 2026-08-20

### Added
- **Outreach Events and Student Signups**: A new community outreach system where students can sign up to lead ("champions") or help at community events. Students and mentors can create events, while champions and mentors can edit them. Mentors can also delete events. Signups include capacity limits for both champions and helpers, and students can easily cancel their signups with a confirmation prompt. The Outreach page is accessible from the program-scoped navigation bar.
- **Program-Scoped Outreach**: Outreach events are now tied to specific programs. Mentors can enable or disable the outreach feature per program from the Program Settings, ensuring that programs like summer camps or FLL teams can stay focused while older programs can manage their outreach efforts.
- **Outreach Dashboard Integration**: Upcoming outreach events and sign-up status are now displayed on both Student and Parent dashboards when the outreach feature is enabled for a program.
- **Outreach Map Integration**: Outreach events now display their location address and include a link to view the location on Google Maps.

### Changed
- **Improved Outreach List**: The outreach event list now separates events the student is signed up for ("My Events") from others. Past events are now automatically collapsed into an "Archive" section at the bottom of the page. Outreach events are now consistently sorted by start date and time.
- **Event Card Enhancements**: Outreach event cards now display the names of students signed up as champions and helpers.
- **Nav Bar Cleanup**: The Outreach link is now hidden for users with only the Parent role, as they can access outreach info via their dashboard.
- **Merge Parents screen is easier to read**: Parent names on the Merge Parents page are now sorted alphabetically by first name, and each name shows the parent's ID number (e.g. "Jane Doe (42)") so you can tell duplicate records apart.
- **More missing info is filled in when merging parents**: When merging two parent records, fields that only exist on the record being merged are now copied to the kept record — including preferred first name and emergency contact name/phone. Phone type and state are also copied when the kept parent has no phone number or address of their own (previously these looked "filled in" with defaults like "cell" and "PA" and blocked copying).
- **Background checks are now view-only for everyone except Lead Mentors/Admins**: Parents, mentors, students, and alumni could previously edit their own (or their child's) background-check/clearance records through their profile pages. These are now read-only for everyone except Lead Mentors and admins, who are the only ones allowed to update them.
- **Students can now see their background-check status at a glance**: On the student profile, if the student needs PA clearances, all three checks (PA State Police, PA Child Abuse, FBI) are shown with a Valid/Missing badge and expiration date. If they don't need clearances yet (based on age), a short "Not needed for your age" message is shown instead.

## 2026-08-19

### Added
- **Merge duplicate parents**: On the Parents page there's now a "Merge Parents" action (Lead Mentors only). If two parent records are actually the same person (e.g. created by a duplicate import or application conversion), pick the one to keep and the one to fold in. The kept parent's contact info is preserved, any missing fields are copied over, all student relationships are transferred, and the duplicate is removed. The merge is logged in the audit trail.
- **Manage School Districts**: Added a "Manage Districts" page (linked from the Schools page) to add, edit, and delete school districts. School districts are now proper records instead of free-text fields, so the same district name is always spelled the same way across schools. Existing district text was automatically converted to district records when this update was applied. Deleting a district removes its assignment from schools without deleting the schools themselves.
- **Merge duplicate schools**: On the Schools page there's now a "Merge Schools" action. If two entries are actually the same school (e.g. "Plum SHS" vs "Plum Senior High School"), pick the one to keep and the one to fold in. The kept school's address/contact info is preserved, any missing fields are copied over, all students are moved to the kept school, and the duplicate is removed.
- **Andrew ID Management Page**: A new page for Lead Mentors to manage Andrew IDs across Students and Adults. Search by name, set or clear Andrew IDs with format and uniqueness validation, and manage expiration dates and sponsors for adults. Accessible from the Lead Mentor dropdown in the navigation bar.

### Changed
- **Application "Edit captured data" is now a proper form**: Instead of editing a raw JSON blob, the application review page now shows every captured field as a labeled input, grouped by wizard step and listed in the order the applicant fills them out. This makes it easy to fix a typo without remembering the JSON structure. Works for both student/parent and mentor applications.

## 2026-08-18

### Added
- **Mentor Inactive Status**: Added a separate `mentor_active` flag to the Adult model. Lead Mentors can now mark a mentor as inactive without affecting their login or other roles. Inactive mentors are grouped separately on the mentors list page with a clear section header and excluded from email lists and kiosk access.

### Changed
- **Adult `active` field renamed to `login_enabled`**: The Adult model's `active` field has been renamed to `login_enabled` for clarity. This field now exclusively controls portal login access. All references across views, templates, forms, admin, and tests have been updated. The `mentor_active` field is independent — a mentor can be inactive as a mentor (no emails, no kiosk access) while still being able to log in, and vice versa.

## 2026-08-17

### Added
- **Re-encrypt student medical fields management command**: A new `python manage.py reencrypt_student_medical` command fixes garbled allergy/dietary/medical fields on Student records caused by an encryption key rotation. It tries the current key, then the legacy SECRET_KEY-derived key, and finally falls back to converted Application source data. Supports `--dry-run` to preview changes and `--all-students` to process students created outside the application flow.
- **Staff Document Upload on Application Review**: Lead mentors can now upload signed documents on behalf of applicants directly from the application review detail page. This is useful for paper copies received in person. The form appears in the "Signed Documents" card footer with a document dropdown and file picker. Auto-promotes the application from "Approved" to "Approved + Signed" when all required documents are uploaded.
- **Signed Document Uploads for Mentor Agreements**: Mentor agreements with an attached PDF now require mentors to download the document, sign it, and upload the signed copy before they can accept. The agreement page shows the upload status (not yet uploaded / signed copy uploaded) and the "I Agree to All" button is blocked until all required signed copies are uploaded. Markdown-only agreements still use the existing checkbox flow. Re-uploading replaces the previous signed copy. Signed files are stored in `MEDIA_ROOT/agreement_submissions/<adult_id>/`.
- **Add grades to student names**: On the program list view, add grades next to student names.
- **Student export**: Add a button to export student data as a CSV file. Right now just first name, last name, and grade.

### Fixed
- **Bulk Unassignment on Team/Crew Assignment Page**: Selecting students and choosing the "Unassign" option from the dropdown on the program's Team/Crew Assignment page now correctly clears the team, crew, or subteam. Previously this would show a warning and do nothing.

### Changed
- **Kiosk greetings are now randomized and personalized**: The kiosk sign-in page displays a random selection of fun, varied welcome and goodbye messages instead of the same static text every time. Student and mentor messages use first names only; visitor messages use full names. Mentor sign-in messages now include varied thank-you-for-volunteering phrases.
- **Remove mentor block**: Remove the temporarily block preventing mentors from logging in since the needed features have been added and permissions checked.

## 2026-08-16

### Changed
- **Temporary Mentor Access Block**: While mentor portal features are being finished, mentors cannot log in yet. Mentors whose only role is mentor are signed out and returned to the login page with the message "Sorry, mentors cannot log in yet. You'll receive an announcement when you can." Mentors who are also parents or alumni can still log in to manage their students' information or their alumni profile, but they won't see mentor-specific features until the block is lifted. Lead mentors are unaffected.
- **Resolve geocoding issues**: Fixed an issue where geocoding was not working properly for some addresses by adding Mapbox as a backend service to find addresses OpenStreetMap/Nominatim didn't have.
- **Attendance graphs**: Add in attendance graphs for students to see hours over time, and mentors to see students hours over time.

## 2026-08-15

### Added
- **Visitor Management and Standardizing Names**:
    - Added a new **Visitor Management** tool (accessible from Attendance pages) that allows Lead Mentors to see all unique visitor names and their session counts.
    - Mentors can now **merge** multiple inconsistent visitor names (e.g., "John", "John D.", "John Doe") into a single standardized name across all historical attendance records and events.
    - Visitor names can now be edited individually directly on the "All Program Entries" attendance page.
- **Bulk Applicant Messaging**: Lead Mentors can now send bulk emails to applicants based on their application status and program. This is accessible via the new "Message Applicants" button on the application review list page. The feature supports rich text editing and allows filtering by multiple statuses and programs.
- **Application Review Enhancements**:
    - Added a filter to show only "Open applications" in the review list.
    - Applications for programs that are closed or ended are now automatically grouped into a new "Closed or Ended Programs (Invalid)" category with clear visual indicators and badges.
- **Enhanced Address Geocoding with Mapbox Support**:
    - Added support for **Mapbox Geocoding API** as a primary geocoder, which provides significantly better address coverage than the default OpenStreetMap (Nominatim).
    - Implemented a **backend-driven geocoding system** that supports multiple providers with automatic fallbacks. If Mapbox fails to find an address, the system can automatically fall back to OpenStreetMap.
    - Added a new `--retry-missing` flag to the `geocode_student_addresses` management command. This allows Lead Mentors to re-attempt geocoding for addresses that were previously not found (e.g., when the site only used OpenStreetMap).
    - New settings `GEOCODING_BACKENDS` and `MAPBOX_ACCESS_TOKEN` enable easy configuration of geocoding providers.

## 2026-08-13

### Added
- **Deactivate Mentors and Adults**: Lead Mentors can now mark a mentor, parent, or alumni as "inactive" by unchecking the Active box on their profile. Inactive adults are automatically hidden from the main parent/alumni lists and will no longer receive automated emails (like fee or payment notifications).
- **Mentor List Refinement**: Inactive mentors are no longer hidden from the mentor list; instead, they are moved to the bottom of the list and marked with an "Inactive" badge. This allows tracking past mentors while keeping the current roster focused. The main Adults list also includes inactive adults at the bottom.
- **Background Check Badges**: Mentors who are missing required PA background clearances or have expired ones now show a "BG Check Needed" badge next to their name in the mentor and adult lists.
- **Refined Account Access**: When an adult is marked as inactive, their portal login account is only disabled if they are NOT also a parent or alumni. Inactive mentors who are also parents or alumni can still log in to manage their students' information or their own alumni profile, but their mentor-specific permissions are revoked.
- **Disabled Member Sign-in**: Inactive mentors and students (those marked as graduated) can no longer sign in at the attendance kiosk. They are hidden from the name search, and their RFID cards will no longer resolve if tapped.
- **Inactive Status Visibility**: A student's profile and the main adult list now clearly label any inactive adults with an "Inactive" badge.
- **Adult List Utilities**: Added new developer utilities `active_adults()`, `active_mentors()`, `active_parents()`, and `active_alumni()` in `programs.utils` to ensure consistent filtering across the codebase.

- **Application Documents Carried Over to Student Profile**: Signed documents uploaded during the application process are now automatically copied to the student's profile upon conversion. This ensures that legal forms and other signed documents remain accessible even if the original application is deleted.
- **Retroactive Document Migration Tool**: Added a new management command `python manage.py move_application_documents` for administrators to migrate documents for students who were converted before this feature was implemented.
- **Student Documents in Admin**: A new "Student Documents" section has been added to the Student admin page to view all carried-over documents.
- **Student Documents Portal View**: Students and parents can now view signed documents directly on the student profile page.
- **Program-wide Document Summary**: Lead Mentors and Mentors (with permission) can now access a "Signed Documents" overview page for each program, showing a matrix of all enrolled students and their submitted documents.

### Fixed
- **Large and Unusual Filenames No Longer Crash the Site**: Previously, uploading a file with a very long name or unusual characters could cause a "SuspiciousFileOperation" error, resulting in a technical error page. Filenames are now automatically cleaned up and shortened (if necessary) before being saved. We've also increased the maximum allowed length for filenames across the portal (including student photos, application documents, and tax forms) to 255 characters to better handle long names from sources like Google Docs or mobile devices.
- **Friendly Error for Invalid Uploads**: In the rare case that a file still cannot be saved (for example, if it's completely empty or corrupted in a way the system can't handle), you'll now see a helpful message asking you to rename the file and try again instead of seeing an error page.
- **Missing Template Filter**: Added a `get_item` filter to allow dictionary lookups in templates, used for the new document summary matrix.

## 2026-08-11

### Added
- **Student Map Loads Much Faster**: The program map (and the new Carpool Map for parents and students) no longer looks up every address in your web browser, one at a time. Addresses are now geocoded once on the server and cached, so the map appears immediately on every visit after the first. A "geocode_student_addresses" command is available for lead mentors to pre-fill the cache (e.g. right after importing students). The map also automatically zooms in on the area where the students live instead of starting at the whole world.
- **Carpool Map for Parents and Students**: Parents and students now see a "Carpool Map" button on their dashboard for each active program. It shows the addresses of students in that program (only students who have consented to directory sharing), making it easy to plan carpools. Mentors still use the existing "Map View" on the program page.
- **Pending Applications Box on the Dashboard**: Students and parents now see a "Pending Applications" box on their dashboard listing any applications tied to their account (matched by email — their own, applications they started, ones they're listed on as a parent, or ones handed off to them). Each entry shows the application's status (Draft, Awaiting parent, Submitted, etc.) with buttons to resume it or withdraw it. The box is hidden when there are no pending applications.
- **Tables in Email Messages**: The message editor now has an "Insert Table" button so you can add a table to an email (for example, to lay out a schedule or a list of items). Tables keep their borders and spacing when the email is sent, so they look right in recipients' inboxes.

### Fixed
- **Parents Who Also Mentor Can See Payments Again**: If a parent is also a mentor, the site treated them only as a mentor, so the "Payments" link disappeared from the top navigation and they couldn't open their own payments or balance sheets. Parents are now recognized as parents no matter what other roles they hold (mentor, alumni, or both), so the Payments page and balance sheets are always available to them — while still showing only their own students' finances.
- **Map Markers Now Show Up**: The map marker icons were being blocked by the site's content security policy, so you'd see the outline of a marker but no icon. The policy now allows the map's marker images, so markers render correctly.
- **Line Breaks Preserved When Pasting Plain Text**: Pasting text that contains line breaks (for example, copied from a terminal or a plain-text document) no longer squashes everything into one paragraph. Each line now keeps its own line break in the message.
- **Line Breaks Survive More Paste Sources**: Line breaks are now preserved even when pasting text that your web browser supplies an HTML copy of (which most apps do, even for plain text). Previously those pastes could arrive in the email as one long line; the message editor now recognizes them and keeps each line separate, without affecting richer pastes like formatted paragraphs, lists, or tables. This also covers the way many sites and apps (for example, Gmail, Slack, or a terminal) put each line in its own block, which used to paste in as a separate paragraph; those now keep tight line breaks just like pasting plain text.
- **Pasting From Google Docs Keeps Line Breaks**: Copying text out of Google Docs no longer collapses the lines inside a paragraph (for example, the two lines of an address) into a single line. Google Docs hides soft line breaks inside its formatting, and those used to be turned into plain spaces; the message editor now recognizes and preserves them as real line breaks.
- **Guardian Links No Longer Block the Site Update**: The database update that reworked how primary/secondary guardians are stored was failing partway through on live servers, which stopped the site from updating. The update now finishes cleanly, so the guardian-linking change can ship.

### Changed
- **Approval Emails Now Highlight the Next Step**: The email families get when an application is approved now clearly spells out that the student is not fully enrolled until the required documents are downloaded, signed, and re-uploaded. This step is called out near the top of the email (in a highlighted box), and the subject line now says "Approved: action needed to finish enrollment", so it's no longer easy to miss.
- **Upgraded the Email Editor**: The rich-text editor used for email messages (on the Messaging and Email Balance Sheets pages) was upgraded to a newer version, which is what enables tables and the pasting improvements above.


## 2026-08-09

### Changed
- **Edit Clearances Directly on a Profile**: Lead Mentors can now update a student's or adult's background clearances right on the edit screen, instead of having to go through the admin panel. Each clearance (PA State Police, PA Child Abuse, and FBI) shows a checkmark for "cleared" plus the date it was obtained. Expiration is now always figured out automatically as 5 years from the obtained date, so you only need to enter when each clearance became active. Other roles still see clearance info read-only; only Lead Mentors can edit it.
- **Reworked Background Clearances**: Student and adult background clearances (PA State Police, PA Child Abuse, and FBI) are now tracked per check type, each with its own cleared/expiration status, instead of a single on/off flag. Because clearances are valid for 5 years in Pennsylvania, each check now stores its own expiration date so you can see at a glance when one lapses. The old mentor-only clearance fields were migrated into the new records, and clearance info now shows on any adult's profile/edit screen (parents, alumni, and volunteers included), not just mentors.
- **Smarter "Needs a Background Check" Flag**: Whether a student needs clearances is now calculated automatically from their date of birth (17 or older on Sept 1 of the current academic year) instead of being entered by hand or figured out per program. A student is only flagged as needing a check if they're missing or have an expired clearance, and enrolled students who need one are flagged on their enrollment automatically.
- **Simplified How Parent/Guardian Links Are Stored**: A student's Primary and Secondary Guardian are now stored as links on the existing student↔adult relationship record instead of as separate fields on the student card. This means a guardian who is listed as primary or secondary always shows up on the student's family list automatically (no more duplicate entries), and removing a relationship cleans up the guardian pointers too. Existing data was migrated in place.
- **Background Check Data**: Students and parents were storing the data differently, and it was tied to programs. It should be tied to age or role. These have all been fixed.

## 2026-08-08

### Fixed
- **Saving a Guest Form Now Works**: When creating or editing a guest form (the PDF you upload for visitors to download), clicking Save no longer silently drops you back to the form. The form previously required the legal-notices and safety-guidelines URLs but never showed fields for them, so saving always failed. Those fields are now shown on the form. Lead Mentors also get the permission to manage guest forms (previously it was only granted on databases created before the feature shipped).

### Added
- **Guest Form Confirmation Emails**: When someone submits a guest permission form, they now get a confirmation email with a summary of what they submitted, so they know it was received. (No email is sent if the submission has no email address.)

## 2026-08-07

### Added
- **Rate Limiting on the Public Application Wizard**: The online application is now throttled to prevent abuse. Each IP address can submit at most 10 forms per minute, each email address can request at most 5 verification codes per hour, and each application can be verified at most 10 times per hour. When a limit is hit, you'll see a friendly "Just a moment…" page and are asked to wait before trying again.

### Changed
- **Quieter Unit Test Output**: Audit log entries no longer clutter the output when running unit tests. They still appear on the console during normal use of the site.
- **Application Review List Shows Names**: The application review page now lists the student's or mentor's name instead of the applicant's email, so reviewers can identify applications at a glance. Converted mentor applications also show their status as "Converted to Mentor" instead of "Converted to Student".
- **"Active Manifest" Renamed to "Who's Here Now"**: The attendance page that shows people currently signed in is now called "Who's Here Now" in the navigation and page title. The kiosk button that opens the same list is now labeled "Who's Here Now" too.
- **Health Checks Ping Email Less Often**: The `/health` endpoint now only tests the outgoing email server once per minute (configurable via `HEALTH_SMTP_CHECK_INTERVAL`) instead of on every single probe, so Render's 5-second health checks don't hammer the SMTP server. Failed checks use a shorter cooldown so recovery is still noticed quickly.

### Fixed
- **Mentors Shown Correctly on Active Manifest**: Mentors signed in via the kiosk no longer appear as "Visitor" on the Active Manifest page. They now show their name with a Mentor badge, matching the All Program Entries page.
- **Health Checks Actually Run Now**: The `/health` endpoint (used by Render health checks) no longer redirects anonymous requests to the login page. A probe hitting `/health` without a trailing slash was previously redirected to login, and since the probe followed the redirect and saw the login page's HTTP 200, the service looked "healthy" without the database or email checks ever running. Both `/health` and `/health/` now run the real check for anyone.

## 2026-08-06

### Changed
- **Past Programs Grouped by School Year**: On the Programs landing page, past programs are now grouped under the school year (July–June) in which they ended, newest first, so it's easier to find programs from a particular season.
- **Restructured unit tests**: Regrouped and separated unit tests from dozens of files to more logical and reasonable groups.
- **Contact Info Box Removed from Dashboard**: The dashboard no longer shows the "Your Contact Information" card (name, phone, and email) that appeared after logging in. Contact details are still available on the My Profile page.
- **Mentors Can Manage Attendance**: Mentors can now close stale attendance sessions from the Active Manifest page (individually or all at once) and use the RFID Management page to view, assign, and replace RFID cards. Deleting/deactivating a card is still restricted to Lead Mentors.

### Fixed
- **Mentor Emails No Longer Say "Student"**: The approval, finalization, decline, and lead-mentor notification emails now use mentor-appropriate wording for mentor applications instead of showing an empty "Student" line. Mentors are addressed by their own name, and the approval email no longer tells them to download, sign, and re-upload documents (they're converted directly to mentors instead).
- **Kiosk Enter Key Now Signs In**: On the attendance kiosk, pressing Enter after typing in the name fields now reliably signs the person in or out, and pressing Enter after typing a visitor's team number now signs the visitor in as well.

## 2026-08-05

### Added
- **/health Endpoint for Render Health Checks**: A new `/health` endpoint verifies both the database connection and the outgoing email backend are alive. It returns `{"status": "ok", "db": "ok", "email": "ok"}` (HTTP 200) when healthy, or `{"status": "unhealthy", ...}` (HTTP 503) with per-component details on failure. This allows Render's infrastructure health checks to verify that the service, database, and email (required for OTP login) are all up without requiring authentication.

## 2026-08-04

### Fixed
- **Clearer Email Verification Code Messages**: If the verification code you type doesn't match, the application page now says it didn't match instead of warning that it "expired". A code is now reported as expired only when it has actually been open too long, and separate messages cover when there's no active code or too many wrong attempts.
- **Verification Codes No Longer Randomly Replaced**: The verification code is now emailed as soon as you enter your email address, and reloading or revisiting the verification page will not silently generate and send a new code. Previously a page refresh could issue a fresh code and invalidate the one in your inbox.

### Changed
- **Kiosk Name Lookup Finds Preferred Names**: The attendance kiosk now also searches by a person's preferred name when matching typed names, not just their legal/first and last name. So a member who goes by a nickname can type the name they actually use and still be found.
- **Kiosk Success Message Moved to Bottom**: On the kiosk sign-in screen, the green success message now appears at the bottom of the screen instead of the top, so it no longer covers the header and title.

### Added
- **Kiosk Reminder for Students**: The kiosk's Visitor/Guest tab now reminds anyone who is a Girls of Steel student to use the "Member" tab, so student hours get logged correctly. After a visitor checks in, the kiosk automatically jumps back to the Member tab, ready for the next student.

## 2026-08-03

### Added
- **Inactive Students Kept Out of Student Selection Lists**: Students who have graduated (or whose enrollment in a program was marked inactive) no longer appear in the dropdowns and selection lists used to pick a student — such as adding an existing student to a program, recording a payment, assigning a fee, creating a sliding scale discount, sending a balance email, or linking students to an adult. Previously these lists could mix inactive students in with the current roster.
- **Inactive Students Shown Separately on Program Pages**: On a program's team/crew assignment page and its photo grid, students who are no longer active are now listed in their own "Students No Longer Active" section (the same way the program detail page already shows them), so they're clearly separated from current students instead of mixed in.
- **Program Emergency Contacts Page**: A new per-program "Emergency Contacts" page lists every active student in the program along with their Primary Guardian, Secondary Guardian, and any other contacts on file. Each person's phone number and email are shown as clickable buttons, so staff can call or email them with one click. Mentors and Lead Mentors can view it; parents and students cannot.

### Changed
- **"Parents" Nav Link Becomes "Emergency Contacts"**: The program navigation bar link that previously pointed to the Parents section of a program's page now opens the new per-program Emergency Contacts page instead, under the name "Emergency Contacts". It is shown to Mentors and Lead Mentors only.
- **Sliding Scale Applies to Programs Active in the Same Time Frame**: A student's approved sliding scale discount now applies to a program only if the program's start/end dates overlap the sliding scale's effective date range. So a discount set for the current season won't discount fees from a past program that has already ended. The program's active/inactive toggle is ignored for this purpose, so a program that becomes active again automatically picks up the discount for any overlapping dates.
- **Sliding Scale Management Moved to Applications Page**: The "Add Sliding Scale" button no longer appears on a program's page. Instead, the Sliding Scale Applications page has its own "Add Sliding Scale" button, and existing sliding scales (both pending and already decided) can be edited from there. This keeps all sliding scale management in one place.
- **Sliding Scale Entry Matches the Application Form**: The "Add Sliding Scale" form now looks and works like the page parents use to apply. The student is selected first, then household size and adjusted gross income are entered at the top, with a live estimated discount that updates as you type. The discount percent, effective date, and expiration date sit below in their own section.
- **File encryption secure key update**: Convert file encryption from using SECRET_KEY to using FILE_ENCRYPTION_KEY, and ensure some checks before code run in production.

## 2026-08-02

### Fixed
- **Mentor Applications Keep Mentor Flow**: Fixed a bug where a prospective mentor who went back a few steps (e.g., to the "Who are you?" page) and continued again would be bounced into the student program-selection step instead of back through the mentor questions. Mentors now stay in the mentor wizard, and resuming/continuing an unfinished mentor application routes to the correct mentor step.
- **Dynamic Permission Logic**: Fixed a bug in `DynamicPermissionMixin` where `CreateView` operations would incorrectly attempt to fetch a non-existent object (via `get_object()`), causing a 404 or permission failure when trying to add new records (such as Fees or Payments) if a primary key was present in the URL (e.g., the parent Program's ID).
- **Mentor Application Submission wording**: The post-submission confirmation page and the submission-confirmation email previously always referred to a "student" and "primary adult contact" even for mentor applicants (who have neither). Mentors now see thank-you text and an email that correctly identify them as the applicant/mentor instead of showing student/parent information.

### Added
- **More Helpful Application Welcome Page**: The first page of the application wizard now explains who can apply (students, parents/guardians, or mentors/volunteers) and lists the programs currently accepting applications — including grade range and dates at a glance, with an expandable "More details" section on every program. You can browse what's available without starting an application.
- **Story Integration Tests**: Introduced a new testing pattern for full user lifecycles. The first suite (`programs/tests/test_integration_flows.py`) covers the complete financial journey: adding a fee, applying for a sliding scale discount, approving it, recording payments, and verifying the final balance sheet accuracy.
- **Application Flow Integration Tests**: Added a comprehensive integration test suite for the public application wizard (`applications/tests/test_integration_flows.py`). It covers both Student-initiated (including parent handoff) and Parent-initiated application lifecycles from start through lead mentor approval and conversion to student records.
- **Mentor / Volunteer Applications Re-enabled**: The "Mentor / Volunteer" option is available again in the public application wizard. Prospective mentors can now submit an application, and lead mentors can approve and convert it into a mentor record on file.
- **Improved Documentation for Reliability**: Updated `README.md` and `AGENTS.md` to explicitly require Test-Driven Development (TDD) for all new features and bug fixes, and provided guidance on when to use unit vs. integration tests.
- **CI/CD Documentation**: Added a "Continuous Integration (CI)" section to `README.md` detailing the automated checks (linting, security, system checks, and tests) that must pass before deployment, and how to execute them using the `run_ci` scripts.

## 2026-08-01

### Fixed
- **Sliding Scale Approval Error on Locked Files**: Fixed an error that could prevent a Lead Mentor from approving or declining a sliding scale application if one of the uploaded documents was still open/locked elsewhere (for example, right after being previewed or downloaded). The application is now approved/declined successfully and the document record is still cleaned up, even if the underlying file can't be removed immediately.

### Added
- **Withdraw a Sliding Scale Application**: Parents can now withdraw their own pending sliding scale application from the Payments page (for example, to fix a mistake and reapply). Withdrawing permanently removes the application and any uploaded documents, and a new application can be submitted right away.
- **Estimated Discount on the Sliding Scale Application**: While filling out the "Apply for Sliding Scale" form, parents now see a live, estimated discount percentage update automatically as they type their household size and income. This is calculated right in the browser (nothing is submitted until they click Submit), and is clearly labeled as an estimate since the final discount is still determined by a Lead Mentor's review.
- **In-Portal Tax Document Viewer**: On the Sliding Scale Review page, Lead Mentors can now click "View" to preview an uploaded tax document (PDF, image, etc.) right in the page, or "Download" to save a readable copy — both are automatically decrypted on the fly, so the raw encrypted file is never shown or downloaded directly.

### Changed
- **Clearer Payments Page Layout**: On the Payments page, the sliding scale status for each student has been moved out of the balance table and into its own "Sliding Scale" card that appears after the Total Owed, so the two sections are no longer crowded together.
- **Easier-to-Read Sliding Scale Application Form**: The "Apply for Sliding Scale" page now has clearer spacing and labeling between fields, instead of everything running together. The note about document handling was also reworded in plain language (documents are kept private and secure, and are permanently deleted after review) instead of the more technical "encrypted in transit and at rest" phrasing.

## 2026-07-31

### Added
- **Sliding Scale Applications**: Parents can now apply for the sliding scale discount directly from the Payments page. Each student's card shows whether they're currently on the sliding scale (and through what date), have an application pending review, or aren't enrolled in it yet, with an "Apply for Sliding Scale" button when appropriate. Applicants answer a short questionnaire (household size and adjusted gross income) and can optionally upload supporting documents, which are encrypted both in transit and at rest.
- **Sliding Scale Review Queue**: Lead Mentors now have a dedicated "Sliding Scale Applications" page (linked from the Admin menu and Portal Settings) to review pending applications, see the automatically suggested discount percent, and approve (setting the discount, start date, and an optional expiration date) or decline (with a required reason that's shared with the family) each one.
- **Configurable Income Guidelines**: The federal poverty guideline numbers used to calculate the suggested sliding scale discount (base amount, per-additional-household-member amount, and the lower/upper income boundary multipliers) are now editable by Lead Mentors from a new "Sliding Scale" tab in Portal Settings, instead of being hard-coded.
- **Sliding Scale Email Notifications**: Parents (who opt in to updates) now receive an email when they submit a sliding scale application and another when it's approved or declined; Lead Mentors receive an email whenever a new application comes in for review.

### Changed
- **Sliding Scale Now Applies Across All Programs**: The sliding scale discount is no longer tied to a single program. Once approved for a student, it automatically applies to that student's fees in every program they're enrolled in during the approved date range, rather than needing to be set up separately per program.
- Uploaded sliding scale documents are now automatically and permanently deleted as soon as a Lead Mentor approves or declines the application, since they're no longer needed for review.

## 2026-07-30

### Fixed
- **CI Parallel Test Crash**: Resolved a `TypeError: cannot pickle 'traceback' object` that occurred in GitHub Actions when tests failed in parallel mode.
- **Application List Sorting Test**: Fixed `test_application_list_sorting_by_email` to correctly handle the new grouped application review layout.
- **Program Date Range Display & Test Stability**: Reverted `Program.__str__` to a year-only format to maintain compatibility with existing tests, while introducing a new `name_with_dates` property for use in administrative dropdowns.
- **Attendance Test Reliability**: Fixed a 15-minute discrepancy failure in `AttendanceServiceTests.test_record_tap_explicit_in_out` by using fixed timestamps instead of `timezone.now()`, preventing failures caused by tests running across local midnight boundaries.
- **Coverage Configuration**: Added a missing `.coveragerc` file with `parallel = True` and `concurrency = multiprocessing` to ensure stable coverage reporting when running tests in parallel.

### Added
- **Test Coverage Reporting**: Integrated code test coverage into the GitHub Actions CI workflow. The CI now automatically runs tests with `coverage`, combines results from parallel test runners, and reports the final coverage percentage in the workflow logs.
- **Local Coverage Tools**: Updated local development scripts (`run_ci.ps1`, `run_ci.sh`, `run_ci.bat`) to include coverage reporting, allowing developers to check their test coverage locally with a single command.
- **Coverage Configuration**: Added a `.coveragerc` configuration file to ensure accurate coverage reporting by omitting migrations, tests, and standard Django boilerplate files.
- **Attendance "All Program Entries" management**: Added a new administrative page that lists all attendance sessions across all programs. This page is restricted to Lead Mentors and allows for inline editing and deletion of any attendance record (students, mentors, and visitors), providing a master view of all facility entries. Includes sortable headers, the ability to update programs and visitor team numbers, and 12-hour time formatting for better readability.
- **Attendance "Stale Session" management**: The Active Manifest page now automatically identifies "stale" sessions—records from previous days that were never closed. Admins can now close all stale sessions at once with a single click, or close them individually.
- **Flexible and realistic stale session durations**: When closing a stale attendance session, the system now defaults to a 1-hour duration (instead of running until the current moment). Admins can also specify a custom duration when closing all stale sessions in bulk, providing better accuracy for different daily schedules.
- **Automatic stale session cleanup**: The attendance sign-in service now automatically detects and closes a person's stale sessions from previous days when they tap in for a new session. This keeps the manifest clean and ensures forgotten sessions are recorded with realistic 1-hour durations without manual intervention.

### Changed
- **Grouped Application Review**: Reorganized the application review list into actionable categories: Admin actions (Review to convert, Review to approve) and Applicant actions (Waiting on forms, Parent data, Student data, or Drafts). This makes it easier for Lead Mentors to see what needs immediate attention.
- **Improved Application Filtering**: Replaced the "Applicant Type" filter with a more useful "Applicant Program" filter on the review screen, allowing admins to quickly focus on applications for a specific program.
- Fixed a bug on the application review screen where filtering by program would break the site's navigation menu.
- **Improved Auto-Sign-Out logic**: The attendance kiosk now only considers sign-in events from the current day when attempting to automatically close a session. If a student has an old session open from a previous day, tapping the kiosk will now start a fresh session for today instead of incorrectly closing the multi-day stale record (which is now handled by the new automatic cleanup logic).
- Improved the Program Settings and Imports attendance CSV import dropdown so programs now show their schedule in the option label (for example: Program Name (2026-01-10 - 2026-04-20)), making it easier to pick the correct program when names are similar.
- Synchronized portal import behavior with current data models: student imports now map legacy Active values to Graduated, parent and mentor imports now always set the correct role flags, and relationship imports now create links even when the relationship label is blank.
- Updated the Students sample CSV template to use Graduated (instead of Active) and aligned duplicate sample files to prevent format drift.
- Expanded attendance CSV imports to support an optional visitor team number column, so visitor attendance records can include team numbers from bulk imports.

## 2026-07-29

### Added
- Added a new parent-only **Payments** page in the main navigation that shows each student first, the programs under that student, and a total owed at the bottom, with direct **View Balance** links from that page.
- Added a **How to Pay** modal (including check instructions and a direct link to the online payment portal).

### Changed
- Reused and centralized student-program balance calculations so parent dashboards, parent payments pages, and dues reports all use the same underlying balance logic.
- Restricted the new parent Payments pages to Parents only, while keeping Students, Mentors, and Lead Mentors blocked from those parent-specific screens.
- Modify the seed_db command to reflect the latest changes to the data structures.
- Add links to Parent entries from the Student entries.
- Add an easier to manage Student-Parent relationship editor on both the Student and Parent side to ease editing and accidental breakage.

## 2026-07-28

### Changed
- **Unified Phone Numbers**: Simplified contact information for both Adults (Parents, Mentors, Alumni) and Students by replacing multiple phone fields with a single phone number, a phone type (home, cell, work, other), and an optional SMS text message consent. Existing data was automatically migrated, and the application wizard now collects this unified information.
- **Kiosk UI Enlargement**: Significantly increased the size of text, inputs, buttons, and badges on the attendance kiosk to ensure it is easily readable and usable on large touchscreens.
- **Improved Kiosk Notifications**: Moved the attendance feedback notifications (Welcome/Goodbye messages) from the bottom-right corner to a prominent top-center position. The notification text and boxes have also been enlarged for better visibility across the room.
- **Kiosk Member Sign-In robustness**: Improved the Member Sign-In tab to strictly require a registered member. If a name or RFID card is not recognized, the kiosk now provides a clear error message instead of incorrectly recording the tap as a visitor. This ensures that attendance data for students and mentors remains accurate and prevents accidental guest records.
- **Personalized Kiosk Sign-Out message**: The kiosk goodbye message is now personalized by role. Students still see their session and weekly hours for motivation. Mentors and other adults now see a simple, appreciative "Thank you for volunteering today!" message without hour stats, as their contribution is valued beyond time tracking.

### Added
- **Kiosk "Who's here?" Manifest**: Added a new "Who's here?" button to the kiosk screen that displays a live manifest of everyone currently signed in. This allows students and mentors to quickly see who is in the building via a modal without leaving the main sign-in page.
- **Dashboard attendance & outreach hours**: Student and Parent dashboards now show the number of attendance hours logged this week and total hours logged since the program started. If a program does not have attendance or outreach tracking enabled, a clear "No hours tracked" message is displayed instead of a placeholder.

## 2026-07-27

### Changed
- **Attendance permission rules tightened**: The portal now enforces clear role-based rules for who can view, add, edit, or delete attendance records. Students can only see their own attendance. Parents can only see their children's attendance. Mentors can view and add or edit student attendance records for current programs, but cannot delete any attendance records. Users with no role cannot access attendance data. Lead Mentors continue to have full access.
- **Kiosk security improvement — no API key required**: Kiosk sign-in pages no longer embed an API key in the browser. Instead, a mentor visits the kiosk URL once and enters their portal credentials to "unlock" the kiosk. After unlocking, the kiosk runs without any login for 7 days. All attendance recording and student lookups now happen through secure server-side calls — nothing sensitive is ever sent to the browser. Staff can Activate or Deactivate individual kiosks from the Settings → Kiosk Sign-In tab.
- **Visitor sign-in now tracks team number**: The kiosk Visitor / Guest tab now includes an optional "Team Number" field so visiting FRC/FTC/FLL teams can log their team number when signing in. The team number is stored alongside the visit record for reporting.
- **API Key creation simplified**: When creating a new API key, you no longer need to enter or generate a key manually. Just give it a name, pick a scope (read or read/write), and save — a secure key is generated automatically. The key is displayed read-only on the edit page so you can copy it at any time.

### Added
- **Kiosk Sign-In**: Added a new public kiosk attendance page at `/kiosk/<id>/` that students and visitors can use to tap in and out without logging in to the portal. The page is designed for a PC or tablet running in kiosk mode and supports:
    - **Member sign-in**: Students tap their RFID card (or type their full name) to automatically log an IN or OUT event.
    - **Visitor / Guest sign-in**: Non-members (other teams, visitors) can sign their name in a separate tab to log their visit.
    - A loading overlay and Bootstrap toast notifications (green for welcome, red for errors) provide instant visual feedback.
- **Kiosk Configuration**: Staff can create and manage kiosk pages from the portal settings screen (Settings → Kiosk Sign-In tab). Each configuration links a program and an API key so attendance is recorded in the right place.
- **Student Lookup API**: Added a new `GET /api/v1/attendance/student/lookup` endpoint that allows kiosks (and other integrations) to search for students by RFID card UID or by name. This endpoint is authenticated with an API key.
- **API middleware fix**: The `/api/v1/` path is now correctly exempt from the portal's login-required middleware, allowing external tools and kiosks to reach API endpoints using their API key without being redirected to the login page.
- **RFID Management Page**: Added a new administrative page at `/attendance/rfid/` that allows staff to easily associate RFID tags with students and mentors. Staff can search for a person by name, see their currently active RFID card (if any), and assign a new UID by scanning or typing.

## 2026-07-26

### Fixed
- Resolved a permissions gap where Lead Mentors added to the main system group could not access the application review pages, because two separate "Lead Mentor" groups existed in the system. These have been merged into one unified group so a Lead Mentor only needs to be added once to gain access everywhere.
- Fixed a silent bug where user accounts were not automatically added to the correct role groups (Mentor, Parent, Student) when their profile was saved. Group assignments now work correctly on profile creation and update.
- Fixed the attendance import page to use the same role-based permission system as the rest of the site, so Lead Mentors and Mentors can import attendance while Students and Parents are correctly blocked.
- Simplified and corrected the attendance viewing check so a Parent can only view their own children's attendance records, removing a duplicate and inconsistent permission check.
- Fixed a security gap where an unknown web address could show a plain "page not found" message to a signed-out visitor instead of asking them to log in first.
- Restricted Mentors so they can only view Parent contacts who currently have a student enrolled in an active program, instead of being able to see every adult record in the system.

### Added
- Added comprehensive test coverage for attendance view permissions by role, login-required middleware URL exemptions, the role-permissions settings page, and multi-role edge cases in role detection.
- Added a "My Profile" page for adults (mentors, parents, alumni), allowing them to view their personal information and linked students in one place.
- Added a "My Profile" link to the user account menu for quick access to personal records.
- Implemented object-level security: users (students and adults) can now view and edit their own profiles, but are restricted from accessing or modifying profiles of others unless they have administrative permissions.

### Changed
- Improved the navigation menu to display the user's full name instead of their email address.
- Renamed the account menu link that pointed to the Dashboard from "My Profile" to "Dashboard" for better clarity.
- Updated the system to redirect users back to their dashboard with a descriptive error message when attempting to access non-existent or unauthorized student and adult records, instead of showing a generic 404 error page.
- Enabled object-level self-editing for students and adults by moving permission checks from the URL level to the view level, ensuring that users can manage their own data while remaining securely blocked from others.
- Extended the permission system to allow parents to view and edit the information of their associated children, ensuring full access for families while maintaining strict security for non-related students.
- Added a "Students" link to the navigation menu for parents and "View Profile" / "Edit Profile" buttons to the dashboard, making it easier for families to manage student records.
- Restricted direct program access to Lead Mentors and Mentors (Active programs only), while blocking Students and Parents from accessing program details directly.
- Implemented strict role-based access control for all financial data: Restricted payments, fees, and sliding scale management to Lead Mentors only.
- Enabled parents to view their own children's balance sheets and payment details, while ensuring they are blocked from accessing other students' financial records.
- Restricted aggregated financial reports ("Dues Owed" and "Email Balances") to Lead Mentors only.
- Updated the permission system to handle object-level security for Payments, Fees, and Sliding Scale records.
- Hard-coded Mentor permissions to prevent them from viewing or managing payments, attendance, and fees, ensuring they only have access to the student roster.
- Updated the main navigation and program detail templates to hide management actions and role-inappropriate links for Mentors and other non-admin users.
- Split the Portal Settings page into focused sub-sections internally, making each category of settings (role permissions, teams, crews, sub-teams) independently manageable and easier to maintain.
- Cleaned up internal code duplication in student list views by centralizing role-based filtering logic into a shared helper, ensuring consistent behavior across all student-related pages.

## 2026-07-25

### Fixed
- Fixed the Adult Add/Edit form JavaScript not working in some browsers (like Firefox) due to a missing Content Security Policy (CSP) nonce on inline scripts.
- Fixed a crash (`IntegrityError`) that occurred during student or adult login when multiple profile records shared the same email address. The system now correctly identifies and prefers the profile already linked to a user account, preventing duplicate link attempts that violated database constraints.

### Changed
- Reorganized the Adult Add/Edit form into collapsible Bootstrap accordions for better organization and clarity.
- Updated role-specific sections (Parent, Mentor, Alumni) to be completely hidden when their corresponding role is unchecked, and automatically show/expand "in the moment" when the role is selected.

## 2026-07-23

### Fixed
- Fixed a bug where adding a new parent or adult with an email address already on file would be incorrectly rejected. Two adults (such as a mother and father) can now share the same email address without any errors in the Add or Edit forms.
- Added a new "Add Adult" page (`/programs/adults/new/`) so staff can create any adult record directly without going through the role-specific Parent or Mentor routes.
- The Add/Edit Adult form now shows mentor-specific sections (Mentor Details, Clearances, Access & Platforms) and an Alumni Details section. The mentor and alumni sections are automatically shown or hidden based on the role checkboxes selected.
- Verified that converting one application does not affect other pending or incomplete applications that share the same student or parent email. Each application's data, status, and email fields remain untouched; Adult and Student records are correctly reused (not duplicated) when a second application with the same details is later converted.
- Fixed a bug where the application wizard's "primary contact" step could prefill with the wrong parent's information when two adults share the same email address. The system now correctly identifies and prefills the parent who is already on file as a primary contact, rather than picking one arbitrarily.
- Fixed a bug where two parents or guardians sharing the same email address (e.g. a mother and father) would have their records incorrectly merged during application conversion. The system now creates separate contact records for each person, matched by both name and email, so both parents are correctly linked to the student.
- Removed the restriction that prevented two adults from having the same personal email address, allowing households where multiple guardians share one email to be properly represented in the system.
- Fixed a bug where converting an application to a student record could create a duplicate student if the applicant's last name was entered in a different case (e.g., "Smith" vs. "SMITH"). The system now matches existing students by name and date of birth in a case-insensitive way before creating a new record.
- Fixed a confusing experience where saving a student's record appeared to do nothing — the page now redirects to the student's profile after saving, and shows a confirmation message so you know the save was successful.
- Fixed the "Edit Fee" and "Add Fee" pages where input fields for name, amount, and date were missing or incorrectly rendered. Also made the page look nicer.
- Fixed a broken HTML tag in the payment recording email template.
- Resolved Bandit security findings (B106) in `programs/tests/test_inactive_student.py` by adding appropriate suppression for test-only hardcoded passwords.

### Added
- Automatically send fee information emails to parents when a student is enrolled in a program that has existing fees.
- Added a notification for specific fee assignments, ensuring parents are notified when a student is assigned to a non-global fee.
- Added an optional `due_date` field to Fees to help parents track payment deadlines.
- Displayed Fee due dates on student balance sheets (web and printable versions) and in the mentor's fee management list.
- Included Fee due dates in automated email notifications when a new fee is added and in payment confirmation notifications.

### Changed
- Optimized GitHub Actions workflows (ci.yml and codeql.yml) to prevent duplicate runs when multiple events (like a push and a pull request) are triggered simultaneously for the same branch.
- Renamed the Fee's "date" field to "effective date" to improve clarity and distinguish it from due dates.
- Refactored email notification logic for fees, payments, and sliding scale discounts.
- Centralized email sending into a reusable `send_templated_notification` utility that automatically generates plain-text versions from HTML templates.
- Removed redundant hardcoded message strings from the codebase, ensuring email content is managed exclusively through templates.
- Reworded parts of the fee and payment emails to be more clear on next steps for parents.
- Updated program roster views (Signout sheet, Schools view, Map view) to only show students currently marked as active in the program.
- Updated program emails to automatically exclude students (and their parents) who are marked as inactive in that program.
- Re-added the ability for admins to mark a student as inactive within a specific program. This is useful for tracking students who have dropped out without removing their history or graduation status.
- Added a "Program Enrollments" section to the student edit page to allow managing a student's active status in specific programs.

## 2026-07-21

### Added
- Implemented automatic email notifications for applicants (students and parents) when their application is converted to a program enrollment.
- Created new email templates for conversion notifications, informing them of their enrollment and that further program information will follow soon.
- Added a "Resend Conversion Email" button to the application review screen for lead mentors to resend enrollment notifications.

## 2026-07-20

### Changed
- Darkened the Mentor dashboard card colors from "info" (light blue) to "primary" (dark blue) to improve visibility against the white background.
- Improved Mentor dashboard by replacing the generic "View Programs" button with a list of currently active programs, providing direct access to rosters and details.
- Improved Student and Parent dashboards to show a "Withdrawn" status for students who are no longer active in a program.
- Updated `DashboardView` to move withdrawn enrollments to the "Past & Upcoming Programs" section to reduce clutter while maintaining visibility.
- Improved Student and Parent dashboards by grouping inactive and upcoming programs into collapsible Bootstrap accordions, reducing clutter while keeping program history accessible.
- Updated `DashboardView` to provide pre-grouped enrollment data for optimized dashboard rendering.
- Updated the Student and Parent dashboards to conditionally show program details:
  - Active programs are now expanded to show balance info, attendance tracking, and outreach sign-ups.
  - Inactive and Upcoming programs are now collapsed, showing only their name and a status badge.
- Added a new `status` property to programs and an "Upcoming" badge for programs starting in the future.

### Fixed
- Resolved Bandit security findings and cleaned up unused `# nosec` suppressions:
  - Fixed hardcoded password in `programs/tests/test_list_sorting.py` by adding appropriate suppression for test code.
  - Resolved `mark_safe` warnings in `programs/templatetags/sorting_tags.py` for static HTML entities.
  - Refactored `programs/templatetags/form_tags.py` to use `format_html` instead of `mark_safe`, improving security and eliminating redundant suppressions.
  - Cleaned up unnecessary `# nosec` comments in `programs/tests/test_balance_sheet.py`.

### Added
- Implemented automatic email notifications for parents when important financial actions occur:
  - Notifications sent when a new fee is added to a program (respecting individual fee assignments).
  - Notifications sent when a payment is recorded, including the payment details and the student's updated remaining balance.
  - Notifications sent when a sliding scale discount is assigned to a student.
- Created a standardized, responsive HTML email template system for these notifications, ensuring a professional look with consistent branding.
- Centralized student balance calculation logic into reusable utility functions to ensure consistency across the portal and email notifications.

## 2026-07-12

### Fixed
- Fixed a bug where the "Resend Parent Handoff" email was sent to the student's email address instead of the parent's email. It now correctly uses the parent email provided during the application process (Step 7).
- Fixed GitHub Actions CI failure in `test_student_login_provisioning.py` where `contextvars.Token` was incorrectly used as a context manager. Switched to `allauth.core.context.request_context(request)`.
- Fixed GitHub Actions `safety` check failure caused by `requirements.txt` being in UTF-16 encoding (often caused by `pip freeze` on Windows). Added an automatic conversion step to the CI workflow.

### Added
- Added a "Communications" section to the application review detail page, allowing lead mentors to resend system emails:
  - Resend OTP/Verification email (for resuming applications).
  - Resend Parent Handoff email (for students handing off to parents).
  - Resend Submission Confirmation email.
  - Resend Approval and Decline emails.
- This helps resolve issues where applicants miss or lose their application wizard emails.

## 2026-07-08

### Added
- Duplicate application detection in the application wizard:
  - When an applicant verifies their email, the system now checks for existing draft applications with the same email.
  - If a duplicate is found, the user is presented with a choice to resume the previous application or start over with a fresh one.
  - Choosing to resume deletes the current temporary application and redirects the user to their previous progress.
  - Choosing to start over deletes the previous draft application(s) and continues with the current one.
  - This prevents students from inadvertently creating multiple duplicate applications.

## 2026-07-07

### Added
- Implemented custom error handling for 403 (Forbidden), 400 (Bad Request), and 500 (Internal Server Error):
  - Added dedicated error pages (`403.html`, `400.html`, `500.html`) with consistent site branding and helpful messages.
  - Configured custom handlers in `views.py` and registered them in `urls.py`.
- Implemented custom 404 error handling:
  - Users visiting non-existent pages are now redirected to the home page with a "that page doesn't exist" message.
  - Visitors to the application wizard who encounter a 404 (e.g., due to an expired session or invalid application ID) are redirected back to the main `/apply/` page with a specific "that application doesn't exist or timed out" message.
- Configured Django message tags to map to Bootstrap 5 alert classes (e.g., `error` maps to `danger`), ensuring error messages appear in the appropriate red "error boxes."

### Changed
- Updated `LoginRequiredMiddleware` to allow 404 errors to pass through to the custom handler even for unauthenticated users, ensuring consistent redirection behavior across the site.

## 2026-07-05

### Fixed
- Fixed a bug where Students and Parents could not log in via the OTP email code, even if their email was on file. The login system now correctly creates an account for them on first login, instead of saying "no account found."
- Resolved "disconnected student info" issue:
  - Implemented automatic name synchronization between `Student`/`Adult` profiles and their linked `User` accounts. Profiles are now the authoritative source for names.
  - Protected the `user` field in student edit forms to prevent accidental disconnection or unauthorized changes by non-admins.
- Fixed a crash in Django Admin when editing Student profiles (KeyError 'user').

## 2026-07-04

### Fixed
- Resolved login issues for Students and Mentors converted from applications. Verified emails are now correctly saved to Student/Adult records even if the form fields were left blank in the application wizard.
- Fixed a bug where mentor applications were incorrectly processed as student applications during conversion. Mentors now correctly result in an `Adult` record with the mentor flag set.
- Fixed several field name and name handling bugs in the application conversion service (`preferred_name` instead of `preferred_first_name`, handling of `legal_first_name` and `andrew_id` for mentors).
- Relaxed the mentor login policy to allow any email ending in `@andrew.cmu.edu` if it belongs to the mentor's record, supporting tagged email addresses (e.g., `name+tag@andrew.cmu.edu`) for testing and flexibility.
- Fixed a bug in `AccountAdapter.send_mail` where the `PRINT_LOGIN_CODE_ALWAYS` environment variable was incorrectly interpreted.
- Resolved Django Admin error when editing a Student: removed a stale `active` field reference from `StudentAdmin`.

### Added
- New env var `PRINT_LOGIN_CODE_ALWAYS` to aid debugging OTP logins. When set (e.g., `1`/`true`), the adapter logs an INFO line with the login code (or `(none)`) and email for all login email attempts, including the `unknown_account` path. Existing behavior for `DEBUG`/staging remains unchanged.

### Changed
- Login policy updated to enable anyone with a modeled role to sign in via OTP with role-specific identifiers:
  - Students: may sign in with their Andrew email or personal email.
  - Parents: may sign in with their personal email only (Andrew email not accepted).
  - Mentors (including Lead Mentors): may sign in with their Andrew email only (personal email not accepted).
  - Alumni: may sign in with their personal email only (Andrew email not accepted).
- The authentication adapter now enforces these rules and still auto-provisions a `User` account and `EmailAddress` when a matching Student/Adult exists but no user has been linked yet.

## 2026-07-02

### Added
- New application open and close dates for Programs, allowing applications to remain open after a program's start date.

### Changed
- Updated the application wizard to look at explicit application dates for program availability.
- Application open and close dates now default to the program's start and end dates.
- Application wizard Step 4 UI: Program blurbs are now inside collapsible accordions so applicants can quickly scan programs and expand for more details.

## 2026-07-01

### Changed
- Unified the layout and styling of login and account management pages (Login, Sign In, Verify Identity, and Sign Out).
- Updated all authentication pages to use a consistent "Girls of Steel Portal" branding and wider card layout (720px).
- Added error message displays and support contact information to all authentication screens for better user assistance.

## 2026-06-29

### Fixed
- Fixed bug on Edit Parent screen where role flags (e.g., `is_parent`) were reset to False when saving.
- Fixed field name mismatch in Parent edit form that prevented saving the email address.
- Fixed data loss on Edit Adult screen where address and Andrew ID info were reset to empty on save.
- Fixed security vulnerability where non-Lead Mentors could edit their own role flags (e.g., `is_mentor`).

### Added
- Audit logging for user login, logout, and failed login attempts.
- Audit logging for sensitive data access (Student and Adult profiles) by Mentors and Lead Mentors.
- `SensitiveDataViewMixin` for consistent logging across sensitive detail and update views.

### Changed
- Improved `ParentForm` to explicitly include only relevant fields and preserve existing role flags.
- Updated Adult edit templates to include missing fields like address, Andrew ID, and CMU access details.

## 2026-06-16

### Changed
- Security: Updated dependencies and addressed Bandit security findings.
- Improved formatting and fixed broken unit tests.

## 2026-06-15

### Added
- Student and adult login functionality, with improved email handling.

## 2026-06-10

### Changed
- UI: Replaced navbar with context-aware navbar.

## 2026-06-08

### Fixed
- Fixed migration issue with duplicate email addresses.

## 2026-05
### Added
- Added grade management for programs and grade confirmation in the application wizard.
- Implemented sliding scale information display in the application wizard.
- Added support for non-destructive data imports.
### Changed
- Security: Upgraded Django and dependencies to address vulnerabilities.
- UI improvements across the application, including help text and form formatting.
### Fixed
- Bugs in application wizard data consistency.
- Test failures after Django upgrade, and OSV scanner/scheduler issues.

## 2026-04
### Added
- Enhanced viewing options for sliding scale balance sheets.
- Enabled emailing balance sheets to individual students.
### Changed
- Updated requirements per OSV security scans.
- Improved linting, formatting, and Bandit compliance.

## 2026-03
### Added
- Additional files for team/role assignments.
### Changed
- Extensive cleanup of false-positive security scan results (Semgrep, GitLeaks).
### Fixed
- Fixed sliding scale application logic for student fees.

## 2026-01 — 2026-02
### Added
- Integrated comprehensive security scanning (CodeQL, GitLeaks, Semgrep, Trivy, OSV).
- Added team and crew management features.
- Implemented global settings page.

## 2025-12
### Added
- Implemented one-time password (OTP) authentication, replacing Google/regular auth.
- Added role permission settings and logging for sensitive operations.
### Changed
- Improved CI/CD pipeline with GitHub Actions and pip caching.

## 2025-10 — 2025-11
### Added
- Attendance tracking features and API key management.
### Changed
- Improved balance sheet email templates and student list sorting.
- Enhanced student profile management (cropping, attendance tweaks).

## 2025-09-07
- Initial project creation with basic student, program, parent, and mentor data forms
