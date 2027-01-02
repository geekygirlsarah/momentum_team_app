"""Write billing changes to the project's audit log."""

from django.forms.models import model_to_dict

from audit.events import AuditEvent
from audit.service import log_event


def snapshot(instance):
    return {
        key: value if isinstance(value, (bool, int, dict, type(None))) else str(value)
        for key, value in model_to_dict(instance).items()
    }


def record(request, instance, event=AuditEvent.RECORD_UPDATED, **kwargs):
    after = None if event == AuditEvent.RECORD_DELETED else snapshot(instance)
    before = snapshot(instance) if event == AuditEvent.RECORD_DELETED else None
    log_event(
        event=event,
        resource=instance,
        request=request,
        before=before,
        after=after,
        **kwargs,
    )
