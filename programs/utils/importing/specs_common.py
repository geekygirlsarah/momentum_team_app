from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from programs.constants import PHONE_TYPE_CHOICES, RELATIONSHIP_CHOICES, TEAM_TYPES
from programs.models import (
    Adult,
    AdultStudentRelationship,
    BackgroundCheck,
    BackgroundCheckType,
    Enrollment,
    Group,
    Program,
    RaceEthnicity,
    School,
    SchoolDistrict,
    Student,
    Team,
)
from programs.permission_views import can_user_write
from programs.utils.email_coordination import claim_profile_emails

from .engine import apply_update_policy, should_touch_existing
from .framework import ImportField, _as_text, _parse_bool, _parse_date, _parse_int
from .spec import POLICY_ADD_ONLY, ImportContext, ImportSpec, RowResult


def _clean_str(value):
    value = _as_text(value)
    return value or ""


def _parse_year(value):
    year = _parse_int(value)
    if year is None:
        return None
    if year < 1900 or year > 2200:
        raise ValueError(f"Expected a valid year but got '{value}'.")
    return year


def _parse_choice(value, choices):
    text = _as_text(value)
    if not text:
        return ""
    lowered = text.lower()
    valid = {str(k).lower(): str(k) for k, _ in choices}
    labels = {str(label).lower(): str(k) for k, label in choices}
    if lowered in valid:
        return valid[lowered]
    if lowered in labels:
        return labels[lowered]
    # common phone types
    synonyms = {"mobile": "cell", "c": "cell", "h": "home", "w": "work"}
    if lowered in synonyms and synonyms[lowered] in valid:
        return synonyms[lowered]
    raise ValueError(f"Expected one of {', '.join(k for k, _ in choices)}.")


def _normalize_rel(value):
    text = _as_text(value)
    if not text:
        return "", ""
    lowered = text.strip().lower()
    keys = {k for k, _ in RELATIONSHIP_CHOICES}
    labels = {label.lower(): k for k, label in RELATIONSHIP_CHOICES}
    synonyms = {
        "mom": ("mother", "Mother"),
        "mother": ("mother", "Mother"),
        "dad": ("father", "Father"),
        "father": ("father", "Father"),
        "stepmom": ("parent", "Stepmother"),
        "stepmother": ("parent", "Stepmother"),
        "stepdad": ("parent", "Stepfather"),
        "stepfather": ("parent", "Stepfather"),
        "grandma": ("grandmother", "Grandmother"),
        "grandmother": ("grandmother", "Grandmother"),
        "grandpa": ("grandfather", "Grandfather"),
        "grandfather": ("grandfather", "Grandfather"),
        "aunt": ("pibling", "Aunt"),
        "uncle": ("pibling", "Uncle"),
        "guardian": ("guardian", "Guardian"),
        "parent": ("parent", "Parent"),
        "sister": ("sibling", "Sister"),
        "brother": ("sibling", "Brother"),
        "sibling": ("sibling", "Sibling"),
        "family friend": ("family_friend", "Family friend"),
    }
    if lowered in keys:
        return lowered, ""
    if lowered in labels:
        return labels[lowered], ""
    if lowered in synonyms:
        return synonyms[lowered]
    # unknown but provided: keep as other + specific
    return "other", text.strip()


def _name_key(first, last):
    return (str(first or "").strip().lower(), str(last or "").strip().lower())


def _find_student(org, data, match_mode):
    qs = Student.objects.for_organization(org)
    # explicit system id (used by some internal exports/tools)
    student_id = data.get("student_id") or data.get("id")
    if _as_text(student_id).isdigit():
        found = qs.filter(pk=int(_as_text(student_id))).first()
        return (found, None) if found else (None, None)
    org_id = _as_text(data.get("org_account_id"))
    email = _as_text(data.get("personal_email")).lower()
    org_email = _as_text(data.get("org_email")).lower()
    first = _as_text(data.get("preferred_first_name") or data.get("legal_first_name"))
    legal_first = _as_text(
        data.get("legal_first_name") or data.get("preferred_first_name")
    )
    last = _as_text(data.get("last_name"))
    dob = data.get("date_of_birth")

    def one_or_error(matches, label):
        count = matches.count()
        if count == 1:
            return matches.first(), None
        if count == 0:
            return None, None
        return (
            None,
            f"Multiple existing students match by {label}; import skipped to avoid updating the wrong record.",
        )

    if match_mode == "org_account_id":
        if org_id:
            return one_or_error(
                qs.filter(org_account_id__iexact=org_id), "org account ID"
            )
        return None, "No org account ID provided for matching."
    if match_mode == "email":
        if email:
            found, err = one_or_error(
                qs.filter(personal_email__iexact=email), "personal email"
            )
            if found or err:
                return found, err
        if org_email:
            return one_or_error(qs.filter(org_email__iexact=org_email), "org email")
        return None, "No email provided for matching."
    # name_dob
    if not last or not (legal_first or first):
        return None, "First/last name is required for name matching."
    candidates = qs.filter(last_name__iexact=last)
    if legal_first:
        by_legal = candidates.filter(legal_first_name__iexact=legal_first)
    else:
        by_legal = candidates.none()
    by_pref = (
        candidates.filter(preferred_first_name__iexact=first)
        if first
        else candidates.none()
    )
    matches = (by_legal | by_pref).distinct()
    if dob:
        matches = matches.filter(date_of_birth=dob)
    if matches.count() == 1:
        return matches.first(), None
    if matches.count() == 0:
        return None, None
    return (
        None,
        "Multiple existing students match by name/DOB; import skipped to avoid updating the wrong record.",
    )


def _resolve_school(org, school_name):
    name = _as_text(school_name)
    if not name:
        return None, None
    existing = (
        School.objects.for_organization(org).filter(name__iexact=name).order_by("pk")
    )
    count = existing.count()
    if count == 1:
        return existing.first(), None
    if count > 1:
        return None, f"Multiple schools named '{name}' exist; school was not set."
    return School.objects.create(organization=org, name=name), None
