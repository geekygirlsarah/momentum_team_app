import logging
import threading

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.forms import RequestLoginCodeForm
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.utils.crypto import get_random_string

logger = logging.getLogger(__name__)


def _find_or_provision_user_for_email(email):
    """Resolve a login address without linking profiles before authentication."""
    if getattr(settings, "SCOPED_AUTH_ROUTES_ENABLED", False):
        raise PermissionDenied("Global account provisioning is disabled.")

    from allauth.account.models import EmailAddress

    User = get_user_model()
    email_lower = email.strip().lower()
    if not email_lower:
        return False

    from programs.models import Adult, Student

    verified_address_exists = EmailAddress.objects.filter(
        email__iexact=email_lower, verified=True
    ).exists()
    if verified_address_exists:
        return True

    matching_users = list(User.objects.filter(email__iexact=email_lower)[:2])
    if len(matching_users) == 1:
        return _ensure_email_address(matching_users[0], email_lower)
    if matching_users:
        return False

    # Never let an unconfirmed allauth address establish identity or be silently
    # transferred to a newly provisioned account.
    if EmailAddress.objects.filter(email__iexact=email_lower).exists():
        return False

    adult_matches = [
        adult
        for adult in Adult.objects.filter(
            user__isnull=True,
        )
        .filter(
            Q(personal_email__iexact=email_lower) | Q(org_email__iexact=email_lower)
        )
        .select_related("organization")
        if _adult_email_allowed(adult, email_lower)
    ]
    student_matches = [
        student
        for student in Student.objects.filter(
            user__isnull=True,
        )
        .filter(
            Q(personal_email__iexact=email_lower) | Q(org_email__iexact=email_lower)
        )
        .select_related("organization")
        if _student_email_allowed(student, email_lower)
    ]

    # Multiple profiles of the same kind make the intended account ambiguous.
    # One Adult and one Student may represent the same person (e.g. an alumnus).
    if len(adult_matches) > 1 or len(student_matches) > 1:
        return False
    if not adult_matches and not student_matches:
        return False

    profile = (student_matches or adult_matches)[0]
    if isinstance(profile, Student):
        first = profile.preferred_first_name or profile.legal_first_name
        last = profile.last_name
    else:
        first = profile.preferred_first_name or profile.legal_first_name
        last = profile.last_name
    user = _provision_user(email_lower, first, last)
    return _ensure_email_address(user, email_lower)


def _adult_email_allowed(adult, email):
    organization = adult.organization
    is_personal = bool(adult.personal_email and adult.personal_email.lower() == email)
    is_org_email = organization.is_org_email(email) if organization else False
    matches_org = bool(adult.org_email and adult.org_email.lower() == email)

    if adult.is_mentor:
        if organization and organization.is_role_forced_org_email("mentor"):
            return is_org_email or matches_org
        return is_personal or is_org_email or matches_org
    if adult.is_parent:
        if organization and organization.is_role_forced_org_email("parent"):
            return is_org_email or matches_org
        return is_personal
    if adult.is_alumni:
        if organization and organization.is_role_forced_org_email("alumni"):
            return is_org_email or matches_org
        return is_personal
    return is_personal


def _student_email_allowed(student, email):
    organization = student.organization
    is_personal = bool(
        student.personal_email and student.personal_email.lower() == email
    )
    is_org_email = organization.is_org_email(email) if organization else False
    matches_org = bool(student.org_email and student.org_email.lower() == email)

    if organization and organization.is_role_forced_org_email("student"):
        return is_org_email or matches_org
    return is_personal or is_org_email or matches_org


def link_unclaimed_profiles(user, email):
    """Link unclaimed matching profiles after allauth verifies the login email."""
    from allauth.account.models import EmailAddress

    from programs.models import Adult, Student

    if email is None:
        emails = set(
            EmailAddress.objects.filter(user=user, verified=True).values_list(
                "email", flat=True
            )
        )
    else:
        email = email.strip().lower()
        if not EmailAddress.objects.filter(
            user=user, email__iexact=email, verified=True
        ).exists():
            return
        emails = {email}
    emails = {value.lower() for value in emails if value}
    if not emails:
        return

    adult_filter = Q()
    student_filter = Q()
    for address in emails:
        adult_filter |= Q(personal_email__iexact=address) | Q(org_email__iexact=address)
        student_filter |= Q(personal_email__iexact=address) | Q(
            org_email__iexact=address
        )

    if not Adult.objects.filter(user=user).exists():
        adults = [
            adult
            for adult in Adult.objects.filter(user__isnull=True)
            .filter(adult_filter)
            .select_related("organization")
            if any(
                (adult.personal_email and adult.personal_email.lower() == address)
                or (adult.org_email and adult.org_email.lower() == address)
                for address in emails
                if _adult_email_allowed(adult, address)
            )
        ]
        if len(adults) == 1:
            adults[0].user = user
            adults[0].save(update_fields=["user"])

    if not Student.objects.filter(user=user).exists():
        students = [
            student
            for student in Student.objects.filter(user__isnull=True)
            .filter(student_filter)
            .select_related("organization")
            if any(
                (student.personal_email and student.personal_email.lower() == address)
                or (student.org_email and student.org_email.lower() == address)
                for address in emails
                if _student_email_allowed(student, address)
            )
        ]
        if len(students) == 1:
            students[0].user = user
            students[0].save(update_fields=["user"])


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
    """Ensure this user owns a verified address without reassigning another user's."""
    from allauth.account.models import EmailAddress

    email_l = email.lower()
    existing = EmailAddress.objects.filter(email__iexact=email_l).first()
    if existing:
        return existing.user_id == user.id and existing.verified
    # Only one primary per user: set primary=True only if none exists yet
    has_primary = EmailAddress.objects.filter(user=user, primary=True).exists()
    EmailAddress.objects.create(
        user=user,
        email=email_l,
        primary=not has_primary,
        verified=True,
    )
    return True


class AccountAdapter(DefaultAccountAdapter):
    def pre_login(self, request, user, *, email, **kwargs):
        from allauth.account.internal.flows.login import get_authentication_records

        methods = get_authentication_records(request, user)
        if user.is_active and any(record.get("method") == "code" for record in methods):
            link_unclaimed_profiles(user, email)
        return super().pre_login(request, user, email=email, **kwargs)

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
        application = context.get("application")
        if application is not None and getattr(application, "organization_id", None):
            context["organization"] = application.organization
        elif "organization" not in context:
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
            try:
                if organization is not None:
                    from django.core.mail import EmailMultiAlternatives

                    from programs.utils.email_history import (
                        mark_email_history_attempted,
                        queue_email_history,
                    )
                    from programs.utils.notifications import (
                        _mark_delivery_tracking,
                        get_notification_sender,
                    )

                    from_email, _ = get_notification_sender(organization)
                    history_message = EmailMultiAlternatives(
                        subject="",
                        body="",
                        from_email=from_email,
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

                super(AccountAdapter, self).send_mail(template_prefix, email, context)
            except Exception as e:
                if history_message is not None:
                    from programs.utils.email_history import complete_email_history

                    complete_email_history([history_message], 0, e)
                logger.error(
                    "Failed to send account email (template=%s, error=%s).",
                    template_prefix,
                    type(e).__name__,
                )
            else:
                if history_message is not None:
                    from programs.utils.email_history import complete_email_history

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
        if org is not None or "org_email_settings" not in context:
            context["org_email_settings"] = get_organization_email_settings(
                org, raise_database_errors=org is not None
            )

        msg = super().render_mail(template_prefix, email, context, headers=headers)
        if org is not None:
            from programs.utils.notifications import get_notification_sender

            msg.from_email, _ = get_notification_sender(
                org, context["org_email_settings"]
            )
            msg._momentum_organization_id = org.pk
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
        allowed = False
        if email:
            allowed = _find_or_provision_user_for_email(email)
        email = super().clean_email()
        self._user = None
        if allowed and email:
            from allauth.account.models import EmailAddress

            User = get_user_model()
            verified_user_ids = EmailAddress.objects.filter(
                email__iexact=email, verified=True, user__is_active=True
            ).values_list("user_id", flat=True)
            matching_users = User.objects.filter(
                pk__in=verified_user_ids, is_active=True
            ).distinct()
            if matching_users.count() == 1:
                self._user = matching_users.first()
        return email
