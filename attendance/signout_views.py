import base64
import binascii

from django.core.exceptions import ValidationError
from django.db.models import Prefetch, Q, Value
from django.db.models.functions import Coalesce, Lower, NullIf
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie

from programs.models import AdultStudentRelationship
from programs.permission_views import can_user_read, get_user_role

from .models import DigitalSignout, DigitalSignoutConfig, StudentPresence
from .signout_utils import _clear_unlocked, _is_unlocked, _set_unlocked


def _get_config_or_404(config_id, organization):
    if organization is None or not organization.is_active:
        raise Http404("Sign-out station not found or inactive.")
    try:
        return DigitalSignoutConfig.objects.select_related("program").get(
            pk=config_id,
            is_active=True,
            organization=organization,
            program__organization=organization,
        )
    except DigitalSignoutConfig.DoesNotExist:
        raise Http404("Sign-out station not found or inactive.")


def _active_students(program):
    """Active (non-graduated) students with an active enrollment in `program`."""
    organization = program.organization
    return (
        program.students.select_related("user")
        .prefetch_related(
            Prefetch(
                "adultstudentrelationship_set",
                queryset=AdultStudentRelationship.objects.filter(
                    organization=organization,
                    student__organization=organization,
                    adult__organization=organization,
                    adult__is_parent=True,
                ).select_related("adult"),
                to_attr="_parent_relationships",
            )
        )
        .filter(
            organization=organization,
            enrollment__program=program,
            enrollment__organization=organization,
            enrollment__active=True,
            graduated=False,
        )
        .distinct()
        .annotate(
            sort_first=Lower(
                Coalesce(NullIf("preferred_first_name", Value("")), "legal_first_name")
            ),
            sort_last=Lower("last_name"),
        )
        .order_by("sort_first", "sort_last")
    )


def _decode_signature(data_url):
    """Decode a `data:image/png;base64,...` string to raw bytes.

    Returns raw bytes, or raises ``ValidationError`` if the payload isn't a
    valid PNG data URL.
    """
    png_data_url_prefix = "data:image/png;base64,"
    if not data_url or not data_url.startswith(png_data_url_prefix):
        raise ValidationError("Invalid signature image format.")
    encoded_signature = data_url.removeprefix(png_data_url_prefix)
    try:
        png_bytes = base64.b64decode(encoded_signature, validate=True)
    except (binascii.Error, ValueError):
        raise ValidationError("Invalid signature image data.")
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValidationError("Signature must be a PNG image.")
    if len(png_bytes) < 64:
        raise ValidationError("Signature appears to be empty.")
    return png_bytes


def _station_url(config_id, query=""):
    """Relative URL to this station, with an optional query string."""
    path = reverse("digital_signout", args=[config_id])
    return f"{path}?{query}" if query else path


def _confirmation_url(request, config_id, signout_pk):
    """Absolute URL to this station's confirmation page for a signout."""
    return request.build_absolute_uri(_station_url(config_id, f"done={signout_pk}"))


def _upload_signature_bytes(signout, png_bytes, ext="png"):
    """Write decoded PNG bytes to the model's FileField."""
    from django.core.files.base import ContentFile

    filename = f"signature_{timezone.now():%Y%m%d_%H%M%S%f}.{ext}"
    signout.signature.save(filename, ContentFile(png_bytes), save=False)


@ensure_csrf_cookie
def digital_signout(request, config_id):
    """Public digital sign-out page (login-exempt tablet UI).

    The sign-out form is only shown once a mentor has unlocked the station from
    the program page (HttpOnly cookie). Otherwise an "unlock needed" message is
    shown. GET renders the pick-a-student + draw-a-signature form. POST
    validates the submission and records a :class:`DigitalSignout`. Students
    already signed out today are shown dimmed and can be undone with an
    ``undo`` POST (with confirmation) so a mistake can be corrected.
    """
    config = _get_config_or_404(config_id, getattr(request, "organization", None))
    program = config.program
    today = timezone.localdate()
    # Students default to absent: only those explicitly marked present today
    # appear on the picker so a parent can sign them out.
    today_present_ids = set(
        StudentPresence.objects.filter(
            organization=config.organization,
            program=program,
            student__organization=config.organization,
            date=today,
            status=StudentPresence.PRESENT,
        ).values_list("student_id", flat=True)
    )
    students = [
        student
        for student in _active_students(program)
        if student.pk in today_present_ids
    ]
    is_unlocked = _is_unlocked(request, config)

    can_direct_unlock = False
    if request.user.is_authenticated:
        role = get_user_role(request.user, org=config.organization)
        if role in ("LeadMentor", "Mentor") and can_user_read(
            request.user, "programs", program
        ):
            can_direct_unlock = True

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "direct_unlock" and can_direct_unlock:
            response = redirect(_station_url(config.pk))
            _set_unlocked(response, config)
            return response
        if action == "lock":
            response = redirect(_station_url(config.pk))
            _clear_unlocked(response, config)
            return response

    if not is_unlocked:
        return render(
            request,
            "kiosk/signout.html",
            {
                "config": config,
                "program": program,
                "is_unlocked": False,
                "can_direct_unlock": can_direct_unlock,
            },
        )

    # Attach today's sign-out (if any) to each student so the template can dim
    # already-signed-out students and offer an undo.
    today_signouts = {
        so.student_id: so
        for so in DigitalSignout.objects.filter(
            organization=config.organization,
            config=config,
            program=program,
            student__organization=config.organization,
            signed_at__date=today,
        ).select_related("student")
    }
    for student in students:
        student.today_signout = today_signouts.get(student.pk)

    # Parent/guardian display names per student, so the form can offer a
    # dropdown of who is signing out (from the student's linked accounts).
    parents_by_student = {
        student.pk: [
            relationship.adult.display_name
            for relationship in student._parent_relationships
        ]
        for student in students
    }

    def form_context(**extra):
        context = {
            "config": config,
            "program": program,
            "students": students,
            "parents_by_student": parents_by_student,
            "is_unlocked": True,
        }
        context.update(extra)
        return context

    if request.method == "POST":
        if request.POST.get("action") == "undo":
            return _handle_undo(request, config, students, form_context)
        return _handle_signout_submit(request, config, students, form_context)

    done = request.GET.get("done")
    confirmation = None
    if done:
        try:
            confirmation = (
                DigitalSignout.objects.select_related("student")
                .filter(
                    organization=config.organization,
                    program=program,
                    config=config,
                    pk=int(done),
                )
                .filter(
                    Q(student__isnull=True)
                    | Q(student__organization=config.organization)
                )
                .get()
            )
        except (ValueError, DigitalSignout.DoesNotExist):
            confirmation = None

    if confirmation is not None:
        return render(
            request,
            "kiosk/signout.html",
            form_context(success=True, signout=confirmation),
        )

    return render(
        request,
        "kiosk/signout.html",
        form_context(notice=request.GET.get("notice")),
    )


def _handle_undo(request, config, students, form_context):
    """Delete today's sign-out for this station (after user confirmation)."""
    signout_id = request.POST.get("signout_id")
    today = timezone.localdate()
    target = None
    if signout_id:
        try:
            target = DigitalSignout.objects.filter(
                organization=config.organization,
                config=config,
                program=config.program,
                student__organization=config.organization,
                signed_at__date=today,
            ).get(pk=int(signout_id))
        except (ValueError, DigitalSignout.DoesNotExist):
            target = None

    if target is not None:
        target.delete()

    return redirect(_station_url(config.pk, "notice=undone"))


def _handle_signout_submit(request, config, students, form_context):
    """Validate and record a student sign-out (PRG -> confirmation URL)."""
    error = None
    student = None
    signed_by_name = (request.POST.get("signed_by_name") or "").strip()
    signature_payload = request.POST.get("signature") or ""

    student_id = request.POST.get("student_id")
    if not student_id:
        error = "Please select one of your students to sign out."
    else:
        student = next(
            (
                candidate_student
                for candidate_student in students
                if str(candidate_student.pk) == str(student_id)
            ),
            None,
        )
        if student is None:
            error = "Please select one of your students to sign out."

    if not error and not signed_by_name:
        error = "Please enter your name."

    png_bytes = None
    if not error:
        try:
            png_bytes = _decode_signature(signature_payload)
        except ValidationError as exc:
            error = exc.messages[0]

    if not error and getattr(student, "today_signout", None):
        error = (
            f"{student.display_name} is already signed out today. Tap their "
            "name and confirm Undo to correct it."
        )

    if error:
        return render(
            request,
            "kiosk/signout.html",
            form_context(
                error=error,
                selected_student=student,
                signed_by_name=signed_by_name,
            ),
            status=400,
        )

    signout = DigitalSignout(
        organization=config.organization,
        config=config,
        program=config.program,
        student=student,
        signed_by_name=signed_by_name,
        signed_at=timezone.now(),
    )
    _upload_signature_bytes(signout, png_bytes)
    signout.save()

    # PRG: redirect to a GET confirmation page (never re-render a POST).
    # Reloading / clicking "Done" afterwards is a plain GET, so the browser
    # never asks to re-submit form data and no duplicate signout is created.
    return redirect(_confirmation_url(request, config.pk, signout.pk))
