from django.contrib import admin

from travel.models import (
    TravelCostOption,
    TravelDeparture,
    TravelEvent,
    TravelMentorSignup,
    TravelParentChaperoneSignup,
    TravelSignup,
)


class _PlatformSuperuserTravelAdminPermissions:
    def _platform_superuser_request(self, request):
        if not (
            request.user.is_authenticated
            and request.user.is_active
            and request.user.is_superuser
        ):
            return False
        from organizations.platform_views import SuperuserRequiredMixin

        return not SuperuserRequiredMixin.is_tenant_request(request)

    def has_module_permission(self, request):
        return self._platform_superuser_request(request)

    def has_view_permission(self, request, obj=None):
        return self._platform_superuser_request(request)

    def has_add_permission(self, request, obj=None):
        return self._platform_superuser_request(request)

    def has_change_permission(self, request, obj=None):
        return self._platform_superuser_request(request)

    def has_delete_permission(self, request, obj=None):
        return self._platform_superuser_request(request)


class TravelDepartureInline(
    _PlatformSuperuserTravelAdminPermissions, admin.TabularInline
):
    model = TravelDeparture
    extra = 0
    fields = ("label", "leave_date", "leave_time", "meeting_location", "notes")


class TravelCostOptionInline(
    _PlatformSuperuserTravelAdminPermissions, admin.TabularInline
):
    model = TravelCostOption
    extra = 2
    fields = ("name", "amount", "is_required", "unit_label", "sort_order")


class TravelSignupInline(_PlatformSuperuserTravelAdminPermissions, admin.TabularInline):
    model = TravelSignup
    extra = 0
    fields = (
        "student",
        "status",
        "departure",
        "approved_total",
        "approved_by",
        "approval_recorded_by",
    )
    readonly_fields = (
        "approved_total",
        "approved_by",
        "approval_recorded_by",
        "permission_acknowledged",
    )
    autocomplete_fields = ["student"]


class TravelMentorSignupInline(
    _PlatformSuperuserTravelAdminPermissions, admin.TabularInline
):
    model = TravelMentorSignup
    extra = 0
    fields = ("adult", "departure", "is_driver")
    autocomplete_fields = ["adult"]


class TravelParentChaperoneSignupInline(
    _PlatformSuperuserTravelAdminPermissions, admin.TabularInline
):
    model = TravelParentChaperoneSignup
    extra = 0
    fields = ("adult", "departure")
    autocomplete_fields = ["adult"]


@admin.register(TravelEvent)
class TravelEventAdmin(_PlatformSuperuserTravelAdminPermissions, admin.ModelAdmin):
    list_display = ("name", "program", "start_date", "end_date", "is_past")
    list_select_related = ("program",)
    search_fields = ("name", "location_name", "program__name")
    list_filter = ("program", "start_date")
    readonly_fields = (
        "organization",
        "is_competition",
        "has_organized_travel",
        "needs_hotel",
        "start_time",
        "end_time",
        "travel_fee_due_date",
        "signup_deadline",
        "requires_departure",
    )
    inlines = [
        TravelDepartureInline,
        TravelCostOptionInline,
        TravelSignupInline,
        TravelMentorSignupInline,
        TravelParentChaperoneSignupInline,
    ]
    fieldsets = (
        (None, {"fields": ("program", "name", "start_date", "end_date")}),
        (
            "Location",
            {"fields": ("location_name", "location_address"), "classes": ("wide",)},
        ),
        ("Plans", {"fields": ("description", "permission_form")}),
        (
            "Trip settings",
            {
                "description": "Change these settings in the program's travel pages.",
                "fields": readonly_fields,
            },
        ),
    )

    @admin.display(boolean=True, description="Past")
    def is_past(self, obj):
        return obj.is_past


@admin.register(TravelDeparture)
class TravelDepartureAdmin(_PlatformSuperuserTravelAdminPermissions, admin.ModelAdmin):
    list_display = ("event", "label", "leave_date", "leave_time")
    list_select_related = ("event__program",)
    autocomplete_fields = ["event"]


@admin.register(TravelCostOption)
class TravelCostOptionAdmin(_PlatformSuperuserTravelAdminPermissions, admin.ModelAdmin):
    list_display = (
        "event",
        "name",
        "amount",
        "is_required",
        "unit_label",
        "sort_order",
    )
    list_select_related = ("event__program",)
    autocomplete_fields = ["event"]


@admin.register(TravelSignup)
class TravelSignupAdmin(_PlatformSuperuserTravelAdminPermissions, admin.ModelAdmin):
    list_display = (
        "student",
        "event",
        "status",
        "departure",
        "approved_total",
        "approved_by",
        "approval_recorded_by",
    )
    list_select_related = (
        "student",
        "event",
        "departure",
        "approved_by",
        "approval_recorded_by",
    )
    list_filter = ("status", "event__program")
    search_fields = ("student__legal_first_name", "student__last_name", "event__name")
    autocomplete_fields = ["student", "event"]


@admin.register(TravelMentorSignup)
class TravelMentorSignupAdmin(
    _PlatformSuperuserTravelAdminPermissions, admin.ModelAdmin
):
    list_display = ("adult", "event", "departure", "is_driver")
    list_select_related = ("adult", "event", "departure")
    list_filter = ("is_driver", "event__program")
    search_fields = ("adult__legal_first_name", "adult__last_name", "event__name")


@admin.register(TravelParentChaperoneSignup)
class TravelParentChaperoneSignupAdmin(
    _PlatformSuperuserTravelAdminPermissions, admin.ModelAdmin
):
    list_display = ("adult", "event", "departure", "created_at")
    list_select_related = ("adult", "event", "departure")
    list_filter = ("event__program",)
    search_fields = ("adult__legal_first_name", "adult__last_name", "event__name")
    autocomplete_fields = ["adult", "event"]
