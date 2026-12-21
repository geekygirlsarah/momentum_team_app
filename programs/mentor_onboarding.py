from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db.models import (
    BooleanField,
    CharField,
    F,
    IntegerField,
    Q,
    TextField,
    Value,
)

from organizations.models import UserOrganizationMembership

from .models import (
    BackgroundCheck,
    BackgroundCheckType,
    MentorAgreement,
    MentorAgreementAcceptance,
    MentorOnboardingApprovalConfirmation,
    MentorOnboardingStep,
    MentorOnboardingStepCompletion,
)


def _lead_user_ids(adults, organization):
    user_ids = {adult.user_id for adult in adults if adult.user_id}
    if not user_ids:
        return set()

    lead_ids = {
        adult.user_id
        for adult in adults
        if adult.user_id and getattr(adult.user, "is_superuser", False)
    }
    memberships = UserOrganizationMembership.objects.filter(
        user_id__in=user_ids
    ).values_list("user_id", "organization_id", "role", "is_active")
    users_with_memberships = set()
    for user_id, organization_id, role, is_active in memberships:
        users_with_memberships.add(user_id)
        if organization_id == organization.pk and role == "LeadMentor" and is_active:
            lead_ids.add(user_id)

    legacy_leads = set(
        Group.objects.filter(name="LeadMentor", user__id__in=user_ids).values_list(
            "user__id", flat=True
        )
    )
    lead_ids.update(legacy_leads - users_with_memberships)
    return lead_ids


def _required_check_types(adult, check_types, is_lead):
    required = []
    for check_type in check_types:
        if (is_lead and check_type.applies_to_lead_mentors) or (
            adult.is_mentor and check_type.applies_to_mentors
        ):
            required.append(check_type)
        elif adult.is_parent and check_type.applies_to_parents:
            required.append(check_type)
        elif adult.is_alumni and check_type.applies_to_alumni:
            required.append(check_type)
    return required


def populate_mentor_onboarding_progress(adults, organization):
    """Attach batched onboarding status and checklist rows to mentor profiles."""
    from applications.models import Application

    adults = list(adults)
    if not adults:
        return adults

    adult_ids = {adult.pk for adult in adults}
    step_rows = (
        MentorOnboardingStep.objects.for_organization(organization)
        .filter(organization=organization, is_active=True)
        .annotate(
            onboarding_kind=Value("custom", output_field=CharField()),
            applies_to_mentors=Value(False, output_field=BooleanField()),
            applies_to_lead_mentors=Value(False, output_field=BooleanField()),
            applies_to_parents=Value(False, output_field=BooleanField()),
            applies_to_alumni=Value(False, output_field=BooleanField()),
            validity_years=Value(0, output_field=IntegerField()),
        )
        .order_by()
        .values(
            "onboarding_kind",
            "id",
            "title",
            "description",
            "is_required",
            "display_order",
            "mentor_can_complete",
            "applies_to_mentors",
            "applies_to_lead_mentors",
            "applies_to_parents",
            "applies_to_alumni",
            "validity_years",
        )
    )
    agreement_rows = (
        MentorAgreement.objects.for_organization(organization)
        .filter(organization=organization, is_active=True)
        .annotate(
            onboarding_kind=Value("agreement", output_field=CharField()),
            description=Value("", output_field=TextField()),
            is_required=Value(True, output_field=BooleanField()),
            display_order=Value(0, output_field=IntegerField()),
            mentor_can_complete=Value(False, output_field=BooleanField()),
            applies_to_mentors=Value(False, output_field=BooleanField()),
            applies_to_lead_mentors=Value(False, output_field=BooleanField()),
            applies_to_parents=Value(False, output_field=BooleanField()),
            applies_to_alumni=Value(False, output_field=BooleanField()),
            validity_years=Value(0, output_field=IntegerField()),
        )
        .order_by()
        .values(
            "onboarding_kind",
            "id",
            "title",
            "description",
            "is_required",
            "display_order",
            "mentor_can_complete",
            "applies_to_mentors",
            "applies_to_lead_mentors",
            "applies_to_parents",
            "applies_to_alumni",
            "validity_years",
        )
    )
    check_type_rows = (
        BackgroundCheckType.objects.for_organization(organization)
        .filter(organization=organization, is_active=True)
        .annotate(
            onboarding_kind=Value("clearance_type", output_field=CharField()),
            title=F("name"),
            is_required=Value(True, output_field=BooleanField()),
            mentor_can_complete=Value(False, output_field=BooleanField()),
        )
        .order_by()
        .values(
            "onboarding_kind",
            "id",
            "title",
            "description",
            "is_required",
            "display_order",
            "mentor_can_complete",
            "applies_to_mentors",
            "applies_to_lead_mentors",
            "applies_to_parents",
            "applies_to_alumni",
            "validity_years",
        )
    )
    config_rows = list(
        step_rows.union(agreement_rows, check_type_rows).order_by(
            "onboarding_kind", "display_order", "title", "id"
        )
    )
    active_steps = []
    active_agreement_ids = set()
    check_types = []
    for row in config_rows:
        if row["onboarding_kind"] == "custom":
            active_steps.append(
                MentorOnboardingStep(
                    pk=row["id"],
                    organization=organization,
                    title=row["title"],
                    description=row["description"],
                    is_required=row["is_required"],
                    display_order=row["display_order"],
                    mentor_can_complete=row["mentor_can_complete"],
                    is_active=True,
                )
            )
        elif row["onboarding_kind"] == "agreement":
            active_agreement_ids.add(row["id"])
        else:
            check_types.append(
                BackgroundCheckType(
                    pk=row["id"],
                    organization=organization,
                    name=row["title"],
                    description=row["description"],
                    display_order=row["display_order"],
                    validity_years=row["validity_years"],
                    applies_to_mentors=row["applies_to_mentors"],
                    applies_to_lead_mentors=row["applies_to_lead_mentors"],
                    applies_to_parents=row["applies_to_parents"],
                    applies_to_alumni=row["applies_to_alumni"],
                    is_active=True,
                )
            )

    annotated_application_status = all(
        hasattr(adult, "onboarding_application_linked") for adult in adults
    )
    application_data = {}
    manual_approval_ids = set()
    if annotated_application_status:
        application_data = {
            adult.pk: {
                "approved": adult.onboarding_application_approved,
                "reviewed_by_id": None,
                "reviewed_at": None,
            }
            for adult in adults
            if adult.onboarding_application_linked
        }
        manual_approval_ids = {
            adult.pk for adult in adults if adult.onboarding_approval_confirmed
        }
    else:
        linked_applications = Application.objects.for_organization(organization).filter(
            organization=organization,
            applicant_type=Application.Type.MENTOR,
            converted_mentor_adult_id__in=adult_ids,
            converted_mentor_adult__organization=organization,
        )
        for (
            adult_id,
            status,
            reviewed_by_id,
            reviewed_at,
        ) in linked_applications.values_list(
            "converted_mentor_adult_id", "status", "reviewed_by_id", "reviewed_at"
        ):
            current = application_data.setdefault(
                adult_id,
                {
                    "approved": False,
                    "reviewed_by_id": None,
                    "reviewed_at": None,
                },
            )
            if status in (
                Application.Status.APPROVED,
                Application.Status.APPROVED_SIGNED,
                Application.Status.CONVERTED,
            ):
                current["approved"] = True
                current["reviewed_by_id"] = reviewed_by_id
                current["reviewed_at"] = reviewed_at

    reviewer_ids = {
        data["reviewed_by_id"]
        for data in application_data.values()
        if data["approved"] and data["reviewed_by_id"]
    }
    reviewers = get_user_model().objects.in_bulk(reviewer_ids)

    confirmations = {}
    if not annotated_application_status:
        confirmations = {
            confirmation.adult_id: confirmation
            for confirmation in MentorOnboardingApprovalConfirmation.objects.for_organization(
                organization
            )
            .filter(
                organization=organization,
                adult_id__in=adult_ids,
                adult__organization=organization,
            )
            .select_related("confirmed_by")
        }
    else:
        manual_approval_ids = {
            adult_id
            for adult_id in manual_approval_ids
            if adult_id not in application_data
        }
    completions = {}
    if active_steps:
        completions = {
            (completion.adult_id, completion.step_id): completion
            for completion in MentorOnboardingStepCompletion.objects.for_organization(
                organization
            )
            .filter(
                organization=organization,
                adult_id__in=adult_ids,
                adult__organization=organization,
                step__in=active_steps,
                step__organization=organization,
            )
            .select_related("completed_by", "step")
        }

    accepted_agreements = {}
    if active_agreement_ids:
        for adult_id, agreement_id in (
            MentorAgreementAcceptance.objects.for_organization(organization)
            .filter(
                organization=organization,
                adult_id__in=adult_ids,
                adult__organization=organization,
                agreement_id__in=active_agreement_ids,
                agreement__organization=organization,
                agreement__is_active=True,
            )
            .values_list("adult_id", "agreement_id")
        ):
            accepted_agreements.setdefault(adult_id, set()).add(agreement_id)

    lead_ids = _lead_user_ids(adults, organization) if check_types else set()
    required_types_by_adult = {
        adult.pk: _required_check_types(adult, check_types, adult.user_id in lead_ids)
        for adult in adults
    }
    required_type_ids = {
        check_type.pk
        for required_types in required_types_by_adult.values()
        for check_type in required_types
    }
    valid_check_type_ids_by_adult = {adult.pk: set() for adult in adults}
    if required_type_ids:
        adults_have_prefetched_checks = all(
            "background_checks" in getattr(adult, "_prefetched_objects_cache", {})
            for adult in adults
        )
        if adults_have_prefetched_checks:
            check_rows = (
                check for adult in adults for check in adult.background_checks.all()
            )
        else:
            check_rows = (
                BackgroundCheck.objects.for_organization(organization)
                .filter(
                    organization=organization,
                    adult_id__in=adult_ids,
                    adult__organization=organization,
                    check_type_id__in=required_type_ids,
                    check_type__organization=organization,
                )
                .select_related("check_type")
            )
        for check in check_rows:
            if (
                check.organization_id == organization.pk
                and check.adult_id in adult_ids
                and check.student_id is None
                and check.check_type.organization_id == organization.pk
                and check.is_valid
            ):
                valid_check_type_ids_by_adult[check.adult_id].add(check.check_type_id)

    for adult in adults:
        application = application_data.get(adult.pk)
        confirmation = confirmations.get(adult.pk)
        approved = bool(application and application["approved"]) or bool(
            not application and (confirmation or adult.pk in manual_approval_ids)
        )
        application_actor = None
        application_completed_at = None
        if application and application["approved"]:
            application_actor = reviewers.get(application["reviewed_by_id"])
            application_completed_at = application["reviewed_at"]
        elif confirmation:
            application_actor = confirmation.confirmed_by
            application_completed_at = confirmation.confirmed_at

        rows = [
            {
                "kind": "application",
                "key": "application_approved",
                "title": "Application approved",
                "description": (
                    "Approval is linked to the mentor application, or confirmed "
                    "by a lead for older records."
                ),
                "is_complete": approved,
                "is_required": True,
                "completed_by": application_actor,
                "completed_at": application_completed_at,
                "can_confirm_manually": application is None,
            }
        ]

        required_types = required_types_by_adult[adult.pk]
        clearance_incomplete = False
        if required_types:
            required_type_ids = {check_type.pk for check_type in required_types}
            clearance_incomplete = not required_type_ids.issubset(
                valid_check_type_ids_by_adult[adult.pk]
            )
            rows.append(
                {
                    "kind": "clearances",
                    "key": "background_clearances",
                    "title": "Background clearances",
                    "description": (
                        "All active clearances configured for this mentor "
                        "must be current."
                    ),
                    "is_complete": not clearance_incomplete,
                    "is_required": True,
                    "completed_by": None,
                    "completed_at": None,
                    "can_confirm_manually": False,
                }
            )

        if active_agreement_ids:
            accepted_ids = accepted_agreements.get(adult.pk, set())
            rows.append(
                {
                    "kind": "agreements",
                    "key": "organization_agreements",
                    "title": "Organization agreements",
                    "description": "Accept all active mentor agreement versions.",
                    "is_complete": active_agreement_ids.issubset(accepted_ids),
                    "is_required": True,
                    "completed_by": None,
                    "completed_at": None,
                    "can_confirm_manually": False,
                }
            )

        for step in active_steps:
            completion = completions.get((adult.pk, step.pk))
            rows.append(
                {
                    "kind": "custom",
                    "key": f"custom_{step.pk}",
                    "title": step.title,
                    "description": step.description,
                    "is_complete": completion is not None,
                    "is_required": step.is_required,
                    "completed_by": completion.completed_by if completion else None,
                    "completed_at": completion.completed_at if completion else None,
                    "can_confirm_manually": False,
                    "step": step,
                    "mentor_can_complete": step.mentor_can_complete,
                }
            )

        for number, row in enumerate(rows, start=1):
            row["number"] = number

        adult.onboarding_steps = rows
        required_rows = [row for row in rows if row["is_required"]]
        adult.onboarding_total = len(required_rows)
        adult.onboarding_completed = sum(row["is_complete"] for row in required_rows)
        adult.onboarding_percent = (
            adult.onboarding_completed * 100 // adult.onboarding_total
            if adult.onboarding_total
            else 0
        )
        adult.onboarding_clearance_incomplete = clearance_incomplete

    return adults


def build_mentor_onboarding_overview(adults, organization):
    """Group mentor checklist rows by step for the lead-only overview."""
    adults = list(adults)
    populate_mentor_onboarding_progress(adults, organization)

    items = {}

    def add_item(key, title, description, is_required, sort_key):
        return items.setdefault(
            key,
            {
                "key": key,
                "title": title,
                "description": description,
                "is_required": is_required,
                "sort_key": sort_key,
                "applicable_mentor_ids": set(),
                "pending_mentor_ids": set(),
            },
        )

    add_item(
        "application_approved",
        "Application approved",
        (
            "Approval is linked to the mentor application, or confirmed by a "
            "lead for older records."
        ),
        True,
        (0, 0, "application approved", 0),
    )

    custom_steps = MentorOnboardingStep.objects.for_organization(organization).filter(
        organization=organization, is_active=True
    )
    for step in custom_steps:
        add_item(
            f"custom_{step.pk}",
            step.title,
            step.description,
            step.is_required,
            (3, step.display_order, step.title.casefold(), step.pk),
        )

    if (
        MentorAgreement.objects.for_organization(organization)
        .filter(organization=organization, is_active=True)
        .exists()
    ):
        add_item(
            "organization_agreements",
            "Organization agreements",
            "Accept all active mentor agreement versions.",
            True,
            (2, 0, "organization agreements", 0),
        )

    clearance_type_query = BackgroundCheckType.objects.for_organization(
        organization
    ).filter(organization=organization, is_active=True)
    if clearance_type_query.filter(
        Q(applies_to_mentors=True) | Q(applies_to_lead_mentors=True)
    ).exists():
        add_item(
            "background_clearances",
            "Background clearances",
            "All active clearances configured for this mentor must be current.",
            True,
            (1, 0, "background clearances", 0),
        )

    for adult in adults:
        for row in adult.onboarding_steps:
            item = items.get(row["key"])
            if item is None:
                rank = {"application": 0, "clearances": 1, "agreements": 2}.get(
                    row["kind"], 3
                )
                onboarding_step = row.get("step")
                item = add_item(
                    row["key"],
                    row["title"],
                    row["description"],
                    row["is_required"],
                    (
                        rank,
                        0,
                        row["title"].casefold(),
                        onboarding_step.pk if onboarding_step else 0,
                    ),
                )
            item["applicable_mentor_ids"].add(adult.pk)
            if not row["is_complete"]:
                item["pending_mentor_ids"].add(adult.pk)

    ordered_items = []
    for number, item in enumerate(
        sorted(items.values(), key=lambda value: value["sort_key"]), start=1
    ):
        item["number"] = number
        item["applicable_mentor_count"] = len(item["applicable_mentor_ids"])
        item["pending_mentors"] = [
            adult for adult in adults if adult.pk in item["pending_mentor_ids"]
        ]
        ordered_items.append(item)
    return ordered_items
