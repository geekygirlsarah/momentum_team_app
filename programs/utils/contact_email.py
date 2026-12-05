"""Profile contact addresses for organization communications."""


def profile_contact_email(profile):
    for value in (profile.personal_email, profile.org_email):
        if value and value.strip():
            return value.strip()
    return None
