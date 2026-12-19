import logging
import threading

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.forms import RequestLoginCodeForm
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import Exists, OuterRef, Q
from django.utils.crypto import get_random_string

logger = logging.getLogger(__name__)


def _find_or_provision_user_for_email(email):
    """
    Role-aware login policy and auto-provisioning.

    Sources checked (with role enforcement when applicable):
      - Adult.personal_email or Adult.andrew_email
        * Mentors: andrew_email only
        * Others: personal_email only
      - Student.personal_email or Student.andrew_email (both allowed)
      - Existing User/EmailAddress fallback (non-modeled accounts)

    If a match is found and allowed by any source, the login proceeds.
    If multiple sources match (e.g. both a Student and an Adult), both are linked
    to the User if possible.

    Returns True if login should proceed for this email, False otherwise.
    """
    if getattr(settings, "SCOPED_AUTH_ROUTES_ENABLED", False):
        raise PermissionDenied("Global account provisioning is disabled.")

    from allauth.account.models import EmailAddress

    User = get_user_model()
    email_lower = email.strip().lower()

    # Find candidate modeled accounts
    from programs.models import Adult, Student

    # A. Adult check
    # We check for any Adult with this email, but prefer one already linked to a User
    # to avoid UNIQUE constraint conflicts if duplicates exist.
    # We also prefer the "primary" adult (one who is a primary_contact for a student)
    # as requested by the user.
    adult_qs = (
        Adult.objects.filter(
            Q(personal_email__iexact=email_lower) | Q(org_email__iexact=email_lower)
        )
        .annotate(
            is_primary_contact=Exists(
                Student.objects.filter(
                    primary_contact_relationship__adult=OuterRef("pk")
                )
            )
        )
        .order_by("-is_primary_contact", "last_name", "preferred_first_name")
    )

    adult = adult_qs.filter(user__isnull=False).first() or adult_qs.first()

    adult_allowed = False
    if adult:
        adult_org = adult.organization
        is_personal = bool(
            adult.personal_email and adult.personal_email.lower() == email_lower
        )
        is_org_email = adult_org.is_org_email(email_lower) if adult_org else False
        matches_org = bool(adult.org_email and adult.org_email.lower() == email_lower)

        if adult.is_mentor:
            if adult_org and adult_org.is_role_forced_org_email("mentor"):
                adult_allowed = is_org_email or matches_org
            else:
                adult_allowed = is_personal or is_org_email or matches_org
        elif adult.is_parent:
            if adult_org and adult_org.is_role_forced_org_email("parent"):
                adult_allowed = is_org_email or matches_org
            else:
                adult_allowed = is_personal
        elif adult.is_alumni:
            if adult_org and adult_org.is_role_forced_org_email("alumni"):
                adult_allowed = is_org_email or matches_org
            else:
                adult_allowed = is_personal
        else:
            adult_allowed = is_personal

    # B. Student check
    # Prefer a Student already linked to a User if multiple exist with this email.
    student_qs = Student.objects.filter(
        Q(personal_email__iexact=email_lower) | Q(org_email__iexact=email_lower)
    )
    student = student_qs.filter(user__isnull=False).first() or student_qs.first()
    student_allowed = False
    if student:
        student_org = student.organization
        is_student_personal = bool(
            student.personal_email and student.personal_email.lower() == email_lower
        )
        is_student_org_email = (
            student_org.is_org_email(email_lower) if student_org else False
        )
        matches_student_org = bool(
            student.org_email and student.org_email.lower() == email_lower
        )

        if student_org and student_org.is_role_forced_org_email("student"):
            student_allowed = is_student_org_email or matches_student_org
        else:
            student_allowed = (
                is_student_personal or is_student_org_email or matches_student_org
            )

    # C. Fallback check
    fallback_allowed = (
        User.objects.filter(email__iexact=email_lower).exists()
        or EmailAddress.objects.filter(email__iexact=email_lower).exists()
    )

    # Determine final allowance
    if not (adult_allowed or student_allowed or fallback_allowed):
        return False

    # Allowed! Now ensure User and link sources.
    # We need a User object. Find existing one from adult, student, or email.
    user = None
    if adult and adult.user_id:
        user = adult.user
    elif student and student.user_id:
        user = student.user
    else:
        user = User.objects.filter(email__iexact=email_lower).first()
        if not user:
            # Check allauth EmailAddress too
            ea = EmailAddress.objects.filter(email__iexact=email_lower).first()
            if ea:
                user = ea.user

    # If still no user, provision one
    if not user:
        first = ""
        last = ""
        if student:
            first = student.preferred_first_name or student.legal_first_name
            last = student.last_name
        elif adult:
            first = adult.preferred_first_name or adult.legal_first_name
            last = adult.last_name
        user = _provision_user(email_lower, first, last)

    # Link Student if matched
    if student and not student.user_id:
        # Avoid IntegrityError if the user is already linked to another Student record.
        # This can happen if duplicate Student records exist for the same email.
        if not Student.objects.filter(user=user).exists():
            student.user = user
            student.save(update_fields=["user"])

    # Link Adult if matched AND ALLOWED (we only link if the login identifier is valid for the role)
    if adult and adult_allowed and not adult.user_id:
        # Avoid IntegrityError if the user is already linked to another Adult record.
        if not Adult.objects.filter(user=user).exists():
            adult.user = user
            adult.save(update_fields=["user"])

    _ensure_email_address(user, email_lower)
    return True


def _provision_user(email, first_name, last_name):
    """Create a new active User with the given email and name."""
    from audit.events import AuditEvent
    from audit.service import log_event

    User = get_user_model()
    user = User.objects.create_user(
        username=email,
        email=email,
        first_name=first_name or "",
        last_name=last_name or "",
    )
    log_event(
        event=AuditEvent.ACCOUNT_CREATED,
        resource=user,
        after={"email": email, "first_name": first_name, "last_name": last_name},
        notes="Auto-provisioned via AccountAdapter.",
    )
    return user


def _ensure_email_address(user, email):
    """Ensure an allauth EmailAddress record exists for this user+email.

    At most one EmailAddress row can exist per (user, email) and at most one
    verified row per email overall, so if a row already exists for this email on
    a *different* user, move it to point at the correct user. Otherwise the
    partial unique index "unique_verified_email" (one verified email per email,
    across users) rejects a new row when a stale/orphaned verified record
    belongs to a different user, which previously crashed login with an
    IntegrityError.
    """
    from allauth.account.models import EmailAddress

    email_l = email.lower()
    existing = EmailAddress.objects.filter(email__iexact=email_l).first()
    if existing:
        if existing.user_id == user.id:
            return
        existing.user = user
        # Only one primary per user: the moved email can only be primary if the
        # receiving user has no primary yet (avoids unique_primary_email conflict).
        if existing.primary:
            has_primary = EmailAddress.objects.filter(user=user, primary=True).exists()
            if has_primary:
                existing.primary = False
        existing.save(update_fields=["user", "primary"])
        return
    # Only one primary per user: set primary=True only if none exists yet
    has_primary = EmailAddress.objects.filter(user=user, primary=True).exists()
    EmailAddress.objects.create(
        user=user,
        email=email_l,
        primary=not has_primary,
        verified=True,
    )


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        """
        No new accounts should be allowed.
        """
        return False

    def generate_login_code(self) -> str:
        """
        Generates a 6-digit login code.
        """
        return get_random_string(length=6, allowed_chars="0123456789")

    def send_mail(self, template_prefix, email, context):
        """
        Suppresses the 'unknown_account' email to avoid SMTPRecipientsRefused
        or other issues with invalid/non-existent emails.
        """
        if template_prefix == "account/email/unknown_account":
            return

        context = dict(context)
        if "organization" not in context:
            from allauth.core import context as allauth_context

            request = getattr(allauth_context, "request", None) or getattr(
                self, "request", None
            )
            if request and getattr(request, "organization", None):
                context["organization"] = request.organization

        def _send(close_connections: bool = False):
            from django.db import close_old_connections

            history_message = None
            organization = context.get("organization")
            if organization is not None:
                from django.core.mail import EmailMultiAlternatives

                from programs.utils.email_history import (
                    complete_email_history,
                    mark_email_history_attempted,
                    queue_email_history,
                )
                from programs.utils.notifications import _mark_delivery_tracking

                history_message = EmailMultiAlternatives(
                    subject="",
                    body="",
                    from_email=self.get_from_email(),
                    to=[email],
                )
                history_category = (
                    "otp"
                    if template_prefix.startswith("account/email/login_code")
                    else "account_notification"
                )
                _mark_delivery_tracking(
                    history_message,
                    organization,
                    history_category=history_category,
                    retain_history_body=False,
                )
                queue_email_history([history_message])
                mark_email_history_attempted([history_message])

            try:
                super(AccountAdapter, self).send_mail(template_prefix, email, context)
            except Exception as e:
                if history_message is not None:
                    complete_email_history([history_message], 0, e)
                logger.error(
                    "Failed to send account email (template=%s, error=%s).",
                    template_prefix,
                    type(e).__name__,
                )
            else:
                if history_message is not None:
                    complete_email_history([history_message], 0)
            finally:
                # Only close connections from a background thread. The thread-local
                # connection must be released before the thread exits, but closing
                # connections synchronously (e.g. inside tests) can drop a live
                # transaction's connection.
                if close_connections:
                    close_old_connections()

        if settings.MAILERS.get("default", {}).get(
            "BACKEND", ""
        ) == "django.core.mail.backends.locmem.EmailBackend" or not getattr(
            settings, "EMAIL_ASYNC", True
        ):
            _send()
        else:
            threading.Thread(
                target=_send,
                kwargs={"close_connections": True},
                name=f"allauth-email-{email[:20]}",
            ).start()

    def render_mail(self, template_prefix, email, context, headers=None):
        from allauth.core import context as allauth_context

        from organizations.utils import (
            get_organization_email_settings,
        )

        if template_prefix == "account/email/login_code":
            context.setdefault("application", None)
            context.setdefault("subject", None)
            context.setdefault("expires_in", None)

        request = getattr(allauth_context, "request", None) or getattr(
            self, "request", None
        )
        application = context.get("application")
        if application is not None and getattr(application, "organization_id", None):
            org = application.organization
        elif "organization" in context:
            org = context["organization"]
        else:
            org = getattr(request, "organization", None)
        context["organization"] = org
        if "org_email_settings" not in context:
            context["org_email_settings"] = get_organization_email_settings(org)

        msg = super().render_mail(template_prefix, email, context, headers=headers)
        reply_to = context["org_email_settings"].get("reply_to_email") or getattr(
            settings, "DEFAULT_REPLY_TO_EMAIL", None
        )
        if reply_to and not msg.reply_to:
            msg.reply_to = [reply_to]
        return msg

    def format_email_subject(self, subject):
        """
        By default, allauth prepends the site name in brackets.
        We want just the subject.
        """
        return subject

    def get_from_email(self):
        """
        Include the display name if DEFAULT_FROM_NAME is set.
        """
        from_email = (
            getattr(settings, "NOTIFICATION_FROM_EMAIL", None)
            or getattr(settings, "DEFAULT_FROM_EMAIL", "")
            or super().get_from_email()
        )
        name = getattr(settings, "DEFAULT_FROM_NAME", None)
        if name and "<" not in from_email:
            return f'"{name}" <{from_email}>'
        return from_email


class ProvisioningRequestLoginCodeForm(RequestLoginCodeForm):
    """
    Extends allauth's RequestLoginCodeForm to auto-provision a Django User account
    for known Students and Adults (parents, alumni, volunteers) before allauth's
    standard user lookup runs.

    Without this, allauth's filter_users_by_email() finds no User for a student
    who has never logged in before, and sends an 'unknown_account' email instead
    of a login code.
    """

    def clean_email(self):
        email = self.cleaned_data.get("email", "")
        if email:
            # Provision a User (and link to Student/Adult) if the email belongs
            # to a known person in the system but has no User account yet.
            _find_or_provision_user_for_email(email)
        return super().clean_email()
