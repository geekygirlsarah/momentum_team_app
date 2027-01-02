# Student and Adult Data, Relationships, Merging, and Exports

This document details models and workflows for Students, Adults, parent-student relationships, merging records, active student scoping, and exports.

## Core Models & Naming Conventions

### Student Model (`programs/models/student.py`)
- **Name Fields**: `legal_first_name` (required), `preferred_first_name` (optional), `last_name`.
- **Display Properties**:
  - `display_name`: Returns `preferred_first_name or legal_first_name` + `last_name`. **Use `display_name` everywhere for UI presentation.**
  - `full_name`: Backward-compatible alias for `display_name`.
- **Linked User Account**:
  - The public portal `StudentForm` never includes the `user` ForeignKey (to prevent accidental nullification upon form save).
  - Linked accounts can only be managed via Django Admin using `AdminStudentForm`.
  - When a graduated Student and an alumni Adult in the same organization
    share a linked User, saving either profile preserves the User's current
    active state and synchronizes its display name from the Adult. This does
    not reactivate an inactive account; review and reactivate it through the
    authorized account workflow if needed. Other profile combinations retain
    their existing synchronization behavior.
- **Encrypted Medical Fields**:
  - `allergies`, `dietary_restrictions`, `medical_notes` use symmetric encryption.
  - Medical data is gated under the `"health_medical"` permission section (`ProgramMedicalInfoView` lists active students with non-empty medical info).

### Adult Model (`programs/models/adult.py`)
- Unified model for Parents, Mentors, Volunteers, and Alumni.
- Shares the same name fields (`legal_first_name`, `preferred_first_name`, `last_name`) and `display_name` property.
- Roles are designated by boolean flags (`is_parent`, `is_mentor`, `is_alumni`, `is_volunteer`).

### Incomplete application profiles

`Student` and `Adult` have an `is_incomplete_application_profile` lifecycle
flag. It defaults to `False`, so existing profiles retain current behavior.
Their ordinary `objects` managers exclude incomplete profiles; use the
organization-scoped `all_objects` manager only for internal lifecycle checks
that explicitly need drafts. Enrollment and adult-student relationship managers
also exclude rows with an incomplete endpoint, and the primary/secondary
contact properties return no contact for an incomplete student or guardian.

Incomplete profiles cannot be linked to user accounts, enrolled in programs, or
given live guardian relationships through model save paths; account-link
constraints enforce the same rule in the database. The application wizard does
not create or update these profiles yet. Do not treat this foundation as an
active profile-writing workflow or create application drafts through ordinary
profile forms.

Each Student and Adult also has a `profile_revision` counter initialized to 1;
existing-row saves lock the profile row and increment it, including partial
updates. Existing relationship-row saves similarly increment their own
`revision`. Application identity and relationship proposals snapshot these
values to detect intervening edits; the counters do not grant edit permission or
apply proposal changes.

---

## Student ↔ Adult Relationships & Contact Properties

Student-Adult relationships are stored in the through-model `AdultStudentRelationship` (`Student.adults` / `Adult.students`).

- **Primary & Secondary Contacts**:
  - Stored as ForeignKeys to `AdultStudentRelationship`: `primary_contact_relationship` and `secondary_contact_relationship`.
  - `Student.primary_contact`, `Student.secondary_contact`, `Student.primary_contact_id`, and `Student.secondary_contact_id` are **compatibility properties with setters** that synchronize the through-record pointers.
  - **Query Invariant**: When filtering querysets by primary/secondary guardian, always filter via the relationship FK (e.g. `primary_contact_relationship__adult=...`), never the compat property name.

Student and adult detail/edit views must scope the profile lookup, relationship choices, and related enrollments, documents, and background checks to the request organization. Relationship writes must validate that both endpoints and the relationship row belong to that organization; inconsistent foreign-owned rows are not exposed or modified. A missing organization fails closed.

Parent directories, emergency-contact lists, and mentor relationship controls
apply the same rule to every `AdultStudentRelationship`: the relationship, the
adult, and the student must belong to the request organization. Primary and
secondary contact compatibility properties return no contact for an
inconsistent link.

Legacy `School` records belong to an organization; `NCESSchool` is the shared
reference catalog. The portal student form clears the legacy school link when
saving an NCES match, homeschool choice, or an unlisted school name. Homeschool
is a separate indicator, not an inferred school name; old names remain unchanged.
Django admin instead permits
platform admins to edit these fields independently, with legacy school choices
limited to the student's organization. For reconciliation, select a legacy
school and clear both the NCES match and unlisted school name; students with
either value populated or marked homeschooled are preserved rather than matched.

The `find_disassociated_parents` maintenance command scopes Adult matching to
the converted application's organization and validates the application's
organization, converted Student, optional Program, all relevant relationship
rows, and primary/secondary contact pointers before recovery. Foreign lookalikes
and inconsistent ownership links are generic manual-review outcomes; the report
does not reveal foreign identities, and `--fix` does not repair mismatched rows
or replace existing contacts. Safe local fixes recheck records transactionally
and explicitly assign the application organization to each new relationship.

---

## Active vs. Inactive Students Scoping

A student is considered inactive if marked `graduated=True`, or within a program if their `Enrollment.active` is `False`.

### Standard Query Helpers (`programs/utils.py`)
Do not construct inline `graduated=False` filters. Use the standard helpers:
- `active_students()`: Global list of non-graduated students.
- `active_students_in_program(program)`: Active enrollments (`Enrollment.active=True`) and non-graduated students within a specific program.
- `students_in_running_programs()`: Students with active enrollments in any currently running program (`Program.status == "Active"`).

### Deactivation vs. Deletion
On program detail rosters, student membership is toggled rather than deleted:
- "Mark Inactive": `ProgramStudentDeactivateView` (`program_student_deactivate`) sets `Enrollment.active = False`.
- "Reactivate": `ProgramStudentActivateView` (`program_student_activate`) sets `Enrollment.active = True` (hidden for graduated students).

### Program Groups
`Group` is a program-specific label for organizing students. An `Enrollment`
can belong to multiple groups; assignments are scoped to the enrollment's
program and organization. The separate `Team` assignment remains unchanged.
Legacy Crew and SubTeam records are copied into Groups by the data migration;
the legacy enrollment fields remain in the schema during the transition.
Enrollment Group membership changes are recorded as `ENROLLMENT_CHANGED` audit
events with before-and-after Group IDs, including bulk assignment and removal.
Groups are managed on each program's Groups page; Portal Settings retains a
program chooser. Mentor access is controlled independently of assignment access
by the Programs - Groups permission, and deletion is Lead Mentor-only.

---

## Merging Duplicate Records

Merging helpers in `programs/utils/merges.py` handle deduplication atomically while preserving historical links and audit trails.

Merge forms and their displayed relationship data are scoped to the current request organization. The merge helpers independently require saved keep/source records from the same organization and validate the ownership chain for related records before transferring or deleting anything. If a relationship, financial, attendance, travel, document, or other merge-related row is inconsistently owned, the operation is rejected without partial changes. A missing organization provides no merge choices and cannot be used to perform a merge.

The `find_duplicate_parents --fix` maintenance command groups candidates only
within one organization and uses the same ownership-validated parent merge
helper. Cross-organization lookalikes are never combined; inconsistent related
records cause the entire duplicate group to be skipped for manual review.

Deleting a `ProgramDocument` is also blocked before audit logging when its
student or application submissions include foreign-owned records, avoiding a
cascade into another organization. A document with only local submissions keeps
the existing deletion workflow.

Alumni matching and conversion use the student's organization: only adults in that organization can be matched, and a newly created alumni adult is explicitly owned by it. A foreign-owned adult already linked to the student, or a matching adult linked to a different student, blocks conversion rather than being relinked across organizations.

Both merge helpers lock the two records first and refuse with
`MergeLoginConflict` when both have a linked login account: moving only one
account would leave the other with its verified addresses, groups, and
memberships but no profile. Those accounts are merged or retired from the
Platform Admin account tools instead. Callers may pass
`expected_revisions=(keep, source)` profile revisions; a change since then
raises `MergeStale`. Each result reports `login_moved` when the source's
account moved to the kept record.

The tenant `student_merge` and `parent_merge` pages are two-step: choosing
records shows a side-by-side preview (including a warning when a login account
will move and when names differ), and only a confirmed POST carrying the
previewed revisions merges. A stale or two-login request re-renders without
changing anything. The audit note records when a login account moved.

### Student Merge (`perform_student_merge`, `student_merge` view)
Merges duplicate student records into a target record:
1. Re-links all `AdultStudentRelationship` rows and preserves primary/secondary contact assignments.
2. Fills missing profile, demographic, contact, and medical information using `carry_over_missing_fields`.
3. Transfers the source's user account via `transfer_user_account()` (`programs/utils/accounts.py`) when the kept record has none; refuses when both have one.
4. Moves all related data: enrollments, fee assignments, payments, signed documents, clearances (`BackgroundCheck`), sliding-scale applications, RFID cards, attendance sessions/events, daily presence records, digital sign-outs, applications, outreach signups, and badges.
5. Deletes the source student and logs `AuditEvent.RECORDS_MERGED`.

### Parent / Adult Merge (`perform_parent_merge`, `parent_merge` view)
Merges duplicate adult records:
1. Transfers student relationships and emergency contacts.
2. Fills missing profile and contact fields (preferred name, college/employer, mentor Andrew ID, photo).
3. Merges role flags (`is_parent`, `is_mentor`, `is_alumni`, `is_volunteer`).
4. Transfers the source's user account when the kept record has none (refusing when both have one) and moves background checks, mentor agreement acceptances, outreach mentor signups, RFID cards, and attendance sessions.
5. Deletes the source adult and logs `AuditEvent.RECORDS_MERGED`.

---

## Roster Exports (`ProgramStudentExportView`)

Students can be exported to Excel (`.xlsx`) or CSV (`.csv`) via `/programs/<id>/roster/export/`:
- **Non-Lead Mentor Export**: Active, non-graduated enrollments with standard name and grade columns only; requested optional groups are ignored.
- **Lead Mentor Export**: Includes all program enrollments, including inactive or graduated students. The modal lets each column be selected independently; name, grade, active status, student and guardian contacts, and balance columns remain checked by default to preserve the previous modal output.
- **Individual columns**: The choices include first and last name, grade, active status, student email, phone, school and graduation year; each parent/guardian's names, relationship, email, phone and email-update preference; each balance value; legal and preferred first names; T-shirt size; each mailing-address field; and each contact preference.
- **First Name** uses the preferred first name when present, otherwise the legal first name. The optional legal and preferred first-name columns are separate and do not replace the display-name column.
- Existing `?groups=` links remain supported and expand to the same individual columns. Non-Lead Mentors continue to receive only the basic name and grade export; Lead Mentors retain the existing all-enrollment roster behavior.
- Medical fields are not included. User-entered legal/preferred name, T-shirt, and mailing-address values are escaped against spreadsheet formula interpretation.
- Implementation uses `export_csv_response()` and `export_xlsx_response()` from `programs/utils/spreadsheets.py`.

---

## School Districts & Carpool Geocoding

### SchoolDistrict
- Canonical school districts (e.g., "North Allegheny School District").
- `School.district` is a nullable ForeignKey (`on_delete=SET_NULL`), allowing districts to be deleted without removing schools.
- Managed by Lead Mentors under `/schools/districts/`.

### Address Geocoding (`AddressGeocode`)
- Normalized address coordinates are cached in `AddressGeocode` (`programs/utils/geocoding.py`).
- Program Carpool Map (`ProgramStudentMapView`) displays markers for students with `directory_consent=True`.
- Pre-populate cache via `python manage.py geocode_student_addresses --retry-missing`.
