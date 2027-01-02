"""Count students as soon as their enrollments change.

An enrollment is recorded both before and after a change, so one that was active
earlier in a new month still counts if it is removed before the daily job runs.
"""

import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_delete, pre_save
from django.dispatch import receiver

from programs.models import Enrollment

from .models import AgreementAcceptance, OrganizationPlanAssignment
from .offers import refresh_pending_flag
from .services import record_student_counts

logger = logging.getLogger(__name__)


def _record(enrollment_pk, using):
    try:
        # A savepoint keeps a counting failure from blocking the enrollment
        # change; the daily job repairs anything missed.
        with transaction.atomic(using=using):
            enrollment = (
                Enrollment.all_objects.using(using)
                .select_related("organization")
                .filter(pk=enrollment_pk, active=True)
                .first()
            )
            if enrollment is not None:
                record_student_counts(
                    enrollment.organization, enrollment_pk=enrollment_pk, using=using
                )
    except Exception as exc:
        logger.error(
            "student_count_failed enrollment_id=%s error_type=%s",
            enrollment_pk,
            type(exc).__name__,
        )


@receiver(pre_save, sender=Enrollment)
@receiver(post_save, sender=Enrollment)
@receiver(pre_delete, sender=Enrollment)
def count_enrolled_student(sender, instance, using, raw=False, **kwargs):
    if not raw and instance.pk is not None:
        _record(instance.pk, using)


@receiver(post_save, sender=OrganizationPlanAssignment)
@receiver(post_delete, sender=OrganizationPlanAssignment)
@receiver(post_save, sender=AgreementAcceptance)
def update_pending_acceptance(sender, instance, raw=False, **kwargs):
    if not raw:
        refresh_pending_flag(instance.organization_id)
