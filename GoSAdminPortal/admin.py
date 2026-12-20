class SuperuserOnlyAdminMixin:
    def _user_can_access_admin(self, request):
        user = getattr(request, "user", None)
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and user.is_active
            and user.is_superuser
        )

    def has_module_permission(self, request):
        return self._user_can_access_admin(request)

    def has_view_permission(self, request, obj=None):
        return self._user_can_access_admin(request)

    def has_add_permission(self, request, obj=None):
        return self._user_can_access_admin(request)

    def has_change_permission(self, request, obj=None):
        return self._user_can_access_admin(request)

    def has_delete_permission(self, request, obj=None):
        return self._user_can_access_admin(request)
