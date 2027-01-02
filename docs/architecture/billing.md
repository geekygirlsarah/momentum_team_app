# Billing

Only usage tracking exists so far: there are no plans, prices, charges or payments.

## Monthly student counts

`billing.StudentMonthCount` holds one row per organization, calendar month (in the
organization's time zone) and student.

- A student is counted when they have an active enrollment. `in_running_program`
  additionally records that they were not graduated and the program was running.
  Which of the two is billable is not yet decided.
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
