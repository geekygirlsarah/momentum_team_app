from organizations.models import Organization
from organizations.utils import update_organization_settings


def create_organization(*, settings, **fields):
    """Create a test organization with settings in its canonical document."""
    organization = Organization.objects.create(**fields)
    update_organization_settings(organization, settings)
    return organization
