"""Compatibility import endpoints.

The UI uses the import wizard (upload -> map columns -> preview -> commit).
These endpoints remain for backwards compatibility and existing links/forms.
They parse the uploaded CSV using the same framework and default mappings.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.views.generic import View

from programs.utils import redirect_back
from programs.utils.importing.engine import parse_mapped_row
from programs.utils.importing.framework import (
    guess_mapping,
    log_import,
    read_csv_upload,
)
from programs.utils.importing.registry import get_import_spec
from programs.utils.importing.spec import (
    POLICY_ADD_ONLY,
    POLICY_OVERWRITE,
    ImportContext,
)

from .mixins import (
    SharedSchoolCatalogPermissionRequiredMixin,
    TenantLeadMentorPermissionRequiredMixin,
)


def _request_organization(request):
    organization = getattr(request, "organization", None)
    if organization is None:
        raise Http404
    return organization


class _CompatImportView(LoginRequiredMixin, View):
    spec_key = ""
    permission_required = None
    any_permission_required = ()

    def has_import_permission(self, request):
        if request.user.is_superuser:
            return True
        perms = list(self.any_permission_required) or (
            [self.permission_required] if self.permission_required else []
        )
        if not perms:
            return True
        return any(request.user.has_perm(p) for p in perms)

    def post(self, request):
        spec = get_import_spec(self.spec_key)
        if not spec:
            raise Http404
        organization = _request_organization(request)
        if not self.has_import_permission(request):
            messages.error(request, "You do not have permission to import this data.")
            return redirect_back(request, "import_dashboard")

        file = request.FILES.get("file")
        if not file:
            log_import(spec.key, request, "rejected", "NoFile")
            messages.error(request, "No file uploaded.")
            return redirect_back(request, "import_dashboard")
        name = (file.name or "").lower()
        if not name.endswith(".csv"):
            log_import(spec.key, request, "rejected", "UnsupportedFileType")
            messages.error(request, "Unsupported file type. Please upload CSV.")
            return redirect_back(request, "import_dashboard")
        overwrite = request.POST.get("overwrite") == "1"
        policy = POLICY_OVERWRITE if overwrite else POLICY_ADD_ONLY
        dry_run = request.POST.get("dry_run") in ("1", "on", "true", "True")
        import_options = {"match_mode": spec.default_match}
        if spec.key == "enrollments":
            import_options["program_id"] = request.POST.get("program_id")
        import_context = ImportContext(
            organization=organization,
            user=request.user,
            request=request,
            options=import_options,
        )

        try:
            headers, rows = read_csv_upload(file)
        except Exception as e:
            log_import(spec.key, request, "failed", type(e).__name__)
            messages.error(request, f"Import failed: {e}")
            return redirect_back(request, "import_dashboard")

        mapping = guess_mapping(headers, spec.fields)
        created = updated = skipped = errors = unchanged = 0
        for raw_row in rows:
            if not any(
                str(value).strip() for value in raw_row.values() if value is not None
            ):
                skipped += 1
                continue
            parsed, errs = parse_mapped_row(raw_row, mapping, spec)
            if errs:
                errors += 1
                continue
            try:
                with transaction.atomic():
                    row_result = spec.commit_row(
                        parsed, import_context, policy, dry_run=dry_run
                    )
                    if dry_run:
                        transaction.set_rollback(True)
            except Exception:
                errors += 1
                continue
            action = getattr(row_result, "action", "error")
            if action == "create":
                created += 1
            elif action == "update":
                updated += 1
            elif action == "unchanged":
                unchanged += 1
            elif action == "skip":
                skipped += 1
            else:
                errors += 1

        if dry_run:
            messages.success(
                request,
                f"Dry run: {created} would be created, {updated} would be updated, {unchanged} unchanged, {skipped} skipped, {errors} errors.",
            )
        elif created or updated:
            messages.success(
                request,
                f"Imported {created} new, updated {updated}. Unchanged {unchanged}. Skipped {skipped}. Errors {errors}.",
            )
        else:
            messages.info(
                request,
                f"No rows imported. Unchanged {unchanged}. Skipped {skipped}. Errors {errors}.",
            )
        log_import(
            spec.key,
            request,
            "completed",
            created=created,
            updated=updated,
            skipped=skipped,
            unchanged=unchanged,
            errors=errors,
            dry_run=dry_run,
        )
        return redirect_back(request, "import_dashboard")


class StudentImportView(_CompatImportView, TenantLeadMentorPermissionRequiredMixin):
    permission_required = "programs.add_student"
    spec_key = "students"


class ParentImportView(_CompatImportView, TenantLeadMentorPermissionRequiredMixin):
    permission_required = "programs.add_adult"
    spec_key = "parents"


class RelationshipImportView(
    _CompatImportView, TenantLeadMentorPermissionRequiredMixin
):
    permission_required = "programs.change_student"
    spec_key = "relationships"


class MentorImportView(_CompatImportView, TenantLeadMentorPermissionRequiredMixin):
    permission_required = "programs.add_adult"
    spec_key = "mentors"


class SchoolImportView(SharedSchoolCatalogPermissionRequiredMixin, _CompatImportView):
    """School import uses shared-catalog admin scoping.
    Row-level logic enforces add_school for creates and change_school for updates."""

    permission_required = "programs.add_school"
    any_permission_required = ("programs.add_school", "programs.change_school")
    spec_key = "schools"

    def has_permission(self):
        if getattr(self.request.user, "is_superuser", False):
            return True
        self.permission_required = "programs.add_school"
        if super().has_permission():
            return True
        self.permission_required = "programs.change_school"
        return super().has_permission()

    def has_import_permission(self, request):
        return self.has_permission()
