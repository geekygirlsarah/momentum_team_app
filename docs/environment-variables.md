# Environment Variables and Configuration

This document catalogues all environment variables supported by Momentum (Girls of Steel Admin Portal), specifying their purpose, requirements, default values, and operational guidelines.

---

## Quick Reference Summary

| Variable | Required? | Default | Purpose |
|---|---|---|---|
| `SECRET_KEY` | **Required in Prod** | Dev insecure key | Cryptographic signing key (sessions, tokens, cookies) |
| `FILE_ENCRYPTION_KEY` | **Required in Prod** | None | Fernet symmetric key for at-rest encrypted fields |
| `ALLOWED_HOSTS` | **Required in Prod** | `localhost`, `.localhost`, `127.0.0.1` | Permitted HTTP host/domain headers |
| `DATABASE_URL` | Optional (Prod standard) | SQLite (`db.sqlite3`) | Database connection URL |
| `DEBUG` | Optional | `True` | Toggles development vs. production mode |
| `EMAIL_HOST_USER` | Required for SMTP in production | `""` | SMTP authentication username |
| `EMAIL_HOST_PASSWORD` | Required for SMTP in production | `""` | SMTP authentication password |
| `TOSEND_API_KEY` | Required for toSend in production | `""` | API key for toSend REST email backend |
| `MOMENTUM_ROOT_DOMAIN` | Optional | `localhost` | Base domain for tenant subdomain routing |
| `MENTOR_AGREEMENT_ENABLED` | Optional | `True` | Enforces mentor agreement signing before access |
| `MAX_DOCUMENT_UPLOAD_BYTES` | Optional | `10485760` (10 MiB) | Maximum size for guest-form and application document uploads. |
| `MAINTENANCE_MODE` | Optional | `False` | Returns a temporary `503` page for application requests |
| `INGRESS_IP_PROBE_ENABLED` | Optional | `False` | Enables the temporary superuser-only ingress IP comparison on the root host |
| `LOCAL_LOGIN_IP_ENABLED` | Optional | `False` | Allows direct loopback login requests on localhost hosts in local development |
| `LOG_LEVEL` | Optional | `INFO` | Root logging level |

---

## 1. Security & Core Django Settings

### `SECRET_KEY`
- **Requirement**: **Required in production**. Optional in local development (uses an insecure development default).
- **Default**: `"django-insecure-1oqwv49tbxn_x5f=mvb^)_r7g#l!@#*3r1sijxyvpv^424%5qd"`
- **Purpose**: Used for Django cryptographic signing, session hashing, CSRF tokens, and signed security tokens.
- **Notes**: In production (`DEBUG=False`), starting the app with the default value or an empty string raises `ImproperlyConfigured`.
- **Generation**:
  ```bash
  python -c "import secrets; print(secrets.token_urlsafe(50))"
  ```

### `FILE_ENCRYPTION_KEY`
- **Requirement**: **Required in production**. Optional in local development (displays warning if missing).
- **Default**: `None`
- **Purpose**: Fernet symmetric encryption key used by `EncryptedFileField`, `EncryptedTextField`, and `EncryptedCharField` to encrypt sensitive data at rest (medical notes, allergies, dietary restrictions, signatures, background check files).
- **Notes**: In production (`DEBUG=False`), starting the app without this key raises `ImproperlyConfigured`. Must be a 32-byte URL-safe base64-encoded string.
- **Generation**:
  ```bash
  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```

### `SECRET_KEY_FALLBACKS`
- **Requirement**: Optional.
- **Default**: Empty list.
- **Format**: A JSON array of nonempty strings, such as `["previous-key","older-key"]`. Single-quoted Python lists are not JSON. Invalid values stop startup without printing keys.
- **Purpose**: Django signing fallbacks for existing sessions and signed tokens; these do not decrypt encrypted files.
- **Transition**: Before deploying this version, add any currently effective `OLD_SECRET_KEY` signing fallback to this list securely. Keep old keys for the required token, rollback, and backup-recovery periods. Never disclose or commit keys.

`OLD_SECRET_KEY` and the old secret-derived encryption recovery path are no
longer used. Keep any keys needed for backups according to the recovery plan.

### `DEBUG`
- **Requirement**: Optional.
- **Default**: `True`
- **Values**: `1`, `true`, `yes` (case-insensitive) enables debug; `0`, `false`, `no` enables production mode.
- **Purpose**: Controls Django debug mode, detailed error pages, static file handling, and email backend selection.

### `ALLOWED_HOSTS`
- **Requirement**: **Required in production**.
- **Default**: `localhost`, `.localhost`, and `127.0.0.1`; production must provide the accepted public hosts through the `ALLOWED_HOSTS` environment variable.
- **Format**: Comma-separated domain list, e.g., `.momentumteam.app,portal.example.org`. A leading dot allows the domain and its subdomains.
- **Purpose**: Protects against HTTP Host header attacks.
- **Tenant routing**: A tenant subdomain must be beneath `MOMENTUM_ROOT_DOMAIN`. New custom domains must have an active verified registry record and must also pass Django `ALLOWED_HOSTS` or an explicitly trusted, validated ingress boundary. A DNS TXT check alone does not configure CNAME routing, HTTPS, or host admission; a platform operator confirms those before activation. Do not use an unrestricted `*` to allow customer domains. Existing configured custom-domain routes remain temporarily for transition and are not automatically promoted into the verified registry.

### `MAX_DOCUMENT_UPLOAD_BYTES`
- **Requirement**: Optional.
- **Default**: `10485760` (10 MiB).
- **Purpose**: Maximum allowed size for application and guest-form uploads. Accepted files are also checked against an extension and file-signature allow-list.

### Production SSL & Header Controls
These settings take effect when `DEBUG=False`:

| Variable | Default | Type | Purpose |
|---|---|---|---|
| `SECURE_SSL_REDIRECT` | `True` | Boolean | Redirects all HTTP requests to HTTPS. |
| `SESSION_COOKIE_SECURE` | `True` | Boolean | Flags session cookies as HTTPS-only. |
| `CSRF_COOKIE_SECURE` | `True` | Boolean | Flags CSRF cookies as HTTPS-only. |
| `SECURE_HSTS_SECONDS` | `31536000` (1 yr) | Integer | Sets `Strict-Transport-Security` header max-age. |
| `SECURE_HSTS_INCLUDE_SUBDOMAINS` | `True` | Boolean | Extends HSTS policy to all subdomains. |
| `SECURE_HSTS_PRELOAD` | `True` | Boolean | Allows browser HSTS preload list inclusion. |
| `SECURE_REFERRER_POLICY` | `"same-origin"` | String | Configures `Referrer-Policy` header. |

---

## 2. Multi-Tenancy & Domains

### `MOMENTUM_ROOT_DOMAIN`
- **Requirement**: Set this to the public base domain in production.
- **Default**: `localhost` (development).
- **Purpose**: The platform root itself is not a tenant; a tenant subdomain directly beneath it (for example, `gos.momentumteam.app`) resolves to that organization. The application uses the validated request host for each request, so the root and separate tenant subdomains do not share an organization context.
- **Django admin**: `/admin/` is available only on this exact hostname, not its `www` or tenant subdomains; active superuser authentication is also required.
- **Configuration**: Set the hostname only, without a scheme or path, and include the root domain and tenant subdomains in `ALLOWED_HOSTS`. DNS, ingress routing, and HTTPS certificates must also cover the configured hosts.

### `SITE_URL` / `BASE_URL` / `CANONICAL_DOMAIN`
- **Requirement**: Optional.
- **Default**: Resolved dynamically from request headers, Render environment, or `ALLOWED_HOSTS`.
- **Purpose**: Canonical public URL prefix (e.g. `https://portal.example.org`) used in notification emails, account links, and ICS calendar subscription URLs.

### `RENDER_EXTERNAL_URL` / `RENDER_EXTERNAL_HOSTNAME`
- **Requirement**: Optional (provided automatically on Render hosting).
- **Purpose**: Fallback for site URL resolution and staging environment detection.

---

## 3. Database

### `DATABASE_URL`
- **Requirement**: Optional in local development; standard in production.
- **Default**: `sqlite:///db.sqlite3`
- **Format**: `postgres://USER:PASSWORD@HOST:PORT/NAME` or standard connection string.
- **Purpose**: Configures the primary database connection using `dj_database_url`. Health checks detect stale persistent connections before reuse; they cannot prevent connection failures during an outage.

### `CONN_MAX_AGE`
- **Requirement**: Optional.
- **Default**: `0` (closes database connections at the end of each request to protect memory on small instances).
- **Format**: Integer representing seconds (e.g. `0`, `60`, `600`).
- **Purpose**: Controls persistent database connection lifetime. Setting to `0` prevents idle PostgreSQL connections from lingering in memory on RAM-constrained database instances.

---

## 4. Email & Notification Services

### SMTP Configuration

| Variable | Required? | Default | Purpose |
|---|---|---|---|
| `EMAIL_HOST_USER` | Required for SMTP in production | `""` | SMTP authentication username. |
| `EMAIL_HOST_PASSWORD` | Required for SMTP in production | `""` | SMTP authentication password. |
| `EMAIL_HOST` | Optional | `"smtp.fastmail.com"` | Outgoing SMTP server hostname. |
| `EMAIL_PORT` | Optional | `465` | SMTP port (typically `465` for SSL, `587` for STARTTLS). |
| `EMAIL_USE_SSL` | Optional | `True` | Connect using implicit SSL/TLS. |
| `EMAIL_USE_TLS` | Optional | `False` | Connect using explicit STARTTLS. |
| `EMAIL_TIMEOUT` | Optional | `30` | Socket timeout in seconds for SMTP operations. |

### Email Routing & Safety Controls

| Variable | Default | Purpose |
|---|---|---|
| `EMAIL_BACKEND` | Auto-detected | Explicitly selects backend: `console`, `smtp`, `dummy`, `locmem`, `filebased`, `redirect`, `tosend`, or a full Python path. |
| `EMAILS_ENABLED` / `DISABLE_OUTGOING_EMAILS` / `EMAIL_DISABLED` | `True` (enabled) | Setting `EMAILS_ENABLED=False` or `DISABLE_OUTGOING_EMAILS=True` silently discards all outgoing emails via `dummy.EmailBackend`. |
| `EMAIL_REDIRECT_TO` | `None` | Intercepts and reroutes all outgoing emails to a safe address (e.g. `dev@example.com`). Original recipients are prepended to the subject line. |
| `EMAIL_FILE_PATH` | `BASE_DIR/tmp/app-emails` | Directory path for the `filebased` email backend. |

Production validates credentials for the selected SMTP or toSend backend,
including the backend wrapped by `redirect`. Disabled mail uses the dummy
backend and does not require either provider's credentials.

### Sender Identities & Addresses

| Variable | Default | Purpose |
|---|---|---|
| `DEFAULT_FROM_EMAIL` | `"no-reply@example.com"` | Default `From:` header for automated system notifications. |
| `DEFAULT_FROM_NAME` | `"Platform Notifications"` | Display name attached to default outgoing messages. |
| `NOTIFICATION_FROM_EMAIL` | `None` (uses `DEFAULT_FROM_EMAIL`) | Override sender address for notifications. |
| `DEFAULT_REPLY_TO_EMAIL` | `"reply@example.com"` | Default `Reply-To:` header for emails sent to members. |
| `SERVER_EMAIL` | `DEFAULT_FROM_EMAIL` | Sender address for error reports sent to `ADMINS`. |
| `ADMIN_EMAILS` | `""` | Comma-separated recipients for server-error and logged-error alerts when `DEBUG=False`. |
| `EMAIL_SENDER_ACCOUNTS_JSON` | `""` | JSON array of secondary sender accounts for the compose dropdown (see example below). |

Team notification senders and reply-to addresses override the platform
fallbacks for team-owned automated messages. If a team has no notification
sender, automated messages use the platform sender even when named messaging
identities exist. A custom team sender must have an approved sending domain and
be configured with the provider. `SERVER_EMAIL` can remain distinct for error
mail; if unset it uses `DEFAULT_FROM_EMAIL`.

Logged `ERROR` and `CRITICAL` records that reach the root or `django` logger
also generate an alert, including errors handled without an HTTP 500 and errors
from background tasks. To avoid emailing sensitive log contents, these alerts
contain only the source filename, line, function, and exception type; consult
server logs for details. Repeated errors from the same logger, location, and
exception type are limited to one alert per five minutes per process. Existing
Django request and security error emails are unchanged. Warnings, unlogged
errors, browser-side errors, and errors handled by non-propagating loggers are
not included.

#### `EMAIL_SENDER_ACCOUNTS_JSON` Example
```json
[
  {
    "key": "leads",
    "display_name": "Team Leadership",
    "email": "leads@example.org",
    "username": "leads@example.org",
    "password": "smtp-app-password"
  },
  {
    "key": "finance",
    "display_name": "Finance Committee",
    "email": "finance@example.org",
    "username": "finance@example.org",
    "password": "smtp-app-password"
  }
]
```

### toSend REST API Backend

| Variable | Default | Purpose |
|---|---|---|
| `TOSEND_API_KEY` | `""` | API key for toSend REST API v2 delivery (`https://api.tosend.com`). |
| `TOSEND_API_URL` | `"https://api.tosend.com"` | Base URL for toSend REST endpoints. |
| `TOSEND_TIMEOUT` | `30` | Request timeout in seconds for toSend HTTP requests. |
| `TOSEND_WEBHOOK_SECRET` | `""` | Webhook signing secret; required for production toSend bounce and complaint tracking. See [operations](operations.md#tosend-delivery-webhook). |

### Health Check Throttling

| Variable | Default | Purpose |
|---|---|---|
| `HEALTH_SMTP_CHECK_INTERVAL` | `300` (5 min) | Seconds between live SMTP connection tests on `/health` probes. |
| `HEALTH_SMTP_FAILURE_COOLDOWN` | `30` | Shorter interval used after an SMTP probe failure to detect recovery quickly. |

---

## 5. Cache & Rate Limiting

### `CACHE_BACKEND` & `CACHE_LOCATION`
- **Default Backend**: `django.core.cache.backends.locmem.LocMemCache`
- **Default Location**: `gos-admin-portal`
- These variables configure only the general-purpose `default` cache. The
  security-sensitive limits, alert cooldowns, and kiosk/sign-out unlock state use
  the dedicated `security` alias instead.
- **Optional**: Use Redis for the general-purpose cache across multiple workers:
  ```env
  CACHE_BACKEND=django.core.cache.backends.redis.RedisCache
  CACHE_LOCATION=redis://127.0.0.1:6379/1
  ```
- In production, `security` uses Django `DatabaseCache` and the `security_cache`
  table. `pre_deploy.sh` creates the table after migrations; web services and
  cron jobs share it through the configured database. Tests use an isolated
  in-memory backend for this alias.

### Application Wizard Rate Limiting (`/apply/*`)

| Variable | Default | Purpose |
|---|---|---|
| `APPLY_RATE_LIMIT_ENABLED` | `True` | Master toggle for `/apply/*` rate limiting (auto-disabled during test runs). |
| `APPLY_IP_POST_LIMIT` | `10` | Max POST submissions per client IP within the window. |
| `APPLY_IP_POST_WINDOW_SECONDS` | `60` (1 min) | Sliding window duration for IP rate limiting. |
| `APPLY_OTP_SEND_LIMIT` | `5` | Max OTP codes sent to a single email address per window. |
| `APPLY_OTP_VERIFY_LIMIT` | `10` | Max verification attempts per application per window. |
| `APPLY_OTP_WINDOW_SECONDS` | `3600` (1 hr) | Sliding window duration for OTP code generation/verification. |

### Public Guest Form Rate Limiting

| Variable | Default | Purpose |
|---|---|---|
| `GUEST_FORM_RATE_LIMIT_ENABLED` | `True` (auto-disabled during tests) | Enables throttling of valid public guest-form submissions. |
| `GUEST_FORM_IP_LIMIT` | `10` | Maximum submissions per tenant and client IP per window. |
| `GUEST_FORM_EMAIL_LIMIT` | `5` | Maximum submissions per tenant and email address per window. |
| `GUEST_FORM_RATE_LIMIT_WINDOW_SECONDS` | `3600` (1 hr) | Window for both guest-form limits. |

### Profile Detail Rate Limiting

| Variable | Default | Purpose |
|---|---|---|
| `PROFILE_RATE_LIMIT_ENABLED` | `True` (auto-disabled during tests) | Enables the Mentor student and adult profile detail limiters. |
| `PROFILE_RATE_LIMIT_COUNT` | `10` | Maximum requests of each profile type per user and organization in the rolling window. |
| `PROFILE_RATE_LIMIT_WINDOW_SECONDS` | `60` | Rolling window duration for each profile type. |

The legacy `STUDENT_PROFILE_RATE_LIMIT_*` environment variables are accepted as
fallbacks when their corresponding `PROFILE_RATE_LIMIT_*` variables are unset.
Student and adult profiles have separate budgets.
Lead Mentors can set each organization's profile-detail count to 5 or 10 and
the rolling window to 60 or 120 seconds in Portal Settings. These organization
values override the platform defaults for that tenant, but the settings UI
cannot disable the limiter or allow more than 10 requests per 60 seconds.

### Student Profile Access Anomaly Alerts

| Variable | Default | Purpose |
|---|---|---|
| `PROFILE_ACCESS_ALERT_THRESHOLD` | `20` | Number of distinct student profiles that must be exceeded before an alert is raised. |
| `PROFILE_ACCESS_ALERT_WINDOW_SECONDS` | `1800` (30 min) | Rolling window used to count distinct student-profile views. |
| `PROFILE_ACCESS_ALERT_COOLDOWN_SECONDS` | `21600` (6 hr) | Maximum one alert per user and organization during the cooldown. |

Alert emails are sent to `ADMIN_EMAILS` and active Lead Mentors for the owning
organization. A shared cache is required for cross-worker cooldown enforcement.

---

## 6. Feature Toggles & Development Utilities

### `LOCAL_LOGIN_IP_ENABLED`
- **Default**: `False`.
- **Values**: `1`, `true`, or `yes` (case-insensitive) enables the local option.
- **Scope**: With `DEBUG=True`, login, invitation, and recovery requests on `localhost`, `*.localhost`, `127.0.0.1`, or `[::1]` use the direct loopback `REMOTE_ADDR` instead of request IP headers. Non-loopback peers on those hosts are rejected. The ingress probe still checks the Cloudflare header.
- **Safety**: Startup rejects the option when `DEBUG=False` or on Render. Use only on an isolated local server bound to loopback, without a proxy or tunnel; a proxy on the same machine can make remote requests appear to originate from loopback. Never enable it in a deployed or shared environment.
- **Email**: This does not select or bypass an email backend, sender authorization, account eligibility, or rate limits. Console output can contain login codes.

### `MENTOR_AGREEMENT_ENABLED`
- **Default**: `True` (auto-disabled during test suite runs).
- **Purpose**: Enforces that users with `is_mentor=True` or `LeadMentor` roles sign the active `MentorAgreement` before accessing portal features.

### `MAINTENANCE_MODE`
- **Default**: `False`.
- **Values**: `1`, `true`, or `yes` (case-insensitive) enables maintenance mode; other values disable it.
- **Purpose**: Returns a non-cacheable `503 Service Unavailable` page for application, API, and webhook requests before sessions, tenant routing, or views run. Authenticated users, including superusers, receive the same page.
- **Exceptions**: WhiteNoise-served static assets and `/health` remain available. The health endpoint continues to report the real database and email status; it does not report healthy merely because maintenance mode is enabled.
- **Operations**: Set this variable on every web service instance and restart/redeploy those processes. Set it to `false` (or remove it) and restart/redeploy to restore the application. Confirm API clients and webhook senders retry `503` responses as needed. This does not stop background workers, scheduled jobs, or external services, and it cannot serve a page if the application process fails to start.

### `INGRESS_IP_PROBE_ENABLED`
- **Default**: `False`.
- **Values**: `1`, `true`, or `yes` (case-insensitive) enables the temporary ingress comparison; other values disable it.
- **Operations**: Enable only for the approved ingress check, then disable or remove the variable and restart/redeploy. See the ingress checklist in `docs/operations.md`. This does not enable scoped authentication.

---

## 7. Geocoding & Mapping Services

| Variable | Default | Purpose |
|---|---|---|
| `GEOCODING_BACKENDS` | `programs.utils.geocoding.MapboxBackend,programs.utils.geocoding.NominatimBackend` | Comma-separated list of backend classes in priority order. |
| `MAPBOX_ACCESS_TOKEN` | `""` | Public access token for Mapbox geocoding and map tile rendering. |
| `GEOCODING_URL` | `https://nominatim.openstreetmap.org/search` | Search endpoint URL for OpenStreetMap / Nominatim. |
| `GEOCODING_USER_AGENT` | `Momentum/1.0` | Custom `User-Agent` header for Nominatim requests. |
| `GEOCODING_TIMEOUT` | `10` | HTTP timeout in seconds for geocoding requests. |
| `GEOCODING_DELAY_SECONDS` | `1.0` | Delay between consecutive geocoding calls to observe Nominatim usage policies. |

---

## 8. Logging & Diagnostics

| Variable | Default | Values | Purpose |
|---|---|---|---|
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` | Root application logging level. |
| `DJANGO_LOG_LEVEL` | `INFO` (inherits `LOG_LEVEL`) | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` | Framework logging level for `django.*` loggers. |

`django.template` remains at `INFO` even when framework DEBUG logging is
enabled: template DEBUG tracebacks can contain complete contexts, including
login codes and personal data. Other Django DEBUG logs remain configurable.

---

## 9. Encryption Key Rotation & Maintenance

The re-encryption command accepts the following Fernet key overrides.

| Variable | Purpose |
|---|---|
| `NEW_FILE_ENCRYPTION_KEY` | Target key to encrypt records with when rotating from an older `FILE_ENCRYPTION_KEY`. |
| `OLD_FILE_ENCRYPTION_KEY` | Previous Fernet key used to decrypt records during key rotation. |

See [Security, Encryption, and Audit Architecture](security.md#encryption-at-rest-and-key-rotation)
for the approved rotation procedure.
