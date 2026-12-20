from django.contrib import admin

from GoSAdminPortal.admin import SuperuserOnlyAdminMixin

from .models import (
    AttendanceEvent,
    AttendanceSession,
    DigitalSignout,
    DigitalSignoutConfig,
    KioskDevice,
    RFIDCard,
    StudentPresence,
)


@admin.register(KioskDevice)
class KioskDeviceAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("name", "program", "location", "is_active", "api_key", "created_at")
    list_filter = ("program", "is_active")
    search_fields = ("name", "location", "api_key")


@admin.register(RFIDCard)
class RFIDCardAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("uid", "student", "adult", "is_active", "assigned_at")
    list_filter = ("is_active",)
    search_fields = (
        "uid",
        "student__preferred_first_name",
        "student__last_name",
        "adult__legal_first_name",
        "adult__last_name",
    )


@admin.register(AttendanceEvent)
class AttendanceEventAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "occurred_at",
        "event_type",
        "program",
        "student",
        "adult",
        "visitor_name",
        "rfid_uid",
        "kiosk",
        "source",
    )
    list_filter = ("program", "event_type", "source")
    search_fields = (
        "visitor_name",
        "rfid_uid",
        "student__preferred_first_name",
        "student__last_name",
        "adult__legal_first_name",
        "adult__last_name",
    )
    date_hierarchy = "occurred_at"


@admin.register(AttendanceSession)
class AttendanceSessionAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "check_in",
        "check_out",
        "duration_minutes",
        "program",
        "student",
        "adult",
        "visitor_name",
        "is_open",
    )
    list_filter = ("program",)
    search_fields = (
        "visitor_name",
        "student__preferred_first_name",
        "student__last_name",
        "adult__legal_first_name",
        "adult__last_name",
    )
    date_hierarchy = "check_in"


@admin.register(DigitalSignoutConfig)
class DigitalSignoutConfigAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("label", "program", "is_active", "created_at")
    list_filter = ("program", "is_active")
    search_fields = ("label", "program__name")


@admin.register(DigitalSignout)
class DigitalSignoutAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("signed_at", "program", "student", "signed_by_name", "config")
    list_filter = ("program", "config")
    search_fields = (
        "signed_by_name",
        "student__preferred_first_name",
        "student__last_name",
        "config__label",
    )
    date_hierarchy = "signed_at"
    readonly_fields = ("signature", "signed_at", "created_at")


@admin.register(StudentPresence)
class StudentPresenceAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("date", "program", "student", "status", "marked_by", "updated_at")
    list_filter = ("program", "status", "date")
    search_fields = (
        "student__preferred_first_name",
        "student__last_name",
        "program__name",
    )
    date_hierarchy = "date"
