"""Profile contact addresses for organization communications."""

from django.core.exceptions import ValidationError
from django.core.validators import validate_email


def profile_contact_email(profile):
    for value in (profile.personal_email, profile.org_email):
        if value and value.strip():
            return value.strip()
    return None


def is_historical_alumni_pair(is_alumni, graduated):
    return is_alumni and graduated


def unambiguous_local_profile(user, organization):
    profiles = [
        profile
        for profile in (
            getattr(user, "adult_profile", None),
            getattr(user, "student_profile", None),
        )
        if profile is not None
        and profile.organization_id == getattr(organization, "pk", organization)
        and not profile.is_incomplete_application_profile
    ]
    if len(profiles) == 1:
        return profiles[0]
    if len(profiles) == 2:
        adult, student = profiles
        if is_historical_alumni_pair(adult.is_alumni, student.graduated):
            return adult
    return None


def assess_lead_mentor_contact(membership):
    """Return a local contact and its status without logging or sending."""
    profile = getattr(membership.user, "adult_profile", None)
    if (
        profile is None
        or profile.organization_id != membership.organization_id
        or profile.is_incomplete_application_profile
    ):
        return None, "NO_LOCAL_PROFILE"
    address = profile_contact_email(profile)
    if not address:
        return None, "NO_CONTACT"
    try:
        validate_email(address)
    except ValidationError:
        return None, "INVALID_CONTACT"
    return address, None
