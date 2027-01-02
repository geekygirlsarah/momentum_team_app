import re
from difflib import SequenceMatcher

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core import signing
from django.db import transaction
from django.db.models import Count, Q
from django.db.models.functions import Lower
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views import View

from applications.models import Application, ApplicationStudentDraft
from audit.events import AuditEvent
from audit.service import log_event
from programs.models import NCESSchool, School, Student
from programs.permission_views import can_user_write, user_is_lead_mentor

SALT = "programs.school-reconciliation"
ACTIVE_STATUSES = (
    Application.Status.DRAFT,
    Application.Status.EMAIL_VERIFIED,
    Application.Status.AWAITING_PARENT,
)


def _normalized(value):
    return " ".join(re.findall(r"\w+", (value or "").casefold()))


def _suggestions(school):
    queryset = NCESSchool.objects.all()
    if school.state:
        queryset = queryset.filter(state__iexact=school.state)
    elif school.city:
        queryset = queryset.filter(city__iexact=school.city)
    else:
        words = [word for word in _normalized(school.name).split() if len(word) >= 3]
        if not words:
            return []
        queryset = queryset.filter(name__icontains=words[0])
    target = _normalized(school.name)
    ranked = []
    for candidate in queryset.iterator():
        score = SequenceMatcher(None, target, _normalized(candidate.name)).ratio()
        if score >= 0.55:
            if school.city and _normalized(school.city) == _normalized(candidate.city):
                score += 0.1
            ranked.append((score, candidate))
    ranked.sort(key=lambda item: (-item[0], item[1].name, item[1].pk))
    return [candidate for _, candidate in ranked[:5]]


def _drafts(organization, school):
    return ApplicationStudentDraft.objects.for_organization(organization).filter(
        application__organization=organization,
        application__profile_workflow_version=1,
        application__status__in=ACTIVE_STATUSES,
        application__superseded_at__isnull=True,
        nces_school__isnull=True,
        is_homeschooled=False,
        school_name__iexact=school.name,
    )


def _school_snapshot(school):
    return [school.name, school.city, school.state, school.zip_code, school.district_id]


def _catalog_snapshot(catalog):
    return [
        catalog.name,
        catalog.street,
        catalog.city,
        catalog.state,
        catalog.zip_code,
        catalog.school_type,
        catalog.source_school_year,
    ]


def _student_snapshot(students):
    return [
        [
            student.pk,
            student.profile_revision,
            student.nces_school_id,
            student.school_name_other,
            student.is_homeschooled,
        ]
        for student in students
    ]


def _draft_snapshot(drafts):
    return [
        [
            draft.pk,
            draft.revision,
            draft.application_id,
            draft.application.status,
            draft.school_name,
            draft.school_not_listed,
            draft.is_homeschooled,
        ]
        for draft in drafts
    ]


class SchoolReconciliationView(LoginRequiredMixin, UserPassesTestMixin, View):
    template_name = "schools/reconciliation.html"

    def test_func(self):
        org = getattr(self.request, "organization", None)
        return bool(org and user_is_lead_mentor(self.request.user, org=org))

    def get(self, request):
        org = request.organization
        schools = list(
            School.objects.for_organization(org).annotate(
                student_count=Count(
                    "students",
                    filter=Q(
                        students__organization=org,
                        students__is_incomplete_application_profile=False,
                    ),
                ),
                eligible_count=Count(
                    "students",
                    filter=Q(
                        students__organization=org,
                        students__is_incomplete_application_profile=False,
                        students__nces_school__isnull=True,
                        students__is_homeschooled=False,
                    )
                    & (
                        Q(students__school_name_other__isnull=True)
                        | Q(students__school_name_other="")
                    ),
                ),
            )
        )
        draft_counts = dict(
            ApplicationStudentDraft.objects.for_organization(org)
            .filter(
                application__organization=org,
                application__profile_workflow_version=1,
                application__status__in=ACTIVE_STATUSES,
                application__superseded_at__isnull=True,
                nces_school__isnull=True,
                is_homeschooled=False,
            )
            .annotate(school_key=Lower("school_name"))
            .values_list("school_key")
            .annotate(total=Count("pk"))
        )
        for school in schools:
            school.draft_count = draft_counts.get(school.name.lower(), 0)
        selected = next(
            (
                school
                for school in schools
                if str(school.pk) == request.GET.get("school")
            ),
            None,
        )
        show_empty = request.GET.get("show_empty") == "1"
        if not show_empty:
            schools = [
                school
                for school in schools
                if school.student_count or school.draft_count
            ]
        context = {"schools": schools, "selected": selected, "show_empty": show_empty}
        if selected:
            query = request.GET.get("q", "").strip()[:100]
            results = NCESSchool.objects.none()
            if len(query) >= 2:
                results = NCESSchool.objects.all()
                for word in query.split():
                    results = results.filter(
                        Q(name__icontains=word)
                        | Q(city__icontains=word)
                        | Q(state__iexact=word)
                        | Q(zip_code__startswith=word)
                        | Q(catalog_id__icontains=word)
                    )
                results = results.order_by("name", "state", "city")[:20]
            context.update(
                suggestions=_suggestions(selected),
                results=results,
                query=query,
                drafts=_drafts(org, selected)
                .select_related("application")
                .order_by("pk"),
            )
        return render(request, self.template_name, context)

    def post(self, request):
        if request.POST.get("action") == "preview":
            return self.preview(request)
        if request.POST.get("action") == "apply":
            return self.apply(request)
        return HttpResponseBadRequest("Invalid action.")

    def preview(self, request):
        org = request.organization
        school_id = request.POST.get("school", "")
        draft_ids = request.POST.getlist("drafts")
        if not school_id.isdigit() or any(not pk.isdigit() for pk in draft_ids):
            return HttpResponseBadRequest("Invalid selection.")
        if len(set(draft_ids)) != len(draft_ids):
            return HttpResponseBadRequest("Invalid selection.")
        school = School.objects.for_organization(org).filter(pk=school_id).first()
        catalog = NCESSchool.objects.filter(pk=request.POST.get("catalog", "")).first()
        if not school or not catalog:
            return HttpResponseBadRequest("Invalid selection.")
        students = list(
            Student.objects.for_organization(org).filter(school=school).order_by("pk")
        )
        drafts = list(
            _drafts(org, school)
            .filter(pk__in=draft_ids)
            .select_related("application")
            .order_by("pk")
        )
        if len(drafts) != len(draft_ids):
            return HttpResponseBadRequest("Invalid selection.")
        eligible = [
            s
            for s in students
            if not s.is_homeschooled
            and not s.nces_school_id
            and not s.school_name_other
        ]
        if any(
            not can_user_write(request.user, "student_info", s, org=org)
            for s in eligible
        ):
            return HttpResponseBadRequest("Selection unavailable.")
        if not eligible and not drafts:
            return HttpResponseBadRequest("No eligible records selected.")
        data = {
            "org": org.pk,
            "user": request.user.pk,
            "school": school.pk,
            "school_state": _school_snapshot(school),
            "catalog": catalog.pk,
            "catalog_state": _catalog_snapshot(catalog),
            "students": _student_snapshot(students),
            "drafts": _draft_snapshot(drafts),
        }
        return render(
            request,
            self.template_name,
            {
                "preview_token": signing.dumps(data, salt=SALT, compress=True),
                "preview_school": school,
                "preview_catalog": catalog,
                "eligible": eligible,
                "preserved_count": len(students) - len(eligible),
                "selected_drafts": drafts,
            },
        )

    def apply(self, request):
        try:
            data = signing.loads(request.POST.get("token", ""), salt=SALT, max_age=900)
        except signing.BadSignature:
            return HttpResponseBadRequest("Invalid or expired preview.")
        org = request.organization
        if data.get("org") != org.pk or data.get("user") != request.user.pk:
            return HttpResponseBadRequest("Invalid preview.")
        with transaction.atomic():
            school = (
                School.objects.for_organization(org)
                .select_for_update()
                .filter(pk=data["school"])
                .first()
            )
            catalog = (
                NCESSchool.objects.select_for_update()
                .filter(pk=data["catalog"])
                .first()
            )
            if (
                not school
                or not catalog
                or _school_snapshot(school) != data["school_state"]
                or _catalog_snapshot(catalog) != data["catalog_state"]
            ):
                return HttpResponseBadRequest("Preview changed. Please start again.")
            draft_ids = [row[0] for row in data["drafts"]]
            app_ids = [row[2] for row in data["drafts"]]
            list(
                Application.objects.for_organization(org)
                .select_for_update()
                .filter(pk__in=app_ids)
                .order_by("pk")
            )
            students = list(
                Student.objects.for_organization(org)
                .select_for_update()
                .filter(school=school)
                .order_by("pk")
            )
            drafts = list(
                _drafts(org, school)
                .select_for_update()
                .filter(pk__in=draft_ids)
                .select_related("application")
                .order_by("pk")
            )
            if (
                _student_snapshot(students) != data["students"]
                or _draft_snapshot(drafts) != data["drafts"]
            ):
                return HttpResponseBadRequest("Preview changed. Please start again.")
            eligible = [
                s
                for s in students
                if not s.is_homeschooled
                and not s.nces_school_id
                and not s.school_name_other
            ]
            if any(
                not can_user_write(request.user, "student_info", s, org=org)
                for s in eligible
            ) or (not eligible and not drafts):
                return HttpResponseBadRequest("Selection unavailable.")
            Student.objects.for_organization(org).filter(
                pk__in=[s.pk for s in eligible]
            ).update(nces_school=catalog)
            ApplicationStudentDraft.objects.for_organization(org).filter(
                pk__in=draft_ids
            ).update(
                nces_school=catalog, school_name=str(catalog), school_not_listed=False
            )
            event = log_event(
                request=request,
                event=AuditEvent.RECORD_UPDATED,
                resource=school,
                before={
                    "student_ids": [s.pk for s in eligible],
                    "draft_ids": draft_ids,
                },
                after={
                    "nces_school_id": catalog.pk,
                    "student_count": len(eligible),
                    "draft_count": len(drafts),
                },
                notes="Confirmed legacy school reconciliation.",
            )
            if event is None:
                raise RuntimeError("Could not audit school reconciliation.")
        messages.success(request, "School reconciliation applied.")
        return redirect("school_reconciliation")
