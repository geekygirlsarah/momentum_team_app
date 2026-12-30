from django import template
from django.contrib.auth.models import Permission
from django.db.models import Q

from programs.permission_views import (
    can_user_delete,
    can_user_read,
    can_user_write,
    get_user_role,
)

register = template.Library()


@register.simple_tag
def prime_user_permissions(user, role, force=False):
    if (
        not getattr(user, "is_authenticated", False)
        or user.is_superuser
        or (role == "LeadMentor" and not force)
        or hasattr(user, "_perm_cache")
    ):
        return ""

    permissions = Permission.objects.filter(
        Q(user__id=user.pk) | Q(group__user__id=user.pk)
    ).values_list("content_type__app_label", "codename")
    user._perm_cache = {
        f"{app_label}.{codename}" for app_label, codename in permissions.distinct()
    }
    return ""


@register.simple_tag(takes_context=True)
def can_read(context, user, section, obj=None, org=None):
    if org is None and context:
        request = context.get("request")
        if request is not None:
            org = getattr(request, "organization", None)
    return can_user_read(user, section, obj=obj, org=org)


@register.simple_tag(takes_context=True)
def can_write(context, user, section, obj=None, org=None):
    if org is None and context:
        request = context.get("request")
        if request is not None:
            org = getattr(request, "organization", None)
    return can_user_write(user, section, obj=obj, org=org)


@register.simple_tag(takes_context=True)
def can_delete(context, user, section, obj=None, org=None):
    if org is None and context:
        request = context.get("request")
        if request is not None:
            org = getattr(request, "organization", None)
    return can_user_delete(user, section, obj=obj, org=org)


@register.simple_tag(takes_context=True)
def user_role(context, user, org=None):
    if org is None and context:
        request = context.get("request")
        if request is not None:
            org = getattr(request, "organization", None)
    return get_user_role(user, org=org)
