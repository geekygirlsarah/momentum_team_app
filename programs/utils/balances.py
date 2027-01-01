"""Sliding-scale discount and student balance calculations."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_DOWN, Decimal

from django.db.models import Q
from django.utils import timezone


def compute_sliding_discount_rounded(total_fees: Decimal, percent: Decimal) -> Decimal:
    """Compute sliding-scale discount as a positive Decimal rounded to the nearest dollar.

    The discount is percent of total_fees, then rounded to whole dollars using half-down rounding
    (exactly .50 rounds down; above .50 rounds up; below .50 rounds down). If inputs are missing, returns 0.
    """
    if total_fees is None or percent is None:
        return Decimal("0")
    try:
        amount = (total_fees * percent) / Decimal("100")
    except Exception:
        return Decimal("0")
    # Round to the nearest whole dollar (e.g., 12.49 -> 12, 12.50 -> 12)
    return amount.quantize(Decimal("1."), rounding=ROUND_HALF_DOWN)


def _past_due_balance(entries, sliding, total_sliding, total_payments, balance):
    """Apply the statement discount and payments to charges past their due date."""
    today = timezone.localdate()
    overdue = [
        entry
        for entry in entries
        if entry["type"] in ("Fee", "Travel Fee")
        and entry.get("due_date")
        and entry["due_date"] < today
    ]
    overdue_fees = sum((entry["amount"] for entry in overdue), start=Decimal("0"))
    overdue_discount = Decimal("0")
    if sliding and sliding.percent is not None:
        discountable = sum(
            (
                entry["amount"]
                for entry in overdue
                if not (
                    entry["date"]
                    and (
                        (sliding.date and entry["date"] < sliding.date)
                        or (
                            sliding.expiration_date
                            and entry["date"] > sliding.expiration_date
                        )
                    )
                )
            ),
            start=Decimal("0"),
        )
        overdue_discount = min(
            total_sliding,
            compute_sliding_discount_rounded(discountable, sliding.percent),
        )
    return max(
        Decimal("0"),
        min(balance, overdue_fees - overdue_discount - total_payments),
    )


def program_overlaps_sliding_window(program, sliding, fee_records=None):
    """Return True if a program's date range overlaps the sliding scale's
    effective window (``sliding.date`` -> ``sliding.expiration_date``).

    Null dates are treated as unbounded, and the program's ``active`` flag is
    intentionally ignored: a program that isn't currently active still gets the
    discount whenever its dates overlap, so it applies automatically if the
    program becomes active again.
    """
    if program is None or sliding is None:
        return False

    prog_start = program.start_date
    prog_end = program.end_date

    if prog_start is None or prog_end is None:
        if fee_records is None:
            from travel.models import TravelSignup

            from ..models import Fee

            fee_records = list(Fee.objects.filter(program=program))
            fee_records.extend(
                TravelSignup.objects.filter(
                    event__program=program,
                    balance_amount__isnull=False,
                    organization_id=program.organization_id,
                    student__organization_id=program.organization_id,
                    event__organization_id=program.organization_id,
                ).select_related("event")
            )

        fee_dates = []
        for record in fee_records:
            effective_date = getattr(record, "effective_date", None) or getattr(
                record, "balance_effective_date", None
            )
            created_at = getattr(record, "created_at", None)
            fee_dates.append(
                effective_date or (created_at.date() if created_at else None)
            )
        valid_fee_dates = [d for d in fee_dates if d is not None]
        if valid_fee_dates:
            if prog_start is None:
                prog_start = min(valid_fee_dates)
            if prog_end is None:
                prog_end = max(valid_fee_dates)

    slide_start = sliding.date
    slide_end = sliding.expiration_date

    if prog_start is not None and slide_end is not None and prog_start > slide_end:
        return False
    if prog_end is not None and slide_start is not None and prog_end < slide_start:
        return False
    return True


def get_active_sliding_scale(student, on_date=None):
    """Return the SlidingScale record (if any) currently in effect for a student.

    The sliding scale is no longer tied to a single program: an approved,
    non-expired record applies across ALL of the student's programs. If
    ``on_date`` is given, only records that are active as of that date
    are considered (used to evaluate historical fees/balances correctly).
    """
    from ..models import SlidingScale

    if student is None:
        return None

    target_date = on_date or date.today()
    qs = (
        SlidingScale.objects.filter(
            student=student, status=SlidingScale.STATUS_APPROVED
        )
        .filter(Q(date__isnull=True) | Q(date__lte=target_date))
        .filter(Q(expiration_date__isnull=True) | Q(expiration_date__gte=target_date))
    )
    return qs.order_by("-date", "-created_at").first()


def get_sliding_scales_for_program(student, program, fee_records=None):
    """Return all SlidingScale records applicable to a student in a program,
    ordered by most recent start date.
    """
    from ..models import SlidingScale

    if student is None or program is None:
        return []

    approved = SlidingScale.objects.filter(
        student=student, status=SlidingScale.STATUS_APPROVED
    ).order_by("-date", "-created_at")
    if fee_records is None:
        from ..models import Fee

        fee_records = list(Fee.objects.filter(program=program))
        fee_records.extend(_validated_travel_charges(student, program))
    return [
        scale
        for scale in approved
        if program_overlaps_sliding_window(program, scale, fee_records=fee_records)
    ]


def get_sliding_scale_for_program(student, program):
    """Return the SlidingScale record (if any) applicable to a student in a program.

    Checks approved sliding scales for the student and returns the one whose
    effective window overlaps the program (or its fee dates), ordered by
    most recent start date.
    """
    scales = get_sliding_scales_for_program(student, program)
    return scales[0] if scales else None


def get_student_balance_data(student, program, can_view_sliding=True):
    """
    Computes entries, total fees, sliding discount, total payments, and balance for
    a student in a specific program. The sliding scale discount (if any) now
    applies across all of the student's programs, not just this one.
    """
    from ..models import Fee, Payment

    # Gather entries: fees (program), sliding scale (if exists), and payments
    entries = []
    fees = list(Fee.objects.filter(program=program))
    travel_charges = _validated_travel_charges(student, program)
    balance_records = [*fees, *travel_charges]
    all_overlapping_sliding_scales = (
        get_sliding_scales_for_program(student, program, balance_records)
        if can_view_sliding
        else []
    )
    sliding = (
        all_overlapping_sliding_scales[0] if all_overlapping_sliding_scales else None
    )
    sliding_overlaps = (
        program_overlaps_sliding_window(program, sliding, balance_records)
        if sliding
        else False
    )

    # Fees: positive amounts
    for fee in fees:
        if (
            fee.assignments.exists()
            and not fee.assignments.filter(student=student).exists()
        ):
            continue
        fee_date = fee.effective_date or (
            fee.created_at.date() if fee.created_at else None
        )
        adjusted_amount = fee.amount
        if (
            sliding
            and sliding.percent is not None
            and can_view_sliding
            and sliding_overlaps
        ):
            starts_ok = not sliding.date or (fee_date and fee_date >= sliding.date)
            ends_ok = not sliding.expiration_date or (
                fee_date and fee_date <= sliding.expiration_date
            )
            if starts_ok and ends_ok:
                discount = compute_sliding_discount_rounded(fee.amount, sliding.percent)
                adjusted_amount = fee.amount - discount

        entries.append(
            {
                "date": fee_date,
                "due_date": fee.due_date,
                "type": "Fee",
                "name": fee.name,
                "amount": fee.amount,
                "adjusted_amount": adjusted_amount,
            }
        )

    for signup in travel_charges:
        fee_date = signup.balance_effective_date or signup.event.start_date
        adjusted_amount = signup.balance_amount
        starts_ok = (
            not sliding or not sliding.date or (fee_date and fee_date >= sliding.date)
        )
        ends_ok = (
            not sliding
            or not sliding.expiration_date
            or (fee_date and fee_date <= sliding.expiration_date)
        )
        if (
            sliding
            and sliding.percent is not None
            and can_view_sliding
            and sliding_overlaps
            and starts_ok
            and ends_ok
        ):
            adjusted_amount -= compute_sliding_discount_rounded(
                signup.balance_amount, sliding.percent
            )
        entries.append(
            {
                "date": fee_date,
                "due_date": signup.event.travel_fee_due_date or signup.event.start_date,
                "type": "Travel Fee",
                "name": f"Travel: {signup.event.name}",
                "amount": signup.balance_amount,
                "adjusted_amount": adjusted_amount,
            }
        )

    # Compute total fees for discount: ONLY include fees applicable to this student
    # and on or after the sliding scale's effective date.
    applicable_fees_for_discount = []
    for fee in fees:
        if (
            fee.assignments.exists()
            and not fee.assignments.filter(student=student).exists()
        ):
            continue

        fee_date = fee.effective_date or (
            fee.created_at.date() if fee.created_at else None
        )
        if sliding and sliding.date and fee_date and fee_date < sliding.date:
            continue
        if (
            sliding
            and sliding.expiration_date
            and fee_date
            and fee_date > sliding.expiration_date
        ):
            continue

        applicable_fees_for_discount.append(fee.amount)

    for signup in travel_charges:
        fee_date = signup.balance_effective_date or signup.event.start_date
        if sliding and sliding.date and fee_date and fee_date < sliding.date:
            continue
        if (
            sliding
            and sliding.expiration_date
            and fee_date
            and fee_date > sliding.expiration_date
        ):
            continue
        applicable_fees_for_discount.append(signup.balance_amount)

    total_fees_for_discount = sum(
        applicable_fees_for_discount,
        start=Decimal("0"),
    )
    if (
        sliding
        and sliding.percent is not None
        and can_view_sliding
        and sliding_overlaps
    ):
        discount = compute_sliding_discount_rounded(
            total_fees_for_discount, sliding.percent
        )
        entries.append(
            {
                "date": sliding.date or sliding.created_at.date(),
                "type": "Sliding Scale",
                "name": f"Sliding scale (owes {sliding.percent}%)",
                "amount": Decimal("0.00"),
                "adjusted_amount": Decimal("0.00"),
            }
        )
    else:
        discount = Decimal("0")

    # Payments: negative amounts
    payments = Payment.objects.filter(student=student, program=program)
    for p in payments:
        payment_method_label = dict(Payment.PAID_VIA_CHOICES).get(
            p.paid_via, p.paid_via
        )
        details = (
            f" (check #{p.check_number})"
            if (p.paid_via == "check" and p.check_number)
            else ""
        )
        if p.paid_via == "other" and p.notes:
            details += f" — {p.notes}"
        entries.append(
            {
                "date": p.paid_on,
                "type": "Payment",
                "name": f"Payment via {payment_method_label}{details}",
                "amount": -p.amount,
                "adjusted_amount": -p.amount,
                "payment_id": p.id,
            }
        )

    # Sort by date
    entries.sort(key=lambda e: (e["date"] is None, e["date"], e["type"]))

    total_fees = sum(e["amount"] for e in entries if e["type"] in ("Fee", "Travel Fee"))
    total_sliding = discount
    total_payments = -sum(
        [e["amount"] for e in entries if e["type"] == "Payment"]
    )  # positive figure
    balance = total_fees - total_sliding - total_payments

    return {
        "entries": entries,
        "total_fees": total_fees,
        "total_sliding": total_sliding,
        "total_payments": total_payments,
        "balance": balance,
        "past_due": _past_due_balance(
            entries, sliding, total_sliding, total_payments, balance
        ),
        "sliding_scale": sliding,
        "all_overlapping_sliding_scales": all_overlapping_sliding_scales,
        "overlapping_sliding_count": len(all_overlapping_sliding_scales),
    }


def get_student_program_balance(student, program, can_view_sliding=True):
    """Return a student's current balance for one program."""
    return get_student_balance_data(
        student,
        program,
        can_view_sliding=can_view_sliding,
    )["balance"]


class InconsistentBalanceStatementError(Exception):
    """The statement cannot be calculated safely from its related records."""


def _validated_travel_charges(student, program):
    """Return this student's charges only when every linked travel record is local."""
    from travel.models import TravelSignup

    signups = list(
        TravelSignup.objects.filter(
            student=student,
            event__program=program,
            balance_amount__isnull=False,
        ).select_related(
            "organization",
            "student",
            "event__organization",
            "event__program__organization",
            "departure",
        )
    )
    for signup in signups:
        if (
            signup.organization_id != student.organization_id
            or signup.event.organization_id != student.organization_id
            or signup.event.program.organization_id != student.organization_id
            or (
                signup.departure_id
                and (
                    signup.departure.organization_id != student.organization_id
                    or signup.departure.event_id != signup.event_id
                )
            )
        ):
            raise InconsistentBalanceStatementError
    return signups


class TenantBalanceStatementCalculator:
    """Calculate statements from a tenant-validated, batched set of records."""

    def __init__(self, organization, students, programs):
        from travel.models import TravelSignup

        from ..models import Enrollment, Fee, FeeAssignment, Payment, SlidingScale

        self.organization_id = getattr(organization, "pk", None)
        self.students = {
            student.pk: student
            for student in students
            if student.pk and student.organization_id == self.organization_id
        }
        self.programs = {
            program.pk: program
            for program in programs
            if program.pk and program.organization_id == self.organization_id
        }
        self.fees = defaultdict(list)
        self.travel_signups = defaultdict(list)
        self.assignments = defaultdict(set)
        self.payments = defaultdict(list)
        self.scales = defaultdict(list)
        self.enrollments = set()
        self.invalid_programs = set()
        self.invalid_pairs = set()
        self._cache = {}

        if not self.organization_id or not self.students or not self.programs:
            return

        student_ids = set(self.students)
        program_ids = set(self.programs)
        fee_programs = {}
        for fee in Fee.objects.filter(program_id__in=program_ids):
            self.fees[fee.program_id].append(fee)
            fee_programs[fee.pk] = fee.program_id
            if fee.organization_id != self.organization_id:
                self.invalid_programs.add(fee.program_id)

        for signup in TravelSignup.objects.filter(
            student_id__in=student_ids,
            event__program_id__in=program_ids,
            balance_amount__isnull=False,
        ).select_related(
            "student", "event__organization", "event__program", "departure"
        ):
            program_id = signup.event.program_id
            if (
                signup.organization_id != self.organization_id
                or signup.student.organization_id != self.organization_id
                or signup.event.organization_id != self.organization_id
                or signup.event.program.organization_id != self.organization_id
                or (
                    signup.departure_id
                    and (
                        signup.departure.organization_id != self.organization_id
                        or signup.departure.event_id != signup.event_id
                    )
                )
            ):
                self.invalid_programs.add(program_id)
                continue
            self.travel_signups[(signup.student_id, program_id)].append(signup)

        assignment_pairs = set()
        if fee_programs:
            assignments = FeeAssignment.objects.filter(
                fee_id__in=fee_programs
            ).values_list(
                "fee_id", "organization_id", "student_id", "student__organization_id"
            )
            for fee_id, owner_id, student_id, student_owner_id in assignments:
                self.assignments[fee_id].add(student_id)
                assignment_pairs.add((student_id, fee_programs[fee_id]))
                if (
                    owner_id != self.organization_id
                    or student_owner_id != self.organization_id
                ):
                    self.invalid_programs.add(fee_programs[fee_id])

        enrollment_student_ids = student_ids | {pair[0] for pair in assignment_pairs}
        for enrollment in Enrollment.objects.filter(
            student_id__in=enrollment_student_ids, program_id__in=program_ids
        ).only("student_id", "program_id", "organization_id"):
            pair = (enrollment.student_id, enrollment.program_id)
            if enrollment.organization_id == self.organization_id:
                self.enrollments.add(pair)
            else:
                self.invalid_pairs.add(pair)
        for pair in assignment_pairs:
            if pair not in self.enrollments or pair in self.invalid_pairs:
                self.invalid_programs.add(pair[1])

        for payment in Payment.objects.filter(
            student_id__in=student_ids, program_id__in=program_ids
        ):
            pair = (payment.student_id, payment.program_id)
            self.payments[pair].append(payment)
            if payment.organization_id != self.organization_id:
                self.invalid_pairs.add(pair)

        for scale in SlidingScale.objects.filter(
            student_id__in=student_ids, status=SlidingScale.STATUS_APPROVED
        ).order_by("-date", "-created_at"):
            self.scales[scale.student_id].append(scale)

    def get_balance_data(self, student, program, can_view_sliding=True):
        from ..models import Payment

        pair = (getattr(student, "pk", None), getattr(program, "pk", None))
        if (
            not self.organization_id
            or pair[0] not in self.students
            or pair[1] not in self.programs
            or student.organization_id != self.organization_id
            or program.organization_id != self.organization_id
            or pair not in self.enrollments
            or pair in self.invalid_pairs
            or pair[1] in self.invalid_programs
        ):
            raise InconsistentBalanceStatementError

        cache_key = (*pair, bool(can_view_sliding))
        if cache_key in self._cache:
            return self._cache[cache_key]

        fees = self.fees[pair[1]]
        travel_charges = self.travel_signups[pair]
        balance_records = [*fees, *travel_charges]
        overlapping_scales = [
            scale
            for scale in self.scales[pair[0]]
            if program_overlaps_sliding_window(
                program, scale, fee_records=balance_records
            )
        ]
        if any(
            scale.organization_id != self.organization_id
            for scale in overlapping_scales
        ):
            raise InconsistentBalanceStatementError
        if not can_view_sliding:
            overlapping_scales = []
        sliding = overlapping_scales[0] if overlapping_scales else None

        applicable_fees = [
            fee
            for fee in fees
            if not self.assignments[fee.pk] or pair[0] in self.assignments[fee.pk]
        ]
        entries = []
        discountable_amounts = []
        for fee in applicable_fees:
            fee_date = fee.effective_date or (
                fee.created_at.date() if fee.created_at else None
            )
            starts_ok = (
                not sliding
                or not sliding.date
                or (fee_date and fee_date >= sliding.date)
            )
            ends_ok = (
                not sliding
                or not sliding.expiration_date
                or (fee_date and fee_date <= sliding.expiration_date)
            )
            adjusted_amount = fee.amount
            if sliding and sliding.percent is not None and starts_ok and ends_ok:
                adjusted_amount -= compute_sliding_discount_rounded(
                    fee.amount, sliding.percent
                )
            entries.append(
                {
                    "date": fee_date,
                    "due_date": fee.due_date,
                    "type": "Fee",
                    "name": fee.name,
                    "amount": fee.amount,
                    "adjusted_amount": adjusted_amount,
                }
            )
            if not (
                sliding
                and fee_date
                and (
                    (sliding.date and fee_date < sliding.date)
                    or (sliding.expiration_date and fee_date > sliding.expiration_date)
                )
            ):
                discountable_amounts.append(fee.amount)

        for signup in travel_charges:
            fee_date = signup.balance_effective_date or signup.event.start_date
            starts_ok = (
                not sliding
                or not sliding.date
                or (fee_date and fee_date >= sliding.date)
            )
            ends_ok = (
                not sliding
                or not sliding.expiration_date
                or (fee_date and fee_date <= sliding.expiration_date)
            )
            adjusted_amount = signup.balance_amount
            if sliding and sliding.percent is not None and starts_ok and ends_ok:
                adjusted_amount -= compute_sliding_discount_rounded(
                    signup.balance_amount, sliding.percent
                )
            entries.append(
                {
                    "date": fee_date,
                    "due_date": signup.event.travel_fee_due_date
                    or signup.event.start_date,
                    "type": "Travel Fee",
                    "name": f"Travel: {signup.event.name}",
                    "amount": signup.balance_amount,
                    "adjusted_amount": adjusted_amount,
                }
            )
            if not (
                sliding
                and fee_date
                and (
                    (sliding.date and fee_date < sliding.date)
                    or (sliding.expiration_date and fee_date > sliding.expiration_date)
                )
            ):
                discountable_amounts.append(signup.balance_amount)

        discount = Decimal("0")
        if sliding and sliding.percent is not None:
            discount = compute_sliding_discount_rounded(
                sum(discountable_amounts, start=Decimal("0")), sliding.percent
            )
            entries.append(
                {
                    "date": sliding.date or sliding.created_at.date(),
                    "type": "Sliding Scale",
                    "name": f"Sliding scale (owes {sliding.percent}%)",
                    "amount": Decimal("0.00"),
                    "adjusted_amount": Decimal("0.00"),
                }
            )

        for payment in self.payments[pair]:
            payment_method_label = dict(Payment.PAID_VIA_CHOICES).get(
                payment.paid_via, payment.paid_via
            )
            details = (
                f" (check #{payment.check_number})"
                if payment.paid_via == "check" and payment.check_number
                else ""
            )
            if payment.paid_via == "other" and payment.notes:
                details += f" — {payment.notes}"
            entries.append(
                {
                    "date": payment.paid_on,
                    "type": "Payment",
                    "name": f"Payment via {payment_method_label}{details}",
                    "amount": -payment.amount,
                    "adjusted_amount": -payment.amount,
                    "payment_id": payment.id,
                }
            )

        entries.sort(
            key=lambda entry: (entry["date"] is None, entry["date"], entry["type"])
        )
        total_fees = sum(
            entry["amount"]
            for entry in entries
            if entry["type"] in ("Fee", "Travel Fee")
        )
        total_payments = -sum(
            entry["amount"] for entry in entries if entry["type"] == "Payment"
        )
        balance = total_fees - discount - total_payments
        balance_data = {
            "entries": entries,
            "total_fees": total_fees,
            "total_sliding": discount,
            "total_payments": total_payments,
            "balance": balance,
            "past_due": _past_due_balance(
                entries, sliding, discount, total_payments, balance
            ),
            "sliding_scale": sliding,
            "all_overlapping_sliding_scales": overlapping_scales,
            "overlapping_sliding_count": len(overlapping_scales),
        }
        self._cache[cache_key] = balance_data
        return balance_data
