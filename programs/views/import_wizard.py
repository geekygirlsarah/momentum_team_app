from __future__ import annotations

import csv
import io

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views import View

from programs.models import Program
from programs.permission_views import can_user_write
from programs.utils.importing.engine import parse_mapped_row
from programs.utils.importing.framework import (
    guess_mapping,
    log_import,
    read_csv_upload,
)
from programs.utils.importing.registry import get_import_spec, get_import_specs
from programs.utils.importing.spec import (
    POLICY_ADD_ONLY,
    UPDATE_POLICIES,
    ImportContext,
    RowResult,
)
from programs.utils.importing.staging import delete_staged, load_staged, save_staged


def _org(request):
    org = getattr(request, "organization", None)
    if org is None:
        raise Http404
    return org


def _can_view_imports(request):
    org = getattr(request, "organization", None)
    if org is None:
        return False
    if request.user.is_superuser:
        return True
    from organizations.models import UserOrganizationMembership

    return UserOrganizationMembership.objects.filter(
        user=request.user, organization=org, is_active=True
    ).exists()


class ImportDashboardView(LoginRequiredMixin, UserPassesTestMixin, View):
    """Legacy entry point: consolidated into Portal Settings > Imports."""

    def test_func(self):
        # Only enforce tenant-context access here; org role/permission is handled
        # by Portal Settings. Preserve legacy no-org redirect behavior.
        org = getattr(self.request, "organization", None)
        if org is None:
            return False
        return self.request.user.is_authenticated

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            return redirect("home")
        return super().handle_no_permission()

    def get(self, request):
        if getattr(request, "organization", None) is None:
            return redirect("home")
        return redirect("/programs/settings/?tab=imports")


class ImportWizardView(LoginRequiredMixin, UserPassesTestMixin, View):
    template_name = "imports/wizard.html"

    def dispatch(self, request, *args, **kwargs):
        self.spec = get_import_spec(kwargs.get("spec_key", ""))
        if not self.spec:
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def test_func(self):
        # base access check; object-level/per-row enforced later for sensitive types
        request = self.request
        if not _can_view_imports(request):
            return False
        # allow access to page; actual commit checks permission
        return True

    def _context(self, request, **extra):
        org = _org(request)
        ctx = {
            "spec": self.spec,
            "policies": UPDATE_POLICIES,
            "programs": Program.objects.for_organization(org).order_by("name"),
            "attendance_programs": [
                p
                for p in Program.objects.for_organization(org).order_by("name")
                if p.has_feature("attendance")
            ],
        }
        ctx.update(extra)
        return ctx

    def get(self, request, spec_key):
        token = request.GET.get("token", "")
        staged = (
            load_staged(_org(request).pk, request.user.pk, token) if token else None
        )
        if not staged:
            return render(
                request, self.template_name, self._context(request, step="upload")
            )
        return self._render_map(request, staged)

    def post(self, request, spec_key):
        org = _org(request)
        action = request.POST.get("action", "upload")

        if action == "cancel":
            token = request.POST.get("token", "")
            if token:
                delete_staged(org.pk, token)
            messages.info(request, "Import canceled.")
            return redirect("/programs/settings/?tab=imports")

        if action == "upload":
            return self._handle_upload(request, org)

        token = request.POST.get("token", "")
        staged = load_staged(org.pk, request.user.pk, token)
        if not staged:
            messages.error(
                request,
                "That import session expired or was not found. Please upload the file again.",
            )
            return redirect("import_wizard", spec_key=self.spec.key)

        if action == "map":
            return self._handle_map(request, org, staged)
        if action == "commit":
            return self._handle_commit(request, org, staged)

        messages.error(request, "Unknown import action.")
        return redirect("import_wizard", spec_key=self.spec.key)

    def _handle_upload(self, request, org):
        # permission gate
        if not request.user.is_superuser:
            if self.spec.key == "background_checks":
                # per-row object permission is enforced; require at least staff-level background-check access
                from programs.permission_views import can_user_write

                if not can_user_write(request.user, "background_checks", org=org):
                    messages.error(
                        request, "You do not have permission to import this data."
                    )
                    return redirect("/programs/settings/?tab=imports")
            elif self.spec.key == "schools":
                if not (
                    request.user.has_perm(self.spec.permission)
                    or request.user.has_perm("programs.change_school")
                ):
                    messages.error(
                        request, "You do not have permission to import this data."
                    )
                    return redirect("/programs/settings/?tab=imports")
            else:
                if not request.user.has_perm(self.spec.permission):
                    messages.error(
                        request, "You do not have permission to import this data."
                    )
                    return redirect("/programs/settings/?tab=imports")

        upload = request.FILES.get("file")
        if not upload:
            messages.error(request, "Choose a CSV file to upload.")
            return render(
                request, self.template_name, self._context(request, step="upload")
            )
        name = (upload.name or "").lower()
        if not name.endswith(".csv"):
            messages.error(
                request,
                "Please upload a .csv file. (You can save an Excel sheet as CSV.)",
            )
            return render(
                request, self.template_name, self._context(request, step="upload")
            )
        try:
            headers, rows = read_csv_upload(upload)
        except Exception as e:
            messages.error(request, f"Could not read that CSV file: {e}")
            return render(
                request, self.template_name, self._context(request, step="upload")
            )
        if not rows:
            messages.error(request, "The CSV file has no data rows.")
            return render(
                request, self.template_name, self._context(request, step="upload")
            )

        options = {}
        for opt in self.spec.extra_options:
            val = request.POST.get(opt["name"], "")
            if val:
                options[opt["name"]] = val
        # special: enrollment needs program_id
        if self.spec.key == "enrollments":
            options["program_id"] = request.POST.get("program_id") or ""
            if not options["program_id"]:
                messages.error(
                    request, "Select a program before uploading an enrollment CSV."
                )
                return render(
                    request, self.template_name, self._context(request, step="upload")
                )
            # validate program belongs to org
            if (
                not Program.objects.for_organization(org)
                .filter(pk=options["program_id"])
                .exists()
            ):
                messages.error(request, "Selected program was not found.")
                return render(
                    request, self.template_name, self._context(request, step="upload")
                )

        mapping = guess_mapping(headers, self.spec.fields)
        payload = {
            "spec_key": self.spec.key,
            "headers": headers,
            "rows": rows,
            "mapping": mapping,
            "match_mode": self.spec.default_match,
            "policy": self.spec.default_policy,
            "options": options,
            "filename": upload.name,
        }
        token = save_staged(org.pk, request.user.pk, payload)
        staged = load_staged(org.pk, request.user.pk, token)
        return self._render_map(request, staged)

    def _render_map(self, request, staged):
        headers = staged.get("headers", [])
        rows = staged.get("rows", [])
        mapping = staged.get("mapping", {})
        sample_rows = rows[:3]
        field_choices = [("", "— Ignore this column —")] + [
            (f.key, f.label + (" *" if f.required else "")) for f in self.spec.fields
        ]
        columns = []
        for header in headers:
            samples = []
            for r in sample_rows:
                v = r.get(header)
                if v is None:
                    continue
                s = str(v).strip()
                if s:
                    samples.append(s)
            columns.append(
                {
                    "header": header,
                    "selected": mapping.get(header, ""),
                    "samples": samples[:2],
                }
            )
        return render(
            request,
            self.template_name,
            self._context(
                request,
                step="map",
                token=staged.get("token")
                or request.GET.get("token")
                or request.POST.get("token", ""),
                columns=columns,
                field_choices=field_choices,
                sample_rows=sample_rows,
                row_count=len(rows),
                mapping=mapping,
                match_mode=staged.get("match_mode", self.spec.default_match),
                policy=staged.get("policy", self.spec.default_policy),
                options=staged.get("options", {}),
                filename=staged.get("filename", ""),
            ),
        )

    def _handle_map(self, request, org, staged):
        headers = staged.get("headers", [])
        mapping = {}
        used = {}
        errors = []
        for header in headers:
            key = request.POST.get(f"map__{header}", "")
            mapping[header] = key
            if key:
                if key in used:
                    errors.append(
                        f'"{self.spec.get_field(key).label if self.spec.get_field(key) else key}" is mapped more than once.'
                    )
                used[key] = header
        # required fields must be mapped
        for field_def in self.spec.fields:
            if field_def.required and field_def.key not in used:
                errors.append(f'Required field "{field_def.label}" is not mapped.')
        policy = request.POST.get("policy", self.spec.default_policy)
        valid_policies = {p[0] for p in UPDATE_POLICIES}
        if policy not in valid_policies:
            policy = self.spec.default_policy
        match_mode = request.POST.get("match_mode", self.spec.default_match)
        valid_matches = {m[0] for m in self.spec.match_fields}
        if match_mode not in valid_matches:
            match_mode = self.spec.default_match

        options = staged.get("options", {})
        # allow program_id override only for enrollment
        if self.spec.key == "enrollments":
            program_id = request.POST.get("program_id") or options.get("program_id")
            if (
                not program_id
                or not Program.objects.for_organization(org)
                .filter(pk=program_id)
                .exists()
            ):
                errors.append("Select a valid program.")
            options["program_id"] = program_id

        staged["mapping"] = mapping
        staged["policy"] = policy
        staged["match_mode"] = match_mode
        staged["options"] = options
        token = request.POST.get("token")
        # re-save staged with updated mapping
        import json
        import time

        from programs.models.fields import get_fernet
        from programs.utils.importing.staging import _path_for

        staged["created_at"] = time.time()  # refresh TTL
        data = json.dumps(staged, ensure_ascii=False, default=str).encode("utf-8")
        path = _path_for(org.pk, token)
        path.write_bytes(get_fernet().encrypt(data))

        if errors:
            for e in errors[:8]:
                messages.error(request, e)
            return self._render_map(request, staged)

        # Build preview
        return self._render_preview(request, staged)

    def _render_preview(self, request, staged):
        rows = staged.get("rows", [])
        mapping = staged.get("mapping", {})
        policy = staged.get("policy", self.spec.default_policy)
        options = staged.get("options", {})
        options["match_mode"] = staged.get("match_mode", self.spec.default_match)
        ctx = ImportContext(
            organization=_org(request),
            user=request.user,
            request=request,
            options=options,
        )

        preview_results = []
        counts = {"create": 0, "update": 0, "skip": 0, "error": 0, "unchanged": 0}
        for i, raw in enumerate(rows[:50], start=2):  # header is row 1
            from . import engine as _engine

            # We do a dry-run style preview by using commit_row inside rolled-back transaction.
            parsed, errs = parse_mapped_row(raw, mapping, self.spec)
            if errs:
                res = type(
                    "R",
                    (),
                    {"row_number": i, "action": "error", "message": " ".join(errs)},
                )()
            else:
                from django.db import transaction

                try:
                    with transaction.atomic():
                        res = self.spec.commit_row(parsed, ctx, policy, dry_run=False)
                        # force rollback for preview
                        transaction.set_rollback(True)
                except Exception as e:
                    res = type(
                        "R",
                        (),
                        {
                            "row_number": i,
                            "action": "error",
                            "message": f"Could not preview row: {e}",
                        },
                    )()
            res.row_number = i
            counts[res.action] = counts.get(res.action, 0) + 1
            preview_results.append(res)

        # sample mapped values
        mapped_samples = []
        mapped_headers = [
            (h, mapping[h]) for h in staged.get("headers", []) if mapping.get(h)
        ]
        for raw in rows[:2]:
            parsed, errs = parse_mapped_row(raw, mapping, self.spec)
            mapped_samples.append({"parsed": parsed, "errors": errs})

        return render(
            request,
            self.template_name,
            self._context(
                request,
                step="preview",
                token=request.POST.get("token"),
                preview_results=preview_results,
                counts=counts,
                total_rows=len(rows),
                shown_rows=min(len(rows), 50),
                mapping=mapping,
                mapped_headers=mapped_headers,
                match_mode=staged.get("match_mode", self.spec.default_match),
                policy=policy,
                options=options,
                filename=staged.get("filename", ""),
                mapped_samples=mapped_samples,
            ),
        )

    def _handle_commit(self, request, org, staged):
        if not request.user.is_superuser:
            if self.spec.key == "background_checks":
                if not can_user_write(request.user, "background_checks", org=org):
                    messages.error(
                        request, "You do not have permission to import this data."
                    )
                    return redirect("/programs/settings/?tab=imports")
            elif self.spec.key == "schools":
                if not (
                    request.user.has_perm(self.spec.permission)
                    or request.user.has_perm("programs.change_school")
                ):
                    messages.error(
                        request, "You do not have permission to import this data."
                    )
                    return redirect("/programs/settings/?tab=imports")
            else:
                if not request.user.has_perm(self.spec.permission):
                    messages.error(
                        request, "You do not have permission to import this data."
                    )
                    return redirect("/programs/settings/?tab=imports")

        rows = staged.get("rows", [])
        mapping = staged.get("mapping", {})
        policy = staged.get("policy", self.spec.default_policy)
        options = staged.get("options", {})
        options["match_mode"] = staged.get("match_mode", self.spec.default_match)
        ctx = ImportContext(
            organization=org, user=request.user, request=request, options=options
        )

        results = []
        counts = {"create": 0, "update": 0, "skip": 0, "error": 0, "unchanged": 0}
        for i, raw in enumerate(rows, start=2):
            parsed, errs = parse_mapped_row(raw, mapping, self.spec)
            if errs:
                res = RowResult(row_number=i, action="error", message=" ".join(errs))
            else:
                try:
                    # per-row atomic transaction
                    with transaction.atomic():
                        res = self.spec.commit_row(parsed, ctx, policy, dry_run=False)
                except Exception as e:
                    res = RowResult(
                        row_number=i, action="error", message=f"Row failed: {e}"
                    )
            res.row_number = i
            counts[res.action] = counts.get(res.action, 0) + 1
            results.append(res)

        token = request.POST.get("token")
        if token:
            delete_staged(org.pk, token)

        log_import(
            self.spec.key,
            request,
            "completed",
            created=counts.get("create", 0),
            updated=counts.get("update", 0),
            skipped=counts.get("skip", 0),
            unchanged=counts.get("unchanged", 0),
            errors=counts.get("error", 0),
            total=len(rows),
        )

        error_rows = [r for r in results if r.action == "error"]
        return render(
            request,
            self.template_name,
            self._context(
                request,
                step="done",
                results=results,
                counts=counts,
                total_rows=len(rows),
                error_rows=error_rows[:100],
                filename=staged.get("filename", ""),
            ),
        )
