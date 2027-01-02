# Billing

Usage tracking, estimates, agreement acceptance, discounts and statements exist.
Nothing is charged or collected: there are no invoices or payments.

## Monthly student counts

`billing.StudentMonthCount` holds one row per organization, calendar month (in the
organization's time zone) and student.

- A student is counted when they have an active enrollment. `in_running_program`
  additionally records that they were not graduated and the program was running.
  Each plan chooses which of the two it counts.
- Rows are written when an enrollment is saved or deleted. The daily
  `record_student_counts` command picks up students continuing into a new month,
  changes that don't touch an enrollment (such as a program starting), and any
  failed writes. A failure never blocks the enrollment change.
- Counts only go up within a month. An enrollment added by mistake and then
  removed still counts.
- Merging students combines their current-month rows; earlier months are unchanged.
- `student_id` is deliberately not a foreign key, so history survives student
  deletion. Rows store no names or other personal details.
- Code that changes enrollments with `QuerySet.update()` or `bulk_create()` skips
  the immediate recording and relies on the daily command.

Superusers see recent counts on the Platform Admin organization page.

## Plans and assignments

- `BillingPlanVersion` moves from draft to published to archived. Only drafts and
  their `BillingTier` rows can be edited; change prices by copying a plan. The
  lock is enforced in `BillingTier.save()`/`delete()`, so bulk queryset writes
  must not be used on tiers.
- A count may exceed a tier's limit by less than the plan's grace percentage
  (with 10%, a limit of 30 covers 32). Zero students falls in the smallest tier.
  Counts above the largest tier have no estimate and need a custom price.
- `OrganizationPlanAssignment` applies a published plan from a given month until a
  later assignment. Assignments can't be added or removed for past months.
  Archiving a plan does not affect existing assignments.
- Estimates are computed on each view, not stored.

Superusers manage plans under Platform Admin > Billing Plans and assign them on
the organization page.

## Agreements and acceptance

- `BillingAgreement` follows the draft, published, archived cycle. Published
  wording can't be edited or deleted; copy it to change it.
- An assignment may name a published agreement. The team's Lead Mentors then see
  a site-wide banner until one of them accepts. Nothing is blocked or redirected.
- Only that team's Lead Mentors can accept. Superusers and impersonated sessions
  cannot.
- `AgreementAcceptance` is immutable and records who, when, the agreement digest
  and the prices and discount shown. A new plan version or agreement needs a new
  acceptance.
- Service starts on the first 1st of a month on or after acceptance, and not
  before the assignment's start. There are no partial months.
- The banner reads `Organization.billing_acceptance_pending` so it costs no query
  on other pages. Signals on assignments and acceptances keep it current, and the
  billing pages correct it after a month rollover. Bulk writes skip the signals.

## Discounts

`OrganizationDiscount` takes a percentage or dollar amount off for a run of
months. One applies at a time, totals never go below zero, and discounts that
have started can't be removed.

## Statements

- Platform Admin > Statements > Close month writes a draft for each team that had
  a plan in a completed month (in the team's time zone). Closing again
  recalculates drafts.
- Releasing shows a statement to the team's Lead Mentors. Released statements
  can't be changed, deleted or withdrawn.
- A count above the largest tier needs a custom amount at release.
- Statements say no payment is required. They are not invoices or receipts, and
  are written whether or not the team has accepted; the platform list shows the
  accepted service start.

## Audit

Changes to plans, assignments, discounts, agreements and statements, and each
acceptance, are written to the audit log. Platform Admin changes have no
organization on the log entry; acceptances are attributed to the team.

## Team billing page

Admin > Billing is limited to that organization's Lead Mentors (which includes
superusers). Without a plan it says there is none. With one it shows the current
estimate, the counted students, past months and a printable estimate without
student names. It also lists released statements and accepted agreements.
