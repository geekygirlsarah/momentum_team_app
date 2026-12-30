# Momentum

A Django-based administrative portal for managing administrative tasks for FIRST robotics teams.

## Portal Goals

All tasks related to the portal are to try to aim for these three goals:
1. Reduce the administrative burden for teams by providing an automated, centralized platform for everything.
2. Increase transparency and accountability for parents, students, and mentors of the programs.
3. Increase the data reliability of our participant data.

## Prerequisites
- Python 3.12+ (Django 6.1 requires Python 3.12 or newer)
- pip or uv
- (Optional) virtualenv or venv

## Getting Started (Local Development)

1. Clone the repo
   git clone https://github.com/geekygirlsarah/momentum_team_app.git
   cd momentum_team_app

2. Create and activate a virtual environment (recommended)
   python -m venv .venv
   (For Windows) .venv\\Scripts\\activate
   (For Mac/Linux) .venv/bin/activate

3. Install dependencies
   pip install -r requirements.txt
   pip install -r requirements-dev.txt  # linters, coverage, safety (local CI)

4. Apply database migrations
   python manage.py migrate

5. Add environment variables to .env or to the local PATH file (see below)

6. For the first run, create a superuser (to access the admin and log in during local dev)
   python manage.py createsuperuser

7. Seed the database with some sample data to play with (optional)
   python manage.py seed_db --organization <existing-organization-subdomain>

   The command seeds only the selected organization and never creates an organization.

8. Run the development server
   python manage.py runserver

9. Open the app
   Tenant users sign in at their team's host (for example, `http://gos.localhost:8000/login/`).
   Platform administrators sign in at `http://localhost:8000/platform-admin/login/`.
   Use the login address assigned to the account; tenant and platform access are scoped separately.

## Project Structure
The repository is organized into several Django apps:
- `programs/`: The core application managing programs, students, adults (parents/mentors), fees, payments, and enrollments.
- `organizations/`: Multi-tenant foundation — organizations own and scope their portal data, memberships, and domains.
- `applications/`: A multi-step public application wizard (`/apply/`) and staff review workflow.
- `attendance/`: Kiosk-based attendance tracking using RFIDs and names, including visitor management.
- `portal/`: Shared dashboard views and account-facing portal pages.
- `api/`: Versioned REST API (`/api/v1/`) for external integrations and kiosks.
- `audit/`: Audit logging for sensitive data access and authentication events.
- `momentum/`: Project configuration, middleware, and authentication adapters.
- `templates/`: Centralized Bootstrap 5 templates, organized by app and user role.
- `orders/`: Order management and invoicing.

## Key Technologies
- **Django 6.1**: Web framework with global login enforcement and modern `__call__`-based middleware.
- **Scoped email-code login**: Separates tenant sign-in on each team's host from platform sign-in on the root host.
- **django-allauth**: Provides supporting account and email-code components; the live login flow is scoped by Momentum.
- **Bootstrap 5**: Responsive UI and components.
- **PostgreSQL**: Production database (SQLite is used for local development).
- **Pillow & openpyxl**: Image processing and Excel import/export capabilities.

## Environment Variables
Typical settings for email, debug, and allowed hosts can be configured directly in `momentum/settings.py` for local development. For production, consider using environment variables and a .env loader.

**Required in production:**
- `FILE_ENCRYPTION_KEY` — Fernet key for encrypting medical/tax documents and sensitive fields.
  Generate with: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
  If this key is rotated, re-encrypt existing data with `python manage.py reencrypt_encrypted_data --old-file-key <old key>` (see "Key rotation" below).
- `SECRET_KEY` — Django secret key for cryptographic signing. Must NOT use the default insecure value.
  Generate with: `python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"`
- `ALLOWED_HOSTS` — Comma-separated list of your production domain(s), e.g., `example.com,www.example.com`
- `EMAIL_HOST_USER` — SMTP username for sending login-code emails
- `EMAIL_HOST_PASSWORD` — SMTP password for the above account

Outgoing email is configured through Django 6.1's `MAILERS` setting. The default mailer is built from the `EMAIL_HOST*` variables above; message senders such as OTP login emails reuse the default mailer in tests via Django's automated `MAILERS` override. When `EMAIL_SENDER_ACCOUNTS_JSON` is set, each sender account gets its own mailer alias for the bulk-email pages.

### Email Configuration & Local Safety
To prevent accidental emails to real students or parents during testing or development:
- **Default (Safe Console Mode)**: In development (`DEBUG=True`), all outgoing emails (including OTP login codes) print directly to the terminal where `python manage.py runserver` is running. Zero emails are sent over the network.
- **toSend REST API (`TOSEND_API_KEY`)**: Set `TOSEND_API_KEY="ts_..."` (or `EMAIL_BACKEND=tosend`) to route all transactional and bulk emails through the toSend v2 REST API (`https://api.tosend.com/v2/`), utilizing automatic batching and individual delivery.
- **Reroute to a test address (`EMAIL_REDIRECT_TO`)**: Set `EMAIL_REDIRECT_TO="your-email@example.com"` to deliver all outgoing emails to your own inbox while preserving the intended recipients in the subject line (e.g. `[DEV to: student@school.edu] Subject`).
- **Disable outgoing emails**: Set `EMAILS_ENABLED=False` or `DISABLE_OUTGOING_EMAILS=True` to silently black-hole all outgoing emails.
- **Backend aliases (`EMAIL_BACKEND`)**: Set `EMAIL_BACKEND=console`, `smtp`, `dummy`, `locmem`, `filebased`, `redirect`, or `tosend`.
- **Database Sanitization (`anonymize_emails`)**: When loading production database dumps into local development, run `python manage.py anonymize_emails --domain example.com --force` to scrub all real email addresses across Students, Adults, Users, and Applications (`--dry-run` to preview).

**Recommended in production:**
- `DATABASE_URL` — PostgreSQL connection string (defaults to SQLite if not set)
- `ADMIN_EMAILS` — Comma-separated admin emails for error notifications
- `DEFAULT_FROM_EMAIL` — From address for outgoing emails
- `SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE` — Set to "True" (default)
- `SECURE_HSTS_SECONDS` — HSTS max-age in seconds (default: 31536000 (365 days))
- `OLD_SECRET_KEY` — Optional. The `SECRET_KEY` in use before the most recent rotation. When set, it is placed in `SECRET_KEY_FALLBACKS` so data signed with the old key still validates. This is also used as a legacy decryptor by `reencrypt_encrypted_data`.

## Key rotation
Encrypted fields (`EncryptedTextField`/`EncryptedCharField`/`EncryptedFileField`) are always encrypted/decrypted with the **current** `FILE_ENCRYPTION_KEY`. Rotating it (or `SECRET_KEY`) makes existing encrypted data unreadable until it is re-encrypted.

Re-encrypt after a rotation with the management command (run it during a maintenance window; use `--dry-run` first):

```
python manage.py reencrypt_encrypted_data --old-file-key <old FILE_ENCRYPTION_KEY>
```

- `--old-file-key` / `OLD_FILE_ENCRYPTION_KEY` — a rotated-away `FILE_ENCRYPTION_KEY`.
- `--old-secret-key` / `OLD_SECRET_KEY` — a rotated-away `SECRET_KEY` (legacy file-encryption key was derived from `SECRET_KEY` before `FILE_ENCRYPTION_KEY` existed).
- `--new-file-key` / `NEW_FILE_ENCRYPTION_KEY` — optional. Re-encrypt to a key other than the currently configured one, e.g. to pre-encrypt all data with the new key *before* deploying it.
- `--dry-run` — preview what would change without writing anything.

The command covers every encrypted field in the project (Student medical fields and `TaxForm.file` uploads today, and any future `Encrypted*Field` automatically). Student medical fields that no supplied key can open fall back to the converted Application source data. `reencrypt_student_medical` remains available as a focused version for student medical fields only.

If you also rotate `SECRET_KEY`, keep `OLD_SECRET_KEY` pointed at the pre-rotation value until all re-encryption is finished.

## Additional Documentation
For detailed architectural guidance, data model summaries, and coding standards (especially for AI agents), see [AGENTS.md](AGENTS.md).

## Running Tests
Tests are located in each app's `tests/` directory. Run all tests with:
   python manage.py test --parallel

The test runner (`momentum.test_runner.UpgradeAwareTestRunner`) escalates Django's "removed in the next version" deprecation warnings to test failures, so deprecated API usage surfaces in CI instead of waiting for the next Django upgrade.

To run specific integration flows:
   python manage.py test programs.tests.test_integration_flows
   python manage.py test applications.tests.test_integration_flows

We follow a TDD approach. New features or bug fixes should include both unit tests and, where appropriate, "Story" integration tests that cover full lifecycles.

## Continuous Integration (CI)
Before deploying, all changes should pass the automated CI suite. 

You should run the pre-commit checks:
`pre-commit install`
`pre-commit run --all-files`

You can run the full CI suite these checks locally using the provided scripts:
- **Windows (PowerShell)**: `.\run_ci.ps1`
- **Windows (Batch)**: `run_ci.bat`
- **Linux/macOS**: `./run_ci.sh`

The CI suite performs the following:
- **Linting & Formatting**: Runs `flake8` (critical errors), `black` (code style), and `isort` (import sorting) to ensure consistency.
- **Security Scans**: Uses `bandit` for security best practices, `semgrep` for static analysis, and `safety` to check for known vulnerabilities in dependencies.
- **Django System Check**: Executes `python manage.py check` to verify configuration and model integrity.
- **Automated Testing**: Runs the complete suite of unit and integration tests with `coverage` reporting.

## Deployment Notes
- Use a production-ready database (PostgreSQL, MySQL) instead of SQLite.
- Configure ALLOWED_HOSTS and DEBUG in settings.
- Serve static files with whitenoise or via your web server.

### Render configuration
The project is deployed on Render as a web service with a managed PostgreSQL database. Point Render's dashboard at the version-controlled scripts in the repo root:

- **Build Command**: `./build.sh` — installs dependencies, runs `python manage.py check --deploy` (with the real production environment variables, so it catches genuine misconfigurations at deploy time rather than in CI), and collects static files.
- **Pre-Deploy Command**: `./pre_deploy.sh` — runs `python manage.py migrate`. Migrations run here, after the build and before the new release goes live, so schema changes apply once per deploy (not per build instance) and only once the new code is live.
- **Start Command**: `./start.sh` — starts the production server (gunicorn + uvicorn). The worker is recycled every ~1000 requests (with jitter) to prevent memory exhaustion; see the script for details.

The `--deploy` system check is deliberately **not** run in GitHub Actions or the local `run_ci` scripts, because those environments have no production environment variables and would only produce security warnings that don't reflect the deployed configuration.
