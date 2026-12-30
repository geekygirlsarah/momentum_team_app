from django import template
from django.db.models import Q
from django.utils import timezone

from programs.models import Notification

register = template.Library()


@register.simple_tag(takes_context=True)
def public_banner_messages(context):
    request = context.get("request")
    user = getattr(request, "user", None)
    cached_messages = getattr(user, "_public_banner_messages", None)
    if cached_messages is not None:
        return list(cached_messages)

    now = timezone.now()
    return list(
        Notification.objects.filter(
            organization__isnull=True,
            is_platform_wide=True,
            is_active=True,
        )
        .exclude(banner_text="")
        .filter(Q(banner_starts_at__isnull=True) | Q(banner_starts_at__lte=now))
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .order_by("created_at", "pk")
        .values_list("banner_text", flat=True)
    )
