from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F
from django.db.models.functions import Coalesce, Lower

from organizations.models import OrganizationManager, OrganizationQuerySet
from programs.models import Adult, Student


class OutreachLocation(models.Model):
    """A reusable outreach venue (name + address) events can be scheduled at.

    This is a reference list, not a foreign key: ``OutreachEvent`` keeps its
    own ``location_name``/``location_address`` snapshot so history is never
    rewritten when the saved location is edited. Mentors pick from this list
    (or type a fresh venue) in the event form.
    """

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="outreach_locations",
        help_text="Organization that owns this saved location (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "address"]
        constraints = [
            models.UniqueConstraint(
                fields=["name", "address"],
                name="unique_outreach_location",
            )
        ]

    def __str__(self):
        return self.name


class OutreachEvent(models.Model):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="outreach_events",
        help_text="Organization that owns this event (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    program = models.ForeignKey(
        "programs.Program",
        on_delete=models.CASCADE,
        related_name="outreach_events",
        null=True,
    )
    name = models.CharField(max_length=255)
    location_name = models.CharField(max_length=255)
    location_address = models.CharField(max_length=255)
    description = models.TextField(blank=True)

    def __str__(self):
        return self.name

    @property
    def champions(self):
        return OutreachSignup.objects.for_organization(self.organization).filter(
            shift__organization=self.organization,
            shift__event=self,
            student__organization=self.organization,
            role=OutreachSignup.CHAMPION,
        )

    @property
    def helpers(self):
        return OutreachSignup.objects.for_organization(self.organization).filter(
            shift__organization=self.organization,
            shift__event=self,
            student__organization=self.organization,
            role=OutreachSignup.HELPER,
        )

    @property
    def mentors(self):
        return OutreachMentorSignup.objects.for_organization(self.organization).filter(
            shift__organization=self.organization,
            shift__event=self,
            adult__organization=self.organization,
        )

    @property
    def ordered_shifts(self):
        """Shifts for this event, sorted chronologically.

        Relies on ``OutreachShift.Meta.ordering`` and works with
        ``prefetch_related("shifts")`` to avoid extra queries.
        """
        if "shifts" in getattr(self, "_prefetched_objects_cache", {}):
            return list(self.shifts.all())
        return list(self.shifts.filter(organization=self.organization))

    @property
    def first_shift(self):
        shifts = self.ordered_shifts
        return shifts[0] if shifts else None

    @property
    def last_shift(self):
        shifts = self.ordered_shifts
        return shifts[-1] if shifts else None

    @property
    def start_date(self):
        shift = self.first_shift
        return shift.date if shift else None

    @property
    def start_time(self):
        shift = self.first_shift
        return shift.start_time if shift else None

    @property
    def end_date(self):
        shift = self.last_shift
        return shift.date if shift else None

    @property
    def end_time(self):
        shift = self.last_shift
        return shift.end_time if shift else None

    @property
    def is_past(self):
        from datetime import datetime

        from django.utils import timezone

        shift = self.last_shift
        if not shift:
            return False

        end_dt = datetime.combine(shift.date, shift.end_time)
        now = timezone.now()

        if timezone.is_naive(end_dt):
            end_dt = timezone.make_aware(end_dt)

        return end_dt < now

    @property
    def duration_hours(self):
        return sum(shift.duration_hours for shift in self.ordered_shifts)


class OutreachShift(models.Model):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="outreach_shifts",
        help_text="Organization that owns this shift (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    event = models.ForeignKey(
        OutreachEvent, on_delete=models.CASCADE, related_name="shifts"
    )
    date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField()
    max_champions = models.PositiveIntegerField(
        default=1, verbose_name="Number of champions"
    )
    max_helpers = models.PositiveIntegerField(
        default=5, verbose_name="Number of signups"
    )

    class Meta:
        ordering = ["date", "start_time"]

    def __str__(self):
        return f"{self.event.name}: {self.date} {self.start_time} - {self.end_time}"

    @property
    def champions(self):
        return OutreachSignup.objects.for_organization(self.organization).filter(
            shift=self,
            student__organization=self.organization,
            role=OutreachSignup.CHAMPION,
        )

    @property
    def helpers(self):
        return OutreachSignup.objects.for_organization(self.organization).filter(
            shift=self,
            student__organization=self.organization,
            role=OutreachSignup.HELPER,
        )

    @property
    def is_past(self):
        from datetime import datetime

        from django.utils import timezone

        end_dt = datetime.combine(self.date, self.end_time)
        now = timezone.now()

        if timezone.is_naive(end_dt):
            end_dt = timezone.make_aware(end_dt)

        return end_dt < now

    @property
    def duration_hours(self):
        from datetime import datetime

        start = datetime.combine(self.date, self.start_time)
        end = datetime.combine(self.date, self.end_time)

        diff = end - start
        return max(0, diff.total_seconds() / 3600.0)

    def clean(self):
        super().clean()
        if self.date and self.start_time and self.end_time:
            if self.end_time <= self.start_time:
                raise ValidationError("End time must be after start time.")


class OutreachSignup(models.Model):
    CHAMPION = "champion"
    HELPER = "helper"
    ROLE_CHOICES = [
        (CHAMPION, "Champion"),
        (HELPER, "Helper"),
    ]

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="outreach_signups",
        help_text="Organization that owns this signup (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    student = models.ForeignKey(
        Student, on_delete=models.CASCADE, related_name="outreach_signups"
    )
    shift = models.ForeignKey(
        OutreachShift, on_delete=models.CASCADE, related_name="signups"
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)
    checked_in_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When this student actually arrived (recorded at the event).",
    )
    checked_out_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When this student actually left (recorded at the event).",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("student", "shift")

    def __str__(self):
        return f"{self.student} - {self.shift.event} ({self.get_role_display()})"

    @property
    def event(self):
        return self.shift.event

    @property
    def attended_hours(self):
        """Actual credited hours between check-in and check-out, or ``None``.

        Returns ``None`` when both timestamps aren't recorded yet, so the
        caller can fall back to the scheduled ``shift.duration_hours``.
        """
        if self.checked_in_at and self.checked_out_at:
            seconds = max(0, (self.checked_out_at - self.checked_in_at).total_seconds())
            return seconds / 3600.0
        return None

    @property
    def is_finalized(self):
        """True once a past shift's attendance is fully recorded.

        A signup is "finalized" when both check-in and check-out were
        captured and the shift is over; only finalized signups count toward
        a student's completed (not pending) hours.
        """
        return bool(
            self.checked_in_at
            and self.checked_out_at
            and self.shift
            and self.shift.is_past
        )

    @classmethod
    def overlapping_signups_for(cls, student, shift, organization_id=None):
        organization = (
            shift.organization if organization_id is None else organization_id
        )
        organization_id = getattr(organization, "pk", organization)
        if (
            not organization_id
            or not shift.date
            or not shift.start_time
            or not shift.end_time
        ):
            return cls.objects.none()
        return (
            cls.objects.for_organization(organization)
            .filter(
                organization_id=organization_id,
                student_id=student.pk,
                student__organization_id=organization_id,
                shift__organization_id=organization_id,
                shift__event__organization_id=organization_id,
                shift__date=shift.date,
                shift__start_time__lt=shift.end_time,
                shift__end_time__gt=shift.start_time,
            )
            .exclude(shift_id=shift.pk)
        )

    def clean(self):
        if self.shift and self.shift.is_past:
            raise ValidationError("Cannot sign up for a shift that has already ended.")
        if self.role == self.CHAMPION:
            if (
                self.shift.champions.exclude(id=self.id).count()
                >= self.shift.max_champions
            ):
                raise ValidationError(
                    f"This shift already has the maximum number of champions ({self.shift.max_champions})."
                )
        elif self.role == self.HELPER:
            if self.shift.helpers.exclude(id=self.id).count() >= self.shift.max_helpers:
                raise ValidationError(
                    f"This shift already has the maximum number of helpers ({self.shift.max_helpers})."
                )

        if (
            self.student_id
            and self.shift_id
            and not getattr(self, "_overlap_confirmed", False)
        ):
            overlapping = self.overlapping_signups_for(
                self.student, self.shift, organization_id=self.organization_id
            )
            if overlapping.exists():
                conflict_event = (
                    overlapping.select_related("shift__event").first().shift.event
                )
                raise ValidationError(
                    f"Student is already signed up for an overlapping shift on this date ({conflict_event.name})."
                )


class OutreachMentorSignup(models.Model):
    """A mentor volunteering to support a specific outreach shift.

    Unlike student signups there is no champion/helper role and no
    capacity limit — any number of mentors may support a shift.
    """

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="outreach_mentor_signups",
        help_text="Organization that owns this mentor signup (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()
    adult = models.ForeignKey(
        Adult,
        on_delete=models.CASCADE,
        related_name="outreach_mentor_signups",
        verbose_name="Mentor",
    )
    shift = models.ForeignKey(
        OutreachShift, on_delete=models.CASCADE, related_name="mentor_signups"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("adult", "shift")
        ordering = [
            Lower(
                Coalesce(F("adult__preferred_first_name"), F("adult__legal_first_name"))
            ),
            Lower("adult__last_name"),
            "adult__pk",
        ]

    def __str__(self):
        return f"{self.adult} - {self.shift.event.name}"

    @property
    def event(self):
        return self.shift.event
