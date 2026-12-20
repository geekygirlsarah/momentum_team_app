from django.contrib import admin

from GoSAdminPortal.admin import SuperuserOnlyAdminMixin

from .models import Badge, StudentBadge


@admin.register(Badge)
class BadgeAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("name", "level", "category")
    list_filter = ("category",)


@admin.register(StudentBadge)
class StudentBadgeAdmin(SuperuserOnlyAdminMixin, admin.ModelAdmin):
    list_display = ("student", "badge", "awarded_by", "awarded_at")
