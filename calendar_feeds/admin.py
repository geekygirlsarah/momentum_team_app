from django.contrib import admin

from GoSAdminPortal.admin import SuperuserOnlyAdminMixin

from .models import (
    CalendarEvent,
    CalendarFeed,
    CalendarFeedACL,
    EventException,
    UserCalendarToken,
)


class CalendarFeedACLInline(SuperuserOnlyAdminMixin, admin.TabularInline):
    model = CalendarFeedACL
    extra = 0


class EventExceptionInline(SuperuserOnlyAdminMixin, admin.TabularInline):
    model = EventException
    extra = 0
    readonly_fields = ("created_by", "created_at")


@admin.register(CalendarFeed)
class CalendarFeedAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "name",
        "slug",
        "source_type",
        "visibility",
        "program",
        "is_active",
    )
    list_filter = ("is_active", "source_type", "visibility")
    search_fields = ("name", "description")
    prepopulated_fields = {"slug": ("name",)}
    inlines = [CalendarFeedACLInline]


@admin.register(CalendarFeedACL)
class CalendarFeedACLAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("feed", "role", "can_read", "can_write")
    list_filter = ("role", "can_read", "can_write")


@admin.register(CalendarEvent)
class CalendarEventAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "title",
        "feed",
        "start_datetime",
        "end_datetime",
        "all_day",
        "is_recurring",
    )
    list_filter = ("feed", "all_day")
    search_fields = ("title", "description", "location")
    date_hierarchy = "start_datetime"
    inlines = [EventExceptionInline]


@admin.register(EventException)
class EventExceptionAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "event",
        "original_date",
        "change_type",
        "created_by",
        "created_at",
    )
    list_filter = ("change_type",)


@admin.register(UserCalendarToken)
class UserCalendarTokenAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("user", "token", "created_at", "updated_at")
    search_fields = ("user__username", "user__email", "token")
    readonly_fields = ("token", "created_at", "updated_at")
