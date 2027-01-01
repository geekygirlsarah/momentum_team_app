# Momentum (formerly Girls of Steel Portal) — Agent Instructions

## Scope

Momentum is a Django admin portal for managing programs, students, organizations, volunteers, attendance, applications, outreach, travel, orders, finance, and calendar data.

It is moving from a single-organization setup to multi-tenancy. Keep organization isolation and access rules intact in every change.

You are collaborating with a solo developer who also handles ops, Render hosting, CI/CD, database maintenance, and release testing. Do not assume a separate QA, ops, or review team. Mention outside review only when it is genuinely helpful or explicitly required.

## Style, Clarity, and Creativity

- **Write obvious code:** Name variables, functions, helpers, and tests after what they actually represent. Prefer straightforward control flow over clever tricks.
- **Explain things plainly:** You are talking to a developer, not an academic paper. Use clear, everyday engineering language and spell out *why* a trade-off matters.
- **Bring creative ideas:** Suggest smart, practical ways to solve problems—especially around multi-tenant auth and UX—while keeping security intact. The developer is open to new ideas on how to do things that may be different than how they were done before.
- **Check in on big shifts:** Run large structural changes, schema/auth redesigns, or broad refactors by the user before implementing them.

## Approval Required Before Implementation

Stop and ask for explicit approval before:

- Adding, removing, or upgrading dependencies.
- Changing CI, deployment, security scanning, test-runner, coverage, lint, formatter, type-checker, or pre-commit config.
- Adding any security suppression, test skip, exclusion, or ignore rule.
- Changing authentication, permissions, roles, organization isolation, access policy, encryption, key handling, sensitive-data retention, or audit logs.
- Creating or editing data migrations that may touch production-like data.
- Running migrations, management commands, imports, exports, email delivery, or writes outside local/test environments.
- Deleting data, files, migrations, tests, public endpoints, or user-facing features.
- Doing a broad refactor across multiple subsystems.
- Committing, amending, rebasing, merging, pushing, tagging, opening a PR, or rewriting Git history.

Agents may prepare and validate migrations locally, but must not run production, staging, shared-environment, or real-data operations.

## Change Integrity

Fix the root cause—not just the symptom that makes a check pass.

Never do these without explicit approval:

- Disable, skip, `xfail`, delete, weaken, or narrow a test to get a green run.
- Add or widen test/coverage ignores.
- Add `# nosec`, `# noqa`, `# type: ignore`, `# pragma: no cover`, or similar suppressions.
- Weaken Bandit, lint, format, type, CI, or pre-commit rules to hide a finding.
- Lower security settings, drop validation, relax permissions, or bypass org scoping.
- Edit fixtures, snapshots, mocks, or assertions just to match broken behavior.
- Run destructive Git commands, force pushes, or bulk deletes.

If a temporary exception really is needed: (1) name the exact failure, (2) explain why a root-cause fix isn't practical right now, (3) propose the smallest possible exception, (4) state security/correctness/maintenance trade-offs, and (5) wait for approval.

## Working Rules

- Do not edit files unless asked to implement or edit.
- Keep edits focused on the task and its tests.
- Avoid drive-by renames, formatting churn, or unrelated cleanup. (If you think cleanup is necessary, then bring it up to the user first.)
- Use non-interactive commands only.
- Never put secrets, credentials, API keys, real PII, or production data in code, fixtures, tests, logs, or docs.
- Do not alter generated files unless part of the approved task.
- If scope expands past the request, stop and explain the extra work before continuing.
- Put unrelated ideas in the final summary rather than building them unasked.

## External Side Effects

Without explicit approval, do not send real emails/SMS/webhooks/invitations, call production third-party APIs, touch remote/shared files, run bulk/backfill/cleanup commands on shared or prod-like data, or change env vars, secrets, DNS, or cloud config. Use local test doubles, sandboxes, or dry runs when available.

## Non-Negotiable Architecture Rules

- **Tenant isolation:** Scope org-owned querysets with the project's org-aware managers/helpers. Never swap in unrestricted `Model.objects.all()` as a shortcut. Keep forms, autocomplete, filters, exports, and lookups free of cross-org leaks.
- **Permissions:** Reuse project helpers and mixins; pass objects when record-level access matters. Cover both allowed and denied cases across roles and org boundaries. Develop with denial as a default.
- **Sensitive data & audit:** Reuse encrypted-file, protected-download, and audit helpers. Keep uploads off public/guessable URLs. Never log secrets, decrypted values, tokens, or extra PII.
- **Request-path speed:** Keep static, media, and health routes database-free. Avoid N+1 queries in list views, forms, exports, templates, middleware, and permission checks.

## Testing and Workflow (TDD + Edge Cases)

Inspect nearby models, views, forms, templates, and tests before writing code. Reuse existing patterns when safe.

For logic and behavior changes:

1. Find the closest existing test.
2. Add or update tests covering realistic user flows **and** edge cases (missing/null fields, duplicates, cross-org access, expired/invalid states, permission denials, regressions).
3. Run the targeted tests and confirm they fail for the expected reason when practical.
4. Make the smallest clean fix.
5. Refactor only after tests are green.
6. Run proportionate checks, then review the diff and report results.

## Running the Server and Tests (PyCharm First)

- Prefer PyCharm's saved Run/Debug configurations and test runner for starting
  the dev server and running Django tests (5,500+ tests).
- Default to **parallel** tests for routine runs; use the **serial**
  config only when diagnosing ordering, locking, or isolation failures.
- Provide raw CLI commands only when they add clear value—such as migration
  checks (`makemigrations --check`, `migrate --check --plan`), lint/format
  (`flake8`, `black`, `isort`), security scans (`bandit`), frontend tests, or
  one-off management commands.
- If no PyCharm config fits a task, say so briefly and offer the closest
  command as a fallback.
- 
### Commands

Always use `--parallel auto` for Django tests (5,500+ tests; sequential runs take ~10 minutes).

- Targeted tests: `python manage.py test --parallel auto [testnames]`
- Full suite: `python manage.py test --parallel auto`
- JS tests: `npm run test:js`
- Lint: `flake8 . --select=E9,F63,F7,F82 --show-source --statistics`
- Format check: `black --check .` and `isort --check-only --profile black .`
- Format apply: `black .` and `isort --profile black .`
- Migrations: `python manage.py makemigrations --check` and `python manage.py migrate --check --plan`
- Security scan: `bandit -r . -x ./venv,./.venv`

When a check fails: read the full error, find the true owner (code, test, setup, or config), fix the root cause, and explain any intentional test-expectation change.

### Minimum Validation

| Change type | Minimum validation |
|---|---|
| Python logic, models, forms, views | Relevant Django test module(s) |
| Permissions or org scoping | Allowed, denied, and cross-org tests |
| Frontend / JS | Relevant JS tests + `npm run test:js` |
| Template-only | View/template test when available + rendered check |
| Schema / model change | Relevant tests + migration checks |
| Data migration | Forward test + null, duplicate, missing-link, and edge cases |
| Files, email, or sensitive data | Security and access tests |

## Database, Migrations, and Docs

- Never edit already-applied migrations unless explicitly told to.
- Keep migrations focused, safe on large tables, explicit about nulls/duplicates, and idempotent where practical.
- Update focused docs under `docs/` when durable workflows, invariants, or ops steps change; update `CHANGELOG.md` only for user-visible changes.
- Reference docs as needed: `docs/operations.md`, `docs/environment-variables.md`, `docs/security.md`, and `docs/architecture/*` (including `scoped-auth.md` and `organizations.md`).

## Completion Report

Before finishing, check `git diff` for stray edits, debug code, secrets, or weakened tests/checks. Report:

- Files changed and why
- Root cause and key assumptions/design choices
- Tests and checks run (with results) and any skipped checks (with reasons)
- Any changed test expectations
- Manual verification, deploy/migration notes, or remaining risks