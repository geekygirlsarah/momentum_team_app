# Outreach Events and Travel Management

This document details community outreach events, shifts, champion roles, competition travel events, chaperones, and check-in workflows.

## Outreach Events (`outreach/`)

Outreach events manage volunteer community opportunities where students participate as "champions" (student leads) or "helpers", supported by adult mentors.

### Shift-Based Model Hierarchy
- **`OutreachEvent`**: High-level event definition (name, program, description, location snapshots). Has no direct date or capacity fields.
- **`OutreachShift`**: Specific time slots under an event (`date`, `start_time`, `end_time`, `max_champions`, `max_helpers`).
  - Derived event properties (`start_date`, `end_date`, `is_past`, `duration_hours`) are computed from the shift collection.
- **`OutreachSignup`**: Student sign-up linked to a specific `OutreachShift` (`unique_together = ("student", "shift")`).
- **`OutreachMentorSignup`**: Adult mentor registration supporting a shift (`unique_together = ("adult", "shift")`, no capacity limit).

Tenant event editors include only shifts owned by the event organization. Signup
management rejects a selected student or mentor when an existing signup for
the same shift is owned by another organization; the conflicting row is left
unchanged and no notification is sent.

Student signups for overlapping shifts require explicit confirmation. The
confirmation check compares only records whose signup, student, shift, and event
belong to the same organization; an inconsistent foreign overlap does not prompt
or reveal another event. Completed and pending outreach hours count the union of
each student's actual and scheduled intervals, so overlapping shifts do not
double-count time. Event deletion is refused for review if it would cascade into
a foreign-owned shift or signup; the refusal happens before notification or audit
logging, and preserves the records.

The outreach overview at `/programs/<id>/outreach/` shows compact event summaries;
`/programs/<id>/outreach/<event-id>/` loads the selected event and its shift
details. Both routes use the program's organization-scoped read permission.

Scheduled outreach reminders send only for shifts, signups, students or mentors,
events, and optional programs with consistent organization ownership. The weekly
mentor digest similarly scopes outreach shifts, attendance, and travel highlights
to the mentor's organization. Mismatched rows are omitted rather than repaired.
Outreach signup confirmations, reminders, and cancellation notices require the
same ownership consistency before sending. They use the participant's profile
personal email, then organization email, never the login address. Missing
contacts and inconsistent ownership are logged using record IDs; affected
notices are skipped until the underlying data is corrected.

### Saved Locations (`OutreachLocation`)
- Directory of venues (`name`, `address`) managed by mentors.
- Event creation form uses an AJAX modal to add locations dynamically without leaving the form.
- Events snapshot `location_name` and `location_address` so modifying a saved location never mutates historical event records.

### Check-In Workflow & Time Adjustments (`OutreachShiftCheckInView`)
- Mobile-friendly check-in console at `/programs/<id>/outreach/shifts/<pk>/check-in/`.
- Operators (mentors and shift champions) record check-in/out stamps (`check_in_all`, `check_out_all`, `walk_up` helper additions).
- **Time Adjustments**: Operators can manually correct or backdate times via `set_times` (`OutreachSetTimesForm`).
- **Access Gating**: Mentors and Lead Mentors have perpetual access; student champions lose check-in access once all sign-ups are completed or 4 hours after shift end.

### Attendance Hours Crediting
- `compute_outreach_stats` in `outreach/utils.py` tracks:
  - **Completed Hours**: Finalized signups with both `checked_in_at` and `checked_out_at` on past shifts.
  - **Pending Hours**: Upcoming signups + past signups not yet finalized.
  - Overlapping finalized or scheduled intervals contribute only their union to completed and pending hours.
- The student stats page also reports **Overlap Hours**: the union of finalized outreach check-in intervals that intersect kiosk attendance sessions from any program in the same organization. The attendance hours chart shows the same career-to-date value when the viewer can read outreach. Overlap is informational, does not reduce credited hours, and an open kiosk session is counted through the current time.
- The student stats page explains that completed hours use recorded check-in and check-out times on past shifts, while pending hours use scheduled shift time for upcoming shifts and past shifts missing either time. Unconfirmed counts past shifts still missing a check-in or check-out; their scheduled hours remain pending until both are recorded. Overlapping time is counted once with completed hours taking precedence.
- Mentors and Lead Mentors with organization-scoped outreach read access can open a student's detailed outreach hours from the student stats page and filter shifts by event name. The detail page scopes active students, signups, shifts, and events to the selected program and organization; its completed and pending totals use the same overlap-deduplicated calculation as the stats page. Students with a linked profile can open their own detail page from the outreach event list, and cannot choose another student's record.
- The student detail table reports individual shift hours alongside unique completed and pending totals. Individual shift hours may add up to more than those totals when shifts overlap.
- Closed-session overlap calculations are cached per organization, program, and student using fingerprints of the signup and attendance timestamps plus signup finalization state. The interval rows are re-read in bulk to detect corrections and bulk edits; open-session results are not cached because the overlap changes with the current time.

---

## Competition & Team Travel (`travel/`)

Program-scoped travel management for competition trips and events (`/programs/<id>/travel/`). Gated by the `ProgramFeature` key `"travel"`.

The travel overview at `/programs/<id>/travel/` links to individual event pages
at `/programs/<id>/travel/<event-id>/`. Event details and role-specific actions
are loaded only for the selected event, under the same organization and travel
read-permission gates as the overview.

Travel notifications and scheduled reminders send student, mentor, and
chaperone copies to profile personal email, then profile organization email,
without falling back to login email. A missing contact is logged by profile
and organization ID and that copy is skipped; a student need not have a linked
login account to receive a copy. Existing guardian eligibility and personal-email
requirements remain unchanged.

Mentor access to trip details is controlled by the organization-scoped
`RolePermission` section `travel_details`. Mentors default to read-only access;
write access allows creating and editing trip details, including departures,
costs, and permission-form uploads. Mentors with read or write access can view
student signup names, statuses, and departures; approved costs, posted travel
charges and program balances, permission-form acknowledgements, trip deletion,
and student/parent/mentor roster management remain Lead-Mentor-only. This
setting does not change the separate student and parent signup, approval, or
chaperone self-service rules.
Mentor travel links, profile commitments, and digest highlights follow the
trip-details read permission; calendar feeds retain their separate access rules.

### Travel Models
- **`TravelEvent`**: Destination, `start_date`, `end_date`, optional organization-local `start_time`/`end_time`, optional signup deadline, location, permission form, and independent `has_organized_travel`, `needs_hotel`, and `requires_departure` settings. Competition classification is separate from those travel settings, so a local competition can still collect attendance responses and retain normal guardian approval. When organized travel is off, departure choices are hidden and no departure is required; previously saved departures and traveler assignments are retained. Itinerary descriptions accept formatted TipTap content; page rendering sanitizes rich HTML while preserving legacy plain text, and calendar feeds convert rich descriptions to plain text. Events marked as competitions collect explicit student attendance responses; legacy events remain untimed unless times are entered.
- **`TravelDeparture`**: Specific bus/flight departures and departure times.
- **`TravelCostOption`**: Activities and associated per-traveler costs. Required options are included for every signup; optional options can be preselected for new signups. Changing a default does not alter existing signup selections or charges.
- **`TravelSignup`**: Student registration (`status`: `interested` → `approved` / `declined` / `withdrawn`). Approval posts the approved total to the student's program balance; the approving parent and the user who recorded the approval are stored separately.
- **`TravelSignedPermissionForm`**: Encrypted signed upload tied to the signup and the version of the blank form. Each upload is retained until the trip is deleted.
- **`TravelMentorSignup`**: Mentor registrations with `is_driver` flag and departure choice.
- **`TravelParentChaperoneSignup`**: Parent chaperone roster.
- **`TravelCompetitionRSVP`**: Explicit `Attending` / `Not attending` response for competition attendance, independent of guardian approval and parent chaperone status.

Competition responses can be entered by the active student, a linked local
guardian, or a Lead Mentor. The event roster shows only students with a recorded
response; Lead Mentors can update those responses or record one for an active
student in the program. A new `Attending` response creates or reactivates the
student's travel signup as pending guardian approval, while `Not attending`
withdraws an active signup and clears any associated charge. Neither response
approves travel or replaces a required signed form. Chaperone attendance remains
a separate adult role/signup.

For other trips, a linked guardian can sign up an active, non-graduated child
with an active enrollment owned by the same organization, even when the child
has no login or email address. Guardians can edit that child's choices before
the deadline, withdraw an existing signup, and rejoin a withdrawn signup while
eligible and before the deadline. Withdrawal remains available if enrollment
later ends. These actions do not approve travel or upload a signed form; a
declined signup must be reconsidered through the separate guardian decision.
Competition signups continue to use attendance responses.

Event start/end times are optional and interpreted in the organization's
configured time zone; calendar feeds retain all-day entries when no times are
set. A signup deadline is also optional and displayed in organization-local
time. After it passes, students, guardians, mentors, and chaperones cannot create
a new self-signup; Lead Mentors may add attendees, and existing guardian approval
and withdrawal actions remain available. A closed deadline is a cutoff, not an
approval deadline.

Students and guardians cannot edit their existing travel choices after the
signup deadline; Lead Mentors retain the ability to make those edits. This
applies to the self-service edit endpoint as well as the roster UI.

Family notices are limited to changes that affect trip plans, the permission
form, or an individual signup's choices or amount. Editorial itinerary changes
and cost-option restructuring do not trigger notices when a student's choices
and total are unchanged. A lower amount is reported without reopening existing
guardian approval; an increase, same-total activity selection change, or
departure change reopens approval for the affected signup. Decisions compare
the current balance rather than a historical approved total, so a later
unrelated edit does not repeat a prior decrease notice.

Departure and cost-option editors and event-list rosters are scoped to the
resolved organization, and signup POSTs accept only departures owned by that
organization. Mentor and parent signup profiles and their adult-student
eligibility relationships must also belong to that organization. Existing
mismatched links are hidden from tenant rosters and are not changed or notified;
signup conflicts are left for separate review.

Current trip travelers and Lead Mentors can view the trip's room chart and
emergency contact page; only Lead Mentors can change the hotel room count or
assign room numbers. The pages use tenant-scoped active student signups and
local mentor and parent-chaperone signups, deduplicating adults who hold both
roles. Room edits lock the trip and its current signups, reject stale or
foreign-traveler fields and out-of-range room numbers, and write a
`TRAVEL_ROOM_ASSIGNMENTS_UPDATED` audit event without contact details. For
non-student travelers and Lead Mentors, emergency contacts include active
students, their linked local parents or guardians, and signed-up local mentors
and chaperones. Student viewers see only signed-up mentor contacts; they do not
see student, parent/guardian, or parent-chaperone-only contact details. Lead
Mentors are labeled as such in traveler roles. This trip-only directory
intentionally includes contact details even when student directory sharing is
opted out; it must not be used as a program-wide directory.

Hotel planning is independent of organized travel. Lead Mentors first save the
number of rooms, then assign each student, mentor, or parent chaperone to one of
those numbered rooms. The chart lists empty rooms and unassigned travelers; room
numbers can be recorded separately for each numbered room and are visible to
travelers alongside the chart. Room planning is hidden when an event does not
need a hotel. Turning hotel planning off does not delete the room count, saved
room numbers, or assignments. Emergency contacts remain available to current
event travelers whether or not the event has organized travel or needs a hotel.

Lead Mentors can assign or change a mentor signup's departure. The signup and
departure must belong to the active organization and the departure must belong
to the signup's event; a no-op preserves the existing signup.

Lead Mentors can also change an active student signup's optional cost choices.
Submitted options are restricted to the signup's event and organization, and
required costs are included automatically. Cost changes use the same approval,
tracked-charge, audit, and family-notification behavior as student choice
updates; an unchanged selection does not reopen approval or send a notice.

Student signup transitions lock the event before locking and reloading the
tenant-scoped signup. Rejoin, withdrawal, guardian decline, and decision undo
recheck the current state under those locks. The Django admin exposes travel
records only as read-only to platform superusers outside tenant context; it is
not a supported path for creating or changing travel data.

Students can update the departure and optional cost selections on their own
active signup. An actual change returns an approved signup to pending guardian
approval, recalculates a tracked balance charge, and notifies the student and
eligible local guardians after the update commits. No-op edits preserve approval
and do not send notices. Lead Mentors can reassign an active student's departure;
an approved signup returns to pending guardian approval while retaining its
balance charge and current signed form. The student and eligible local guardians
receive an after-commit notice asking them to confirm the new departure.

Editing a selected departure's details also reopens approval for approved
signups assigned to that departure. The current charge and signed form are
preserved; the approval snapshot is cleared and the transition is audit logged.
General event-change notices go to active pending and approved families and
signed-up adults. Each family receives its own message, including any
signup-specific cost or departure change, so another student's amount or choices
are not disclosed.

Trip deletion is refused before audit logging if a foreign-owned departure,
cost option, or signup would be deleted or changed. This includes foreign
signups attached to a local departure or cost option; the trip and all linked
records are preserved for review rather than detached or reassigned.

### Parent Approval Workflow & Notifications
- Students submit initial sign-ups (`interested`).
- A linked parent/guardian makes the approval or decline decision. A Lead Mentor may record that parent's explicit in-person approval or decline, change an existing decision, or reopen it from the student's Edit dialog or the event roster's bulk editor; the selected adult must be a linked local parent, and every staff-recorded change requires the parent's explicit in-person confirmation. Regular mentors cannot use this staff action. Approval records distinguish the parent from the staff user who recorded it, and each changed decision sends its usual notice. Bulk edits apply trip choices or parent decisions per student, and do not combine both actions for the same student in one submission.
- When a permission form is attached, staff must confirm that the parent reviewed it before recording an approval. Re-approving a prior decision requires this acknowledgment again. This acknowledgment does not replace the required signed permission-form upload.
- Parent self-service approval and decline remain restricted to the student's linked parent/guardian (`_ParentSignupActionView` verifies the relationship).
- State-transition notification functions live in `travel/services.py` (`notify_signup_created`, `notify_signup_approved`, `notify_signup_declined`). Signup and selected costs commit atomically before notices are sent. Family members are sent separate messages so one recipient failure does not prevent attempts to notify others; failures are logged without addresses or personal details, and uncertain sends are not automatically retried.
- Direct signup and adult-notice helpers fail closed when signup, event, program, participant, or departure organization ownership is inconsistent; guardian recipients are additionally restricted to the event organization.
- When a trip is edited, students with pending or approved sign-ups, their eligible local guardians, and signed-up local mentors and parent chaperones receive an email listing changed trip fields, departures, and costs when an address is available. Adult recipients must have login enabled and email updates opted in; inconsistent organization or departure ownership is excluded. Family messages are individual and can include only that signup's private cost and departure details.
- If an edit changes a student's computed total, the current balance charge is updated immediately, the approval snapshot is cleared, and the signup returns to pending guardian approval. An after-commit family email shows that student's previous and current totals; other attendees do not receive the individualized amount. Edits that do not change the total or selected departure preserve approval. Charge changes and departure-triggered reapproval are audit logged.
- Email templates must not rely on `request` context; they direct users to log in directly to the portal.

Lead Mentors see each active signup's outstanding parent approval, signed form,
and required departure. The roster's `Cost` column shows the current total and
included items (required costs plus selected optional costs), rather than the
historical approval snapshot. The edit modal distinguishes automatically
included required options from selected and unselected optional options, and the
missing-items column identifies signups awaiting parent approval. Linked local
guardians and Lead Mentors may upload signed forms. Students and their linked
local guardians can download forms only for the student's own signup; Lead
Mentors can download all forms in their organization, while regular mentors
cannot access signed files. Uploading is separate from approving the current trip
choices. A previously acknowledged form does not need acknowledgment again on
reapproval if its signed upload is still current. Replacing the blank form
requires a new signed upload, but does not automatically revoke the current
approval. Approval submits a signed snapshot of the displayed choices, prices,
and form version; a stale page must be reloaded before it can be approved. Signed
files are encrypted and stored
under the protected `private/` prefix. PDF, JPEG, and PNG uploads are limited to
10 MB.

Travel readiness is shown as separate guardian-approval, signed-form, and
departure statuses on family views, the dashboard, and the lead roster. A form is
current only when its upload matches the event's current form version; a replaced
form is shown as out of date. Forms and departures that are not required are
explicitly marked optional/not required. Only active signups count toward the
lead's ready and outstanding totals. “Complete” means these tracked requirements
are met; it does not mean fees are paid or that other untracked arrangements are
complete.

Each successful signed-form upload sends the student and eligible local
guardians a receipt notice. Uploading does not approve the current cost or travel
choices; a guardian must explicitly confirm those choices. Event cancellation
notices are sent after the deletion commits to pending and approved families and
signed-up mentors/chaperones, and do not contain a link to the deleted event.

`python manage.py send_travel_reminders --dry-run` previews due reminder messages
for all active organizations without sending or claiming them. Add
`--organization <subdomain>` to select one active organization; `--limit` applies
per organization. The reminder command
sends one combined family email for outstanding approval, signed-form, or
departure actions three days after signup and seven days and one day before the
selected departure (or event start when no departure is selected). Trigger dates
use the organization's configured time zone. Claims and delivery outcomes are
stored in the tenant-scoped `TravelReminderDelivery` ledger; uncertain sends,
interrupted claims, and signups with no eligible recipients are not automatically
retried. Leads see missing eligible guardian contact and unresolved reminder
outcomes on the roster. The command is not scheduled automatically; operators
must separately review tenant email settings and dry-run counts before arranging
a daily schedule.

Lead Mentors can confirm a manual reminder for one upcoming trip. It contacts
eligible students and guardians with outstanding approval, required forms, or
departure choices regardless of the automatic timing. A separate ledger claim
allows at most one manual attempt per signup per organization-local day, including
failed or uncertain attempts; check the roster and email history before following
up. Manual reminders do not consume automatic triggers, so an automatic reminder
may still be sent on the next day.
The trip page shows Lead Mentors the most recent reminder accepted for delivery,
whether manual or automatic, in the organization's time zone. Uncertain and
failed attempts are excluded; the timestamp does not guarantee final delivery
or indicate that every family received a reminder.

The reapproval migration resets approved signups with a permission form, including
past trips, and preserves their existing balance charges. It records the previous
approval details for review; inconsistent cross-organization records are not
changed. It sends no notification. Families can approve past trips from the travel
page. Reversing this migration is refused when snapshots exist, because a later
trip change can make the original approval invalid. Plan a backup and manual
review before deployment; pause trip writes while the migration runs.

Deleting a trip or its program queues signed-file deletion after commit. Failed
deletions remain in the tenant-owned cleanup queue; operators may retry using
`python manage.py retry_signed_permission_cleanup --organization-id <id>` after
reviewing the target environment and receiving any required operational approval.
Deleting a student or signup is blocked while signed travel forms exist. Storage
origins and proxies must continue to deny public access to the `private/` prefix.

### Parent Chaperone and Mentor Signups
- Any parent with at least one active student in the program can self-register as a chaperone (`TravelParentChaperoneSignup.eligible_adults(program)`).
- Lead Mentors can add or remove chaperones via `TravelParentChaperoneStaffForm`.
- Lead Mentors can add active mentors from their organization to a trip, change their departure, and remove mentor signups; mentor candidates, departure choices, and roster lookups are scoped to that organization, program, and event.
