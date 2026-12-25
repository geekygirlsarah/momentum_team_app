"""Platform Admin pages for account merges and profile cleanup repairs.

Each page previews one repair and applies it only after a confirmed POST with
a reason. The underlying service rechecks the preview under row locks.
"""

from io import StringIO

from django.contrib import messages
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from applications.models import Application
from organizations.account_repair import RepairRefused, plan_account_merge
from organizations.account_reports import (
    ABANDONED_DAY_CHOICES,
    DEFAULT_ABANDONED_DAYS,
    abandoned_accounts,
    address_conflict_report,
    duplicate_student_report,
    legacy_group_report,
)
from organizations.models import UserOrganizationMembership
from organizations.platform_forms import (
    PlatformAccountRepairForm,
    PlatformParentMergeForm,
    PlatformRepairConfirmForm,
)
from organizations.platform_views import (
    SuperuserRequiredMixin,
    _log_investigation_view,
)
from organizations.profile_repair import (
    apply_membership_backfill,
    apply_membership_deactivation,
    apply_parent_merge,
    apply_parent_relink,
    disassociated_parent_report,
    duplicate_parent_report,
    membership_gaps,
    membership_gaps_fingerprint,
    plan_membership_deactivation,
    plan_parent_merge,
    plan_parent_relink,
    unbacked_memberships,
)
from programs.models import Adult


def _id_param(request, name):
    """Read a positive integer id from GET or POST, or 404."""
    source = request.POST if request.method == "POST" else request.GET
    raw = source.get(name) or ""
    if not raw.isascii() or not raw.isdecimal():
        raise Http404
    return int(raw)


# ------------------------------------------------------------ account merge
@method_decorator(never_cache, name="dispatch")
class PlatformAccountMergeView(SuperuserRequiredMixin, View):
    """Preview and apply folding this account into another account."""

    template_name = "platform_admin/users/account_merge.html"

    def _form(self, plan, data=None, reason=""):
        return PlatformAccountRepairForm(
            data, initial={"fingerprint": plan.fingerprint, "reason": reason}
        )

    def _render(self, request, source, plan=None, form=None):
        return render(
            request,
            self.template_name,
            {"source_user": source, "plan": plan, "form": form},
        )

    def get(self, request, pk):
        source = get_object_or_404(User, pk=pk)
        if not request.GET.get("target"):
            return self._render(request, source)
        target = get_object_or_404(User, pk=_id_param(request, "target"))
        plan = plan_account_merge(source, target)
        _log_investigation_view(request, source, "Account merge preview.")
        return self._render(request, source, plan, self._form(plan))

    def post(self, request, pk):
        source = get_object_or_404(User, pk=pk)
        target = get_object_or_404(User, pk=_id_param(request, "target"))
        plan = plan_account_merge(source, target)
        form = self._form(plan, request.POST)
        if not form.is_valid():
            return self._render(request, source, plan, form)
        try:
            call_command(
                "merge_user_accounts",
                source=source.pk,
                target=target.pk,
                execute=True,
                reason=form.cleaned_data["reason"],
                expected_fingerprint=form.cleaned_data["fingerprint"],
                actor_id=request.user.pk,
                stdout=StringIO(),
            )
        except CommandError as exc:
            messages.error(request, str(exc))
            source.refresh_from_db()
            target.refresh_from_db()
            plan = plan_account_merge(source, target)
            return self._render(
                request,
                source,
                plan,
                self._form(plan, reason=form.cleaned_data["reason"]),
            )
        messages.success(
            request, f"Merged user #{pk} into user #{target.pk}; #{pk} was deleted."
        )
        return redirect("platform_admin:investigate_user", pk=target.pk)


# --------------------------------------------------------- duplicate parents
@method_decorator(never_cache, name="dispatch")
class PlatformDuplicateParentsView(SuperuserRequiredMixin, View):
    """Duplicate parent records across organizations, grouped for review."""

    def get(self, request):
        return render(
            request,
            "platform_admin/users/duplicate_parents.html",
            duplicate_parent_report(),
        )


@method_decorator(never_cache, name="dispatch")
class PlatformParentMergeView(SuperuserRequiredMixin, View):
    """Preview and apply merging one duplicate parent into another."""

    template_name = "platform_admin/users/parent_merge.html"

    def _load(self, request):
        adults = Adult.objects.select_related("organization", "user")
        keep = get_object_or_404(adults, pk=_id_param(request, "keep"))
        source = get_object_or_404(adults, pk=_id_param(request, "source"))
        return keep, source

    def _form(self, keep, source, data=None, reason=""):
        return PlatformParentMergeForm(
            data,
            initial={
                "keep_revision": keep.profile_revision,
                "source_revision": source.profile_revision,
                "reason": reason,
            },
        )

    def _render(self, request, plan, form):
        return render(request, self.template_name, {"plan": plan, "form": form})

    def get(self, request):
        keep, source = self._load(request)
        _log_investigation_view(request, keep, "Parent merge preview.")
        return self._render(
            request, plan_parent_merge(keep, source), self._form(keep, source)
        )

    def post(self, request):
        keep, source = self._load(request)
        form = self._form(keep, source, request.POST)
        if not form.is_valid():
            return self._render(request, plan_parent_merge(keep, source), form)
        try:
            meta = apply_parent_merge(
                keep.pk,
                source.pk,
                keep_revision=form.cleaned_data["keep_revision"],
                source_revision=form.cleaned_data["source_revision"],
                reason=form.cleaned_data["reason"],
                actor=request.user,
            )
        except RepairRefused as exc:
            messages.error(request, str(exc))
            keep, source = self._load(request)
            return self._render(
                request,
                plan_parent_merge(keep, source),
                self._form(keep, source, reason=form.cleaned_data["reason"]),
            )
        messages.success(
            request,
            f"Merged Adult #{meta['source_pk']} into Adult #{meta['keep_pk']}.",
        )
        return redirect("platform_admin:duplicate_parents")


# ----------------------------------------------------- disassociated parents
@method_decorator(never_cache, name="dispatch")
class PlatformDisassociatedParentsView(SuperuserRequiredMixin, View):
    """Converted applications whose expected parents are not linked."""

    def get(self, request):
        return render(
            request,
            "platform_admin/users/disassociated_parents.html",
            {"applications": disassociated_parent_report()},
        )


@method_decorator(never_cache, name="dispatch")
class PlatformParentRelinkView(SuperuserRequiredMixin, View):
    """Preview and apply re-linking one unlinked application parent."""

    template_name = "platform_admin/users/parent_relink.html"

    def _load(self, request, application_pk, slot):
        if slot not in ("primary", "secondary"):
            raise Http404
        application = get_object_or_404(
            Application._base_manager.select_related(
                "converted_student", "program", "organization"
            ).filter(status=Application.Status.CONVERTED),
            pk=application_pk,
        )
        if application.converted_student_id is None:
            raise Http404
        adult = get_object_or_404(
            Adult._base_manager.select_related("organization"),
            pk=_id_param(request, "adult"),
        )
        return application, adult

    def _render(self, request, plan, form):
        return render(request, self.template_name, {"plan": plan, "form": form})

    def get(self, request, application_pk, slot):
        application, adult = self._load(request, application_pk, slot)
        _log_investigation_view(
            request, application.converted_student, "Parent re-link preview."
        )
        return self._render(
            request,
            plan_parent_relink(application, slot, adult),
            PlatformRepairConfirmForm(),
        )

    def post(self, request, application_pk, slot):
        application, adult = self._load(request, application_pk, slot)
        form = PlatformRepairConfirmForm(request.POST)
        if not form.is_valid():
            return self._render(
                request, plan_parent_relink(application, slot, adult), form
            )
        try:
            apply_parent_relink(
                application.pk,
                slot,
                adult.pk,
                reason=form.cleaned_data["reason"],
                actor=request.user,
            )
        except RepairRefused as exc:
            messages.error(request, str(exc))
            application, adult = self._load(request, application_pk, slot)
            return self._render(
                request,
                plan_parent_relink(application, slot, adult),
                PlatformRepairConfirmForm(
                    initial={"reason": form.cleaned_data["reason"]}
                ),
            )
        messages.success(
            request,
            f"Linked Adult #{adult.pk} as the {slot} parent of Student "
            f"#{application.converted_student_id}.",
        )
        return redirect("platform_admin:disassociated_parents")


# ------------------------------------------------------- membership backfill
@method_decorator(never_cache, name="dispatch")
class PlatformMembershipGapsView(SuperuserRequiredMixin, View):
    """Preview and apply memberships implied by linked profiles.

    Without ``profile_type``/``pk`` the page covers every gap; with them it
    covers one profile.
    """

    template_name = "platform_admin/users/membership_gaps.html"

    def _scope(self, profile_type, pk):
        if profile_type is None:
            return None
        if profile_type not in ("adult", "student"):
            raise Http404
        return (profile_type, pk)

    def _render(self, request, scope, gaps, data=None, reason=""):
        form = PlatformAccountRepairForm(
            data,
            initial={
                "fingerprint": membership_gaps_fingerprint(gaps),
                "reason": reason,
            },
        )
        return render(
            request,
            self.template_name,
            {"gaps": gaps, "scope": scope, "form": form},
        )

    def get(self, request, profile_type=None, pk=None):
        scope = self._scope(profile_type, pk)
        return self._render(request, scope, membership_gaps(scope))

    def post(self, request, profile_type=None, pk=None):
        scope = self._scope(profile_type, pk)
        form = PlatformAccountRepairForm(request.POST)
        if not form.is_valid():
            return self._render(request, scope, membership_gaps(scope), request.POST)
        try:
            applied = apply_membership_backfill(
                expected_fingerprint=form.cleaned_data["fingerprint"],
                reason=form.cleaned_data["reason"],
                actor=request.user,
                profile=scope,
            )
        except RepairRefused as exc:
            messages.error(request, str(exc))
            return self._render(
                request,
                scope,
                membership_gaps(scope),
                reason=form.cleaned_data["reason"],
            )
        messages.success(
            request, f"Synced organization memberships for {len(applied)} profile(s)."
        )
        return redirect("platform_admin:membership_gaps")


# ---------------------------------------------------------- duplicate students
@method_decorator(never_cache, name="dispatch")
class PlatformDuplicateStudentsView(SuperuserRequiredMixin, View):
    """Possible duplicate students; merges happen on the organization's page."""

    def get(self, request):
        return render(
            request,
            "platform_admin/users/duplicate_students.html",
            duplicate_student_report(),
        )


# ------------------------------------------------------ unbacked memberships
@method_decorator(never_cache, name="dispatch")
class PlatformUnbackedMembershipsView(SuperuserRequiredMixin, View):
    """Active profile-role memberships that no profile explains."""

    def get(self, request):
        return render(
            request,
            "platform_admin/users/unbacked_memberships.html",
            {"rows": unbacked_memberships()},
        )


@method_decorator(never_cache, name="dispatch")
class PlatformMembershipDeactivateView(SuperuserRequiredMixin, View):
    """Preview and apply deactivating one unbacked membership."""

    template_name = "platform_admin/users/membership_deactivate.html"

    def _load(self, pk):
        return get_object_or_404(
            UserOrganizationMembership.objects.select_related("user", "organization"),
            pk=pk,
        )

    def _render(self, request, membership, form):
        return render(
            request,
            self.template_name,
            {"plan": plan_membership_deactivation(membership), "form": form},
        )

    def get(self, request, pk):
        membership = self._load(pk)
        _log_investigation_view(
            request, membership.user, "Membership deactivation preview."
        )
        return self._render(request, membership, PlatformRepairConfirmForm())

    def post(self, request, pk):
        membership = self._load(pk)
        form = PlatformRepairConfirmForm(request.POST)
        if not form.is_valid():
            return self._render(request, membership, form)
        try:
            apply_membership_deactivation(
                membership.pk,
                reason=form.cleaned_data["reason"],
                actor=request.user,
            )
        except RepairRefused as exc:
            messages.error(request, str(exc))
            return self._render(
                request,
                self._load(pk),
                PlatformRepairConfirmForm(
                    initial={"reason": form.cleaned_data["reason"]}
                ),
            )
        messages.success(
            request,
            f"Deactivated the {membership.role} membership of user "
            f"#{membership.user_id} in {membership.organization.name}.",
        )
        return redirect("platform_admin:unbacked_memberships")


# -------------------------------------------------------------- account health
@method_decorator(never_cache, name="dispatch")
class PlatformAddressConflictsView(SuperuserRequiredMixin, View):
    """Addresses shared by several accounts, or claimed by a different account."""

    def get(self, request):
        return render(
            request,
            "platform_admin/users/address_conflicts.html",
            address_conflict_report(),
        )


@method_decorator(never_cache, name="dispatch")
class PlatformLegacyGroupAccountsView(SuperuserRequiredMixin, View):
    """Accounts whose access still comes from the legacy role-group fallback."""

    def get(self, request):
        return render(
            request,
            "platform_admin/users/legacy_group_accounts.html",
            legacy_group_report(),
        )


@method_decorator(never_cache, name="dispatch")
class PlatformAbandonedAccountsView(SuperuserRequiredMixin, View):
    """Floating accounts unused for a chosen period; retire them one at a time."""

    paginate_by = 50

    def get(self, request):
        raw = request.GET.get("days") or ""
        days = int(raw) if raw.isascii() and raw.isdecimal() else 0
        if days not in ABANDONED_DAY_CHOICES:
            days = DEFAULT_ABANDONED_DAYS
        accounts = abandoned_accounts(days)
        page = Paginator(accounts, self.paginate_by).get_page(request.GET.get("page"))
        return render(
            request,
            "platform_admin/users/abandoned_accounts.html",
            {
                "page_obj": page,
                "total": len(accounts),
                "days": days,
                "day_choices": ABANDONED_DAY_CHOICES,
            },
        )
