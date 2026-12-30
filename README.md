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

5. Configure local environment variables using `.env.example` and
   [the environment-variable guide](docs/environment-variables.md).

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

## Configuration

Configure local and production settings using `.env.example` and the
[environment-variable guide](docs/environment-variables.md). For local login
and application email testing, use the console backend with synthetic accounts;
messages and login codes appear in the terminal.

## Documentation

- [Operations, testing, and deployment](docs/operations.md)
- [Security, encryption, and audit](docs/security.md)
- [Scoped login and account identity](docs/architecture/scoped-auth.md)
- [Organization and tenant architecture](docs/architecture/organizations.md)
- [Feature architecture guides](docs/architecture/)
