from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction

from programs.models import Adult, AdultStudentRelationship, Student
from programs.utils.email_coordination import claim_profile_emails

from .framework import ImportField, _as_text, _parse_date
from .spec import POLICY_ADD_ONLY, ImportSpec, RowResult
from .specs_common import _find_student, _normalize_rel


def _relationship_fields():
    return [
        ImportField(
            "student_id", "Student ID (system)", aliases=["StudentID", "student id"]
        ),
        ImportField(
            "student_org_account_id",
            "Student org account ID",
            aliases=["Andrew ID", "AndrewID", "Account ID", "org_account_id", "org_id"],
        ),
        ImportField(
            "student_legal_first_name",
            "Student legal first name",
            aliases=["Legal First Name"],
        ),
        ImportField(
            "student_first_name",
            "Student first name",
            aliases=["First Name", "Preferred First Name"],
        ),
        ImportField("student_last_name", "Student last name", aliases=["Last Name"]),
        ImportField(
            "student_date_of_birth",
            "Student date of birth",
            aliases=["Date of Birth", "DOB"],
            parser=_parse_date,
        ),
        ImportField(
            "parent_first_name",
            "Parent/guardian first name",
            aliases=[
                "Primary Parent First Name",
                "Secondary Parent First Name",
                "First Name Parent",
            ],
        ),
        ImportField(
            "parent_last_name",
            "Parent/guardian last name",
            aliases=["Primary Parent Last Name", "Secondary Parent Last Name"],
        ),
        ImportField(
            "parent_email",
            "Parent/guardian email",
            aliases=["Primary Parent Email", "Secondary Parent Email", "Email"],
        ),
        ImportField(
            "relationship",
            "Relationship",
            aliases=[
                "Primary Parent Relationship",
                "Secondary Parent Relationship",
                "Relationship to Student",
            ],
        ),
        ImportField(
            "role",
            "Contact role",
            aliases=["Primary/Secondary", "Contact Role"],
            help_text="primary or secondary (optional)",
        ),
    ]


def commit_relationship_row(data, ctx, policy, dry_run=False):
    org = ctx.organization
    student_data = {
        "student_id": data.get("student_id"),
        "org_account_id": data.get("student_org_account_id"),
        "legal_first_name": data.get("student_legal_first_name")
        or data.get("student_first_name"),
        "preferred_first_name": data.get("student_first_name"),
        "last_name": data.get("student_last_name"),
        "date_of_birth": data.get("student_date_of_birth"),
    }
    match_mode = (ctx.options or {}).get("match_mode") or "name_dob"
    student, err = _find_student(org, student_data, match_mode)
    if err:
        return RowResult(0, "skip", err)
    if not student:
        return RowResult(0, "skip", "No matching student found (row not changed).")

    first = _as_text(data.get("parent_first_name"))
    last = _as_text(data.get("parent_last_name"))
    email = _as_text(data.get("parent_email")).lower() or None
    if not (first or last or email):
        return RowResult(0, "error", "Parent/guardian name or email is required.")

    relationship, specific = _normalize_rel(data.get("relationship"))
    relationship = relationship or "parent"
    role = _as_text(data.get("role")).lower()
    if role not in ("", "primary", "secondary"):
        role = ""

    with transaction.atomic():
        qs = Adult.objects.for_organization(org)
        parent = None
        if email:
            matches = qs.filter(personal_email__iexact=email)
            if matches.count() == 1:
                parent = matches.first()
            elif matches.count() > 1:
                return RowResult(
                    0, "skip", "Multiple adults match this parent email; skipped."
                )
        if parent is None and first and last:
            matches = qs.filter(legal_first_name__iexact=first, last_name__iexact=last)
            if matches.count() == 1:
                parent = matches.first()
            elif matches.count() > 1:
                return RowResult(
                    0, "skip", "Multiple adults match this parent name; skipped."
                )
        created_parent = False
        if parent is None:
            claim_profile_emails(org, [email])
            parent = Adult.objects.create(
                organization=org,
                legal_first_name=first
                or ((email.split("@")[0]) if email else "Parent"),
                last_name=last or "(contact)",
                personal_email=email,
                is_parent=True,
            )
            created_parent = True
        else:
            if not parent.is_parent:
                parent.is_parent = True
                if not dry_run:
                    parent.save(update_fields=["is_parent", "updated_at"])

        rel_defaults = {
            "relationship_to_student": relationship,
            "specific_relationship": specific or None,
        }
        if dry_run:
            exists = (
                AdultStudentRelationship.objects.for_organization(org)
                .filter(adult=parent, student=student)
                .exists()
            )
            return RowResult(
                0,
                "create" if (created_parent or not exists) else "unchanged",
                f"Would link {parent.display_name} to {student.display_name}.",
            )

        rel, created = AdultStudentRelationship.objects.for_organization(
            org
        ).get_or_create(
            organization=org,
            adult=parent,
            student=student,
            defaults=rel_defaults,
        )
        changed = created
        if not created and policy != POLICY_ADD_ONLY:
            updates = {
                "relationship_to_student": relationship,
                "specific_relationship": specific or None,
            }
            for f, v in updates.items():
                if v in ("", None):
                    continue
                if getattr(rel, f) != v:
                    setattr(rel, f, v)
                    changed = True
            if changed:
                rel.save()
        # set primary/secondary only when role specified and policy allows or missing
        if role == "primary":
            if student.primary_contact_relationship_id != rel.pk and (
                policy != POLICY_ADD_ONLY
                or student.primary_contact_relationship_id is None
            ):
                student.primary_contact_relationship = rel
                student.save(
                    update_fields=["primary_contact_relationship", "updated_at"]
                )
                changed = True
        elif role == "secondary":
            if student.secondary_contact_relationship_id != rel.pk and (
                policy != POLICY_ADD_ONLY
                or student.secondary_contact_relationship_id is None
            ):
                student.secondary_contact_relationship = rel
                student.save(
                    update_fields=["secondary_contact_relationship", "updated_at"]
                )
                changed = True
        if created:
            return RowResult(
                0, "create", f"Linked {parent.display_name} to {student.display_name}."
            )
        if changed:
            return RowResult(
                0, "update", f"Updated relationship for {student.display_name}."
            )
        return RowResult(
            0, "unchanged", f"Relationship already existed for {student.display_name}."
        )


def relationship_spec():
    return ImportSpec(
        key="relationships",
        label="Student-Parent Relationships",
        description="Link existing students to parent/guardian adults. Creates a parent record only when no safe match exists.",
        permission="programs.change_student",
        model_label="AdultStudentRelationship",
        fields=_relationship_fields(),
        match_fields=[
            ("name_dob", "Student name + date of birth"),
            ("org_account_id", "Student org account ID"),
        ],
        default_match="name_dob",
        commit_row=commit_relationship_row,
        preview_row=commit_relationship_row,
    )
