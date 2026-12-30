import logging

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db.models.signals import post_delete, post_migrate, post_save, pre_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)

ROLE_GROUPS = (
    "LeadMentor",
    "Mentor",
    "Parent",
    "Student",
)


def ensure_group(name: str) -> Group:
    group, _ = Group.objects.get_or_create(name=name)
    return group


def assign_default_permissions():
    Program = apps.get_model("programs", "Program")
    program_ct = ContentType.objects.get_for_model(Program)

    # Student model may not exist on very first migrate run
    try:
        Student = apps.get_model("programs", "Student")
        student_ct = ContentType.objects.get_for_model(Student)
    except Exception:
        Student = None
        student_ct = None

    program_perms = {
        "add_program": Permission.objects.get(
            codename="add_program", content_type=program_ct
        ),
        "change_program": Permission.objects.get(
            codename="change_program", content_type=program_ct
        ),
        "delete_program": Permission.objects.get(
            codename="delete_program", content_type=program_ct
        ),
        "view_program": Permission.objects.get(
            codename="view_program", content_type=program_ct
        ),
    }

    student_perms = {}
    if student_ct:
        student_perms = {
            "add_student": Permission.objects.get(
                codename="add_student", content_type=student_ct
            ),
            "change_student": Permission.objects.get(
                codename="change_student", content_type=student_ct
            ),
            "delete_student": Permission.objects.get(
                codename="delete_student", content_type=student_ct
            ),
            "view_student": Permission.objects.get(
                codename="view_student", content_type=student_ct
            ),
        }

    lead = ensure_group("LeadMentor")
    mentor = ensure_group("Mentor")
    parent = ensure_group("Parent")
    student_group = ensure_group("Student")

    # Lead mentors: all perms. The LeadMentor group also carries the
    # review_application permission (granted by applications migration 0011).
    lead.permissions.add(*program_perms.values())
    if student_perms:
        lead.permissions.add(*student_perms.values())

    # Mentors/Parents: can manage students, view programs
    mentor.permissions.add(program_perms["view_program"])
    parent.permissions.add(program_perms["view_program"])
    if student_perms:
        mentor.permissions.add(
            student_perms["view_student"],
            student_perms["change_student"],
            student_perms["add_student"],
        )
        parent.permissions.add(
            student_perms["view_student"],
            student_perms["change_student"],
            student_perms["add_student"],
        )

    # Students: view programs, view student (object-level restrictions handled in views if needed)
    student_group.permissions.add(program_perms["view_program"])
    if student_perms:
        student_group.permissions.add(student_perms["view_student"])


@receiver(post_migrate)
def create_roles_and_permissions(sender, app_config=None, **kwargs):
    try:
        for name in ROLE_GROUPS:
            ensure_group(name)
        assign_default_permissions()
    except Exception as exc:
        # Avoid breaking migrate due to permissions wiring
        logger.debug(
            "Failed to assign default roles and permissions on post_migrate "
            "(error_type=%s)",
            type(exc).__name__,
        )


@receiver(post_save, sender="programs.Adult")
def ensure_user_in_adult_group(sender, instance, created, **kwargs):
    try:
        if instance.user_id and not instance.is_incomplete_application_profile:
            if instance.is_mentor:
                group = ensure_group("Mentor")
                instance.user.groups.add(group)
            if instance.is_parent:
                group = ensure_group("Parent")
                instance.user.groups.add(group)
    except Exception as exc:
        logger.debug(
            "Failed to add user to Adult groups (error_type=%s)",
            type(exc).__name__,
        )


PROFILE_STATE_FIELDS = {
    "adult": ("user_id", "is_mentor", "mentor_active", "is_parent", "is_alumni"),
    "student": ("user_id", "graduated"),
}


def _profile_active_roles(model_name, state):
    """Roles a profile's flags grant, from the profile or a ``values()`` dict."""

    def flag(name):
        return state[name] if isinstance(state, dict) else getattr(state, name)

    if model_name == "student":
        return set() if flag("graduated") else {"Student"}
    roles = set()
    if flag("is_mentor") and flag("mentor_active"):
        roles.add("Mentor")
    if flag("is_parent"):
        roles.add("Parent")
    if flag("is_alumni"):
        roles.add("Alumni")
    return roles


def profile_membership_targets(profile):
    """``(role, should_be_active, create_if_missing)`` implied by a profile.

    Mirrors organizations migration 0003: Mentor (active follows
    ``mentor_active``), Parent, and Alumni for an Adult; Student (active
    follows ``graduated``) for a Student. Unlinked, organization-less, and
    incomplete application profiles imply nothing.
    """
    if (
        not profile.user_id
        or profile.is_incomplete_application_profile
        or profile.organization_id is None
    ):
        return ()
    if profile._meta.model_name == "student":
        return (("Student", not profile.graduated, True),)
    return (
        ("Mentor", profile.is_mentor and profile.mentor_active, profile.is_mentor),
        ("Parent", profile.is_parent, profile.is_parent),
        ("Alumni", profile.is_alumni, profile.is_alumni),
    )


def _audit_membership_sync(profile, membership, active):
    from audit.context import get_current_request
    from audit.events import AuditEvent
    from audit.service import log_event

    request = get_current_request()
    actor = getattr(request, "user", None)
    if actor is not None and not actor.is_authenticated:
        actor = None
    verb = "activated" if active else "deactivated"
    log_event(
        event=AuditEvent.ROLE_CHANGED,
        resource=profile.user,
        actor=actor,
        organization=profile.organization,
        before={"membership": [membership.pk, membership.role, not active]},
        after={"membership": [membership.pk, membership.role, active]},
        notes=(
            f"{membership.role} membership {verb} to match the roles on "
            f"{profile._meta.verbose_name} profile #{profile.pk}."
        ),
    )


def _sync_profile_memberships(profile, granted_roles=(), revoked_roles=(), audit=True):
    """Bring a profile's memberships in line with a change to its role flags.

    * Missing memberships are created (Mentor is created inactive when
      ``mentor_active`` is off).
    * An active membership is deactivated only for roles in
      ``revoked_roles``: roles this change turned off (a Lead Mentor
      unticking the box, graduation, or a reviewed platform repair).
    * An inactive membership is re-activated only for roles in
      ``granted_roles``: roles explicitly turned on by this change (a Lead
      Mentor ticking the box, linking a student, or a platform repair). An
      inactive (retired) account is never re-activated.

    Saves that change no role flag, account linking, and backfills only
    create missing rows, so access granted directly (e.g. an invitation)
    is not removed by an unrelated edit.

    Returns the number of memberships created.
    """
    targets = profile_membership_targets(profile)
    if not targets:
        return 0

    from django.contrib.auth import get_user_model

    from organizations.models import UserOrganizationMembership

    existing = {
        membership.role: membership
        for membership in UserOrganizationMembership.objects.filter(
            user_id=profile.user_id,
            organization_id=profile.organization_id,
            role__in=[role for role, _, _ in targets],
        )
    }
    created = 0
    for role, active, create in targets:
        membership = existing.get(role)
        if membership is None:
            if create:
                _, was_created = UserOrganizationMembership.objects.get_or_create(
                    user_id=profile.user_id,
                    organization_id=profile.organization_id,
                    role=role,
                    defaults={"is_active": active},
                )
                created += int(was_created)
            continue
        if membership.is_active == active:
            continue
        if not active and role not in revoked_roles:
            continue
        if active and (
            role not in granted_roles
            or not get_user_model()
            .objects.filter(pk=profile.user_id, is_active=True)
            .exists()
        ):
            continue
        membership.is_active = active
        membership.save(update_fields=["is_active", "updated_at"])
        if audit:
            _audit_membership_sync(profile, membership, active)
    return created


def sync_adult_memberships(adult, granted_roles=(), revoked_roles=(), audit=True):
    """Sync an Adult's Mentor/Parent/Alumni memberships; see
    :func:`_sync_profile_memberships`."""
    return _sync_profile_memberships(adult, granted_roles, revoked_roles, audit)


def sync_student_memberships(student, granted_roles=(), revoked_roles=(), audit=True):
    """Sync a Student's Student membership; see
    :func:`_sync_profile_memberships`."""
    return _sync_profile_memberships(student, granted_roles, revoked_roles, audit)


def _role_changes(instance, created):
    """``(granted, revoked)``: roles this save turned on and off.

    A new profile grants its active roles and revokes nothing (it must not
    undo access granted before the profile existed). An unknown previous
    state or a re-link to another account changes nothing.
    """
    model_name = instance._meta.model_name
    now = _profile_active_roles(model_name, instance)
    previous = getattr(instance, "_previous_profile_state", None)
    if created:
        return now, set()
    if previous is None or previous["user_id"] != instance.user_id:
        return set(), set()
    before = _profile_active_roles(model_name, previous)
    return now - before, before - now


@receiver(post_save, sender="programs.Adult")
def sync_adult_org_memberships(sender, instance, created, **kwargs):
    try:
        sync_adult_memberships(instance, *_role_changes(instance, created))
    except Exception as exc:
        logger.error(
            "Failed to sync Adult organization memberships organization_id=%s error_type=%s",
            instance.organization_id,
            type(exc).__name__,
        )


@receiver(post_save, sender="programs.Student")
def sync_student_org_memberships(sender, instance, created, **kwargs):
    try:
        sync_student_memberships(instance, *_role_changes(instance, created))
    except Exception as exc:
        logger.error(
            "Failed to sync Student organization memberships organization_id=%s error_type=%s",
            instance.organization_id,
            type(exc).__name__,
        )


@receiver(post_delete, sender="programs.AdultStudentRelationship")
def audit_guardian_removed(sender, instance, **kwargs):
    """Emit GUARDIAN_REMOVED when a guardian/parent link is deleted."""
    from audit.context import get_current_request
    from audit.events import AuditEvent
    from audit.service import log_event

    try:
        adult_repr = str(instance.adult) if instance.adult_id else "Unknown"
        student_repr = str(instance.student) if instance.student_id else "Unknown"
        log_event(
            event=AuditEvent.GUARDIAN_REMOVED,
            resource=instance,
            request=get_current_request(),
            notes=(
                f"Guardian {adult_repr} removed from student {student_repr}. "
                f"Relationship was: {instance.get_relationship_to_student_display()}."
            ),
        )
    except Exception as exc:
        logger.debug(
            "Failed to audit GUARDIAN_REMOVED (error_type=%s)",
            type(exc).__name__,
        )


@receiver(post_save, sender="programs.AdultStudentRelationship")
def mark_adult_as_parent_on_relationship(sender, instance, created, **kwargs):
    """Flag an Adult as a parent when a new student relationship is made.

    Only a newly created link turns Parent on. Re-saving an existing link
    (e.g. editing the relationship type) keeps a Lead Mentor's decision to
    untick Parent; the links themselves are kept either way.
    """
    if not created:
        return
    try:
        if (
            instance.adult_id
            and not instance.adult.is_incomplete_application_profile
            and not instance.student.is_incomplete_application_profile
        ):
            adult = instance.adult
            if not adult.is_parent:
                adult.__class__.objects.filter(pk=instance.adult_id).update(
                    is_parent=True
                )
                adult.is_parent = True
            # The flag flip above uses queryset ``update()`` and therefore
            # bypasses the Adult post_save receivers; sync the Parent
            # membership here so link-time parents are recognized org-scoped.
            sync_adult_memberships(adult, granted_roles={"Parent"})
    except Exception as exc:
        logger.debug(
            "Failed to mark Adult as parent (error_type=%s)",
            type(exc).__name__,
        )


@receiver(post_save, sender="programs.Student")
def ensure_user_in_student_group(sender, instance, created, **kwargs):
    try:
        if instance.user_id and not instance.is_incomplete_application_profile:
            group = ensure_group("Student")
            instance.user.groups.add(group)
    except Exception as exc:
        logger.debug(
            "Failed to add user to Student group (error_type=%s)",
            type(exc).__name__,
        )


def _remember_profile_state(instance):
    """Load the saved role flags and linked user before this save.

    Stored on the instance so the post_save membership sync can tell which
    roles this save turned on, and reused by the link-change audit below.
    """
    instance._previous_profile_state = None
    if not instance.pk:
        return
    try:
        instance._previous_profile_state = (
            type(instance)
            ._base_manager.filter(pk=instance.pk)
            .values(*PROFILE_STATE_FIELDS[instance._meta.model_name])
            .first()
        )
    except Exception as exc:
        logger.debug(
            "Failed to load previous profile state (error_type=%s)",
            type(exc).__name__,
        )


def _audit_profile_user_link_change(instance):
    """Emit PROFILE_LINK_CHANGED whenever the user account linked to a Student
    or Adult profile is set, cleared, or re-pointed.

    Runs on pre_save so it covers every code path that writes ``user``
    (portal/admin forms, merges, alumni conversion, login provisioning). The
    active request (if any) is resolved from thread-local context so the audit
    row carries the actor/IP/session.
    """
    previous = getattr(instance, "_previous_profile_state", None)
    if previous is None:
        return
    old_user_id = previous["user_id"]
    if old_user_id == instance.user_id:
        return

    from audit.context import get_current_request
    from audit.events import AuditEvent
    from audit.service import log_event

    try:
        log_event(
            request=get_current_request(),
            event=AuditEvent.PROFILE_LINK_CHANGED,
            resource=instance,
            before={"user_id": old_user_id},
            after={"user_id": instance.user_id},
        )
    except Exception as exc:
        logger.debug(
            "Failed to audit profile user link change (error_type=%s)",
            type(exc).__name__,
        )


@receiver(pre_save, sender="programs.Student")
def audit_student_user_link_change(sender, instance, **kwargs):
    _remember_profile_state(instance)
    _audit_profile_user_link_change(instance)


@receiver(pre_save, sender="programs.Adult")
def audit_adult_user_link_change(sender, instance, **kwargs):
    _remember_profile_state(instance)
    _audit_profile_user_link_change(instance)


def notify_fee_parents(fee):
    """Send a 'new fee' notification to the parents of the fee's applicable
    active students.

    If the fee is assigned to specific students, only those students are
    notified; otherwise every active student enrolled in the fee's program is.
    """
    from .models import Enrollment, FeeAssignment

    program = fee.program
    if fee.assignments.exists():
        assignments = FeeAssignment.objects.filter(
            fee=fee, student__graduated=False
        ).select_related("student")
        student_ids = [a.student_id for a in assignments]
        # Only active enrollments for these students
        active_ids = set(
            Enrollment.objects.filter(
                program=program, active=True, student_id__in=student_ids
            ).values_list("student_id", flat=True)
        )
        candidates = [
            a.student
            for a in assignments
            if a.student_id in active_ids and not a.student.graduated
        ]
    else:
        enrollments = Enrollment.objects.filter(
            program=program, active=True, student__graduated=False
        ).select_related("student")
        candidates = [e.student for e in enrollments]

    for student in candidates:
        _send_fee_notification(student, program, fee)


@receiver(post_save, sender="programs.Fee")
def notify_parents_on_fee_added(sender, instance, created, **kwargs):
    if not created:
        return
    notify_fee_parents(instance)


@receiver(post_save, sender="programs.Enrollment")
def notify_parents_on_enrollment(sender, instance, created, **kwargs):
    if not created:
        return

    from .models import Fee

    student = instance.student
    program = instance.program

    # Find all fees for this program
    fees = Fee.objects.filter(program=program)

    for fee in fees:
        # If the fee is assigned to specific students, only notify if this student is one of them
        if (
            fee.assignments.exists()
            and not fee.assignments.filter(student=student).exists()
        ):
            continue

        _send_fee_notification(student, program, fee)


@receiver(post_save, sender="programs.FeeAssignment")
def notify_parents_on_fee_assignment(sender, instance, created, **kwargs):
    if not created:
        return

    _send_fee_notification(instance.student, instance.fee.program, instance.fee)


@receiver(post_save, sender="programs.Enrollment")
def flag_clearance_due_on_enrollment(sender, instance, created, **kwargs):
    """Auto-flag an enrollment when the enrolled student requires clearances
    but is missing at least one valid clearance.

    The requirement is derived dynamically from active background check types;
    only the clearance records themselves are stored state.
    """
    student = instance.student
    if not student:
        return

    needs = student.needs_background_check()
    if needs != instance.clearance_due:
        sender.objects.filter(pk=instance.pk).update(clearance_due=needs)


def _send_fee_notification(student, program, fee):
    from .models import Enrollment

    organization_id = fee.organization_id
    if (
        organization_id is None
        or student.organization_id != organization_id
        or program.organization_id != organization_id
    ):
        return

    # Never notify for inactive students (graduated or deactivated enrollment)
    if student.graduated:
        return
    if (
        not Enrollment.objects.for_organization(organization_id)
        .filter(
            organization_id=organization_id,
            student=student,
            student__organization_id=organization_id,
            program=program,
            program__organization_id=organization_id,
            active=True,
        )
        .exists()
    ):
        return

    parents = [
        p
        for p in student.all_parents
        if p.login_enabled and p.email_updates and p.personal_email
    ]
    if not parents:
        return

    subject = f"New Fee Added: {fee.name} for {program.name}"
    context = {
        "program": program,
        "student": student,
        "fee": fee,
    }
    recipient_list = [p.personal_email for p in parents]
    _send_finance_notification(
        subject,
        "programs/emails/fee_added.html",
        context,
        recipient_list,
        fee.organization,
        payment_guidance=True,
    )


@receiver(post_save, sender="programs.Payment")
def notify_parents_on_payment_added(sender, instance, created, **kwargs):
    if not created:
        return

    from .utils.balances import (
        InconsistentBalanceStatementError,
        TenantBalanceStatementCalculator,
    )

    student = instance.student
    program = instance.program
    parents = [
        p
        for p in student.all_parents
        if p.login_enabled and p.email_updates and p.personal_email
    ]

    if not parents:
        return

    organization = instance.organization
    if (
        organization is None
        or student.organization_id != organization.pk
        or program.organization_id != organization.pk
    ):
        return

    calculator = TenantBalanceStatementCalculator(organization, [student], [program])
    try:
        balance_data = calculator.get_balance_data(student, program)
    except InconsistentBalanceStatementError:
        return
    balance = balance_data["balance"]

    via = dict(instance.PAID_VIA_CHOICES).get(instance.paid_via, instance.paid_via)
    details = (
        f" (check #{instance.check_number})"
        if (instance.paid_via == "check" and instance.check_number)
        else ""
    )
    if instance.paid_via == "other" and instance.notes:
        details += f" — {instance.notes}"

    subject = f"Payment Recorded for {student} - {program.name}"
    context = {
        "student": student,
        "program": program,
        "payment": instance,
        "via": via,
        "details": details,
        "balance": balance,
        "entries": balance_data["entries"],
    }
    recipient_list = [p.personal_email for p in parents]
    _send_finance_notification(
        subject,
        "programs/emails/payment_recorded.html",
        context,
        recipient_list,
        organization,
        payment_guidance=True,
    )


def _send_finance_notification(
    subject,
    template_name,
    context,
    recipient_list,
    organization,
    *,
    payment_guidance=False,
):
    from organizations.utils import get_organization_payment_settings

    from .utils import send_templated_notification
    from .utils.balance_email import (
        get_balance_email_from_address,
        get_balance_email_settings,
    )

    email_settings = get_balance_email_settings(organization)
    email_context = dict(context)
    email_context["org_email_settings"] = email_settings
    if payment_guidance:
        payment_settings = get_organization_payment_settings(organization)
        email_context["payment_instructions"] = payment_settings["instructions"]
        email_context["online_payment_url"] = payment_settings["online_payment_url"]

    send_templated_notification(
        subject,
        template_name,
        email_context,
        recipient_list,
        from_email=get_balance_email_from_address(email_settings),
        reply_to=email_settings.get("reply_to_email"),
        organization=organization,
    )


def _local_lead_mentor_emails(organization_id):
    from .utils.notifications import get_local_lead_mentor_notification_emails

    return get_local_lead_mentor_notification_emails(organization_id)


@receiver(pre_save, sender="programs.SlidingScale")
def _capture_old_sliding_scale_status(sender, instance, **kwargs):
    """Stash the previous status on the instance so post_save can detect transitions."""
    if instance.pk:
        try:
            instance._old_status = (
                sender.objects.only("status").get(pk=instance.pk).status
            )
        except sender.DoesNotExist:
            instance._old_status = None
    else:
        instance._old_status = None


@receiver(post_save, sender="programs.SlidingScale")
def notify_parents_on_sliding_scale_added(sender, instance, created, **kwargs):
    from .models import SlidingScale

    student = instance.student
    if (
        instance.organization_id is None
        or student.organization_id != instance.organization_id
    ):
        return
    old_status = getattr(instance, "_old_status", None)

    if created and instance.status == SlidingScale.STATUS_PENDING:
        _notify_sliding_scale_submitted(student, instance)
        return

    if created and instance.status in (
        SlidingScale.STATUS_APPROVED,
        SlidingScale.STATUS_DECLINED,
    ):
        # Manually created directly as approved/declined (e.g. by a Lead Mentor).
        _notify_sliding_scale_processed(student, instance)
        return

    if (
        not created
        and old_status == SlidingScale.STATUS_PENDING
        and instance.status
        in (SlidingScale.STATUS_APPROVED, SlidingScale.STATUS_DECLINED)
    ):
        # Auto-delete uploaded tax/personal documents once the application has
        # been reviewed — we don't want to hold on to them.
        from audit.context import get_current_request
        from audit.service import log_deletion

        audit_request = get_current_request()
        tax_forms = instance.tax_forms.filter(
            organization_id=instance.organization_id,
            sliding_scale__organization_id=instance.organization_id,
            sliding_scale__student__organization_id=instance.organization_id,
        )
        for tax_form in tax_forms:
            log_deletion(
                resource=tax_form,
                request=audit_request,
                before={
                    "sliding_scale_id": instance.pk,
                    "student": str(student),
                    "review_status": instance.status,
                },
                notes=(
                    "Tax form auto-deleted after sliding scale review "
                    f"({instance.get_status_display()})."
                ),
            )
            try:
                tax_form.file.delete(save=False)
            except OSError:
                # The underlying file may still be locked by another
                # process (e.g. on Windows, if it was just previewed or
                # downloaded). Don't let that block the review decision —
                # the DB record is removed below regardless.
                logger.warning(
                    "Could not delete tax form file %s for SlidingScale %s; "
                    "it may still be in use by another process.",
                    tax_form.file.name,
                    instance.pk,
                )
            tax_form.delete()
        _notify_sliding_scale_processed(student, instance)


def _notify_sliding_scale_submitted(student, sliding_scale):
    from .models import Enrollment

    organization_id = sliding_scale.organization_id
    if organization_id is None or student.organization_id != organization_id:
        return

    programs = list(
        Enrollment.objects.for_organization(organization_id)
        .filter(
            organization_id=organization_id,
            student=student,
            student__organization_id=organization_id,
            program__organization_id=organization_id,
            active=True,
        )
        .values_list("program__name", flat=True)
    )

    organization = sliding_scale.organization
    context = {"student": student, "sliding_scale": sliding_scale, "programs": programs}

    parents = [
        p
        for p in student.all_parents
        if p.login_enabled and p.email_updates and p.personal_email
    ]
    if parents:
        _send_finance_notification(
            f"Sliding Scale Application Submitted for {student}",
            "programs/emails/sliding_scale_submitted.html",
            context,
            [p.personal_email for p in parents],
            organization,
        )

    reviewer_emails = _local_lead_mentor_emails(organization_id)
    if reviewer_emails:
        _send_finance_notification(
            "New Sliding Scale Application to Review",
            "programs/emails/sliding_scale_submitted_lead_mentor.html",
            {},
            reviewer_emails,
            organization,
        )


def _notify_sliding_scale_processed(student, sliding_scale):
    from .models import Enrollment

    organization_id = sliding_scale.organization_id
    if organization_id is None or student.organization_id != organization_id:
        return

    programs = list(
        Enrollment.objects.for_organization(organization_id)
        .filter(
            organization_id=organization_id,
            student=student,
            student__organization_id=organization_id,
            program__organization_id=organization_id,
            active=True,
        )
        .values_list("program__name", flat=True)
    )

    parents = [
        p
        for p in student.all_parents
        if p.login_enabled and p.email_updates and p.personal_email
    ]
    if not parents:
        return

    verb = "Approved" if sliding_scale.status == "approved" else "Update"
    subject = f"Sliding Scale Application {verb} for {student}"
    context = {
        "student": student,
        "sliding_scale": sliding_scale,
        "programs": programs,
    }
    _send_finance_notification(
        subject,
        "programs/emails/sliding_scale_processed.html",
        context,
        [p.personal_email for p in parents],
        sliding_scale.organization,
    )
