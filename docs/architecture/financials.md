# Program Fees, Payments, and Sliding-Scale Financials

This document details the financial architecture including program fees, payment tracking, balance calculations, fee assignments, and sliding-scale fee assistance.

## Financial Models & Core Relationships

### `Program`
The central operational entity that defines active terms, fee schedules, feature flags, and student enrollments.

### `Fee` (`programs/models/fee.py`)
Represents a cost associated with a program (e.g., registration fee, kit fee, competition fee).
- **Applicability & Assignment**: Applicability to students is managed directly on the fee create/edit form (`FeeForm` in `programs/forms.py`) via the `students` multi-select field (restricted to `active_students_in_program`).
  - **All Students**: Leaving the `students` selection empty means the fee applies to all active students in the program.
  - **Specific Students**: Selecting students creates `FeeAssignment` rows that restrict the fee only to those assigned students.
- **Parent Notifications**:
  - Controlled by `notify_fee_parents()` in `programs/signals.py`.
  - When creating a fee via `ProgramFeeCreateView`, notifications are sent only to parents of the fee's applicable active students (signals are temporarily suppressed during save and `notify_fee_parents()` is invoked once after fee assignments are created).

### `Payment` (`programs/models/finances.py`)
Records a payment made by or on behalf of a student toward their program account:
- Linked to `Student` and `Program`, not to an individual `Fee` or travel event.
- Stores amount, payment date, method, notes, and recorded-by metadata.

---

## Sliding-Scale Fee Assistance (`SlidingScale`)

`SlidingScale` provides percentage-based financial discounts tied to a **Student** (not a single program).

### Multi-Program Scope
- An approved, active sliding scale record (`status="approved"`, non-expired) automatically applies to all fees across **all programs** in which the student participates.
- Balance calculation helpers in `programs/utils/balances.py` (`get_active_sliding_scale()`, `get_sliding_scale_for_program()`, `get_student_balance_data()`) factor the discount into total dues across enrollments.

### Workflow & Review
1. **Application**: Parents apply from the Payments portal page (`sliding_scale_apply`), providing household size, AGI data, and optional `TaxForm` documentation.
2. **Review & Decision**: Lead Mentors review submissions via `sliding_scale_review_list` / `sliding_scale_review_decide`.
3. **Document Auto-Deletion**: Same-organization `TaxForm` files are automatically deleted upon decision to protect sensitive financial records. Foreign-owned or mismatched forms are preserved for review; parent withdrawal is refused if deleting the application would cascade into a foreign-owned form.
4. **Configuration**: Sliding-scale recommendation formulas (base income thresholds and household multipliers) are configured in the singleton `SlidingScaleSettings` model via Portal Settings → Sliding Scale tab.

Parent applications and withdrawals require the student, parent profile,
relationship, sliding-scale record, and tax forms to be consistent with the
resolved organization. New scales and tax forms explicitly inherit that owner.
Review queues and email notifications include only same-organization students,
programs, fees, and related records; inconsistent records are left unchanged and
do not contribute foreign details to local notices.

---

## Balance Calculations & Exports

### Monthly Balances & Background Statements
- Balances are computed per student by summing applicable fees and validated travel charges, minus active sliding-scale discounts and recorded payments.
- Statement generation and emailing:
  ```bash
  python manage.py send_monthly_balances --all-balances --days-back 30
  ```
- Balance sheets can be exported and emailed directly by Lead Mentors via `ProgramEmailBalancesView`.
- Program balance sheets show the total balance and a separate past-due amount; manual
  balance emails can be restricted to students with a positive past-due amount.
  A charge becomes past due after its due date; undated fees are not past due,
  and travel charges use their travel fee due date or trip start date. Program
  payments reduce past-due charges first. The applicable sliding-scale discount
  is rounded using the existing statement rule; the past-due amount is capped
  at the nonnegative total balance to account for rounding across charges.

### Travel Charges

Travel fees are per traveler and are not represented as ordinary `Fee` rows, which could charge every enrolled student. A guardian's approval posts that signup's approved total to the student's program balance using its effective date, so the existing sliding-scale and payment calculations apply. If a trip edit changes an approved student's total, the revised charge applies immediately while the signup returns to pending approval; the student and eligible guardians receive a private notice with the old and new totals. A decline, withdrawal, or trip deletion removes the travel charge without changing recorded payments.

The Lead-Mentor travel roster shows the posted charge for each active signup and
the student's current program balance. Because payments are recorded at program
level rather than assigned to a specific fee or trip, this status cannot identify
which individual charge a payment covered; it reports whether the overall
program account has a balance due. Inconsistent financial ownership makes the
status unavailable for review rather than displaying a potentially incorrect
balance.

New travel fee options are required by default. The migration marks existing options optional and backfills non-null approved totals only when signup, student, trip, and program ownership is consistent. Missing amounts and mismatched records are left unchanged for review. Before deployment, review existing ordinary program fees for duplicate historical trip charges; the migration does not attempt to reconcile them automatically.

Manual balance emails use the request organization for program and active-student selection, guardian relationships, sender identities, and branding. Choice labels, previews, and sent statements share a tenant-validated calculation. If a fee, fee assignment, enrollment, payment, or applicable sliding scale has inconsistent ownership or applicability, the affected statement is unavailable and is not sent; an authorized operator must review the records. Foreign contacts and enrollments are excluded, and no fixed debugging BCC is added.

The monthly job processes all organizations but sends a separate statement for each eligible program in the student's own organization. By default, positive balances and programs with recent activity are included; `--all-balances` also includes older paid-off programs. Mismatched enrollments are excluded and flagged, while inconsistent financial records block the affected program statement without blocking other valid programs. Guardians and their relationships must belong to the student's organization. Warnings and command summaries omit family identities and amounts; no records are repaired automatically.

Balance emails use saved organization branding or a Momentum fallback. The shared sender and reply-to remain deployment-configured and must be verified for Momentum before use. Monthly emails include the organization's validated payment instructions and optional HTTP(S) online destination from `OrganizationSettings`; Lead Mentors manage these values in Portal Settings → Payment Instructions. Empty instructions use a neutral program contact message, and no organization's payment details are inherited by another. Each organization must enter and verify its own directions after release; the former GoS check details and global online destination are not fallbacks. Other finance views remain outside this statement boundary and require their own isolation review.

Program fee management, balance sheets, and dues lists must resolve programs and students within the request organization. Fee assignment choices require a same-organization active enrollment, and fee assignment changes do not mutate inconsistent foreign-owned rows. Balance views use the tenant-validated calculator; inconsistent financial ownership makes the affected balance unavailable, and dues totals are withheld when an enrollment or displayed balance cannot be verified safely. Sliding-scale tax-form reads and deletions require the tax form, sliding-scale record, and student to belong to the current organization. Missing tenant context fails closed.

Fee-added and payment-recorded notifications are sent only when the fee,
program, student, and active enrollment ownership is consistent. They use only
the owning organization's validated payment guidance and optional HTTP(S)
destination from `OrganizationSettings`; when instructions are blank, the
email asks the parent to contact the lead mentors. These notices use saved
organization branding or a neutral Momentum fallback, and do not inherit
another organization's payment details. Sliding-scale reviewer notices go
only to active Lead Mentors with usable local profile contact email addresses
in the scale's organization; they contain a generic review notice and no
student or household financial details. There is no global reviewer-email
fallback. Parent submission and decision notices retain their useful local
content and use the owning organization's branding.
