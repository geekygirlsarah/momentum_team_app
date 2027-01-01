import re

from django.db import models

from organizations.models import OrganizationManager, OrganizationQuerySet
from programs.constants import STATE_CHOICES
from programs.validators import validate_zip_code


class NCESSchool(models.Model):
    """Shared, read-only NCES public and private school catalog record.

    This is reference data (not organization-owned). Identifiers are stored as
    text to preserve leading zeroes from the source CSV.
    """

    class SchoolType(models.TextChoices):
        PUBLIC = "public", "Public"
        PRIVATE = "private", "Private"

    catalog_id = models.CharField(
        max_length=12,
        primary_key=True,
        editable=False,
        help_text="Public NCESSCH or a PPIN-prefixed private-school key.",
    )
    ncessch = models.CharField(
        max_length=12,
        unique=True,
        null=True,
        blank=True,
        verbose_name="NCESSCH",
        help_text="NCES school ID (NCESSCH). Kept as text to preserve leading zeroes.",
    )
    ppin = models.CharField(
        max_length=8,
        unique=True,
        null=True,
        blank=True,
        verbose_name="PPIN",
        help_text="NCES private-school identifier, stored as text.",
    )
    school_type = models.CharField(
        max_length=7,
        choices=SchoolType.choices,
        default=SchoolType.PUBLIC,
        db_index=True,
    )
    lea_id = models.CharField(
        max_length=7,
        blank=True,
        default="",
        db_index=True,
        verbose_name="LEAID",
        help_text="NCES district/local education agency ID. Kept as text; not a district name.",
    )
    op_state_fips = models.CharField(
        max_length=2,
        blank=True,
        default="",
        verbose_name="OPSTFIPS",
        help_text="NCES operational state FIPS code (public-school source field).",
    )
    state_fips = models.CharField(
        max_length=2,
        blank=True,
        default="",
        verbose_name="STFIP",
        help_text="FIPS code for the school's reported location state.",
    )
    county_fips = models.CharField(
        max_length=5,
        blank=True,
        default="",
        verbose_name="CNTY",
        help_text="FIPS code for the school's county.",
    )
    name = models.CharField(max_length=60, db_index=True)
    street = models.CharField(max_length=100, blank=True, default="")
    city = models.CharField(max_length=100, blank=True, default="", db_index=True)
    state = models.CharField(max_length=8, blank=True, default="", db_index=True)
    zip_code = models.CharField(max_length=8, blank=True, default="")
    county_name = models.CharField(max_length=100, blank=True, default="")
    locale_code = models.CharField(max_length=2, blank=True, default="")
    cbsa_code = models.CharField(max_length=5, blank=True, default="")
    cbsa_name = models.CharField(max_length=100, blank=True, default="")
    cbsa_type = models.CharField(max_length=1, blank=True, default="")
    csa_code = models.CharField(max_length=3, blank=True, default="")
    csa_name = models.CharField(max_length=100, blank=True, default="")
    congressional_district = models.CharField(max_length=4, blank=True, default="")
    state_legislative_district_lower = models.CharField(
        max_length=5, blank=True, default=""
    )
    state_legislative_district_upper = models.CharField(
        max_length=5, blank=True, default=""
    )
    latitude = models.DecimalField(
        max_digits=9, decimal_places=6, null=True, blank=True
    )
    longitude = models.DecimalField(
        max_digits=9, decimal_places=6, null=True, blank=True
    )
    source_school_year = models.CharField(
        max_length=10,
        blank=True,
        default="",
        help_text="School year from the NCES source file (for example, 2024-2025).",
    )

    class Meta:
        ordering = ["name", "state", "city", "catalog_id"]
        verbose_name = "NCES school"
        verbose_name_plural = "NCES schools"

    def __str__(self):
        location = ", ".join(part for part in [self.city, self.state] if part)
        label = f"{self.name} ({location})" if location else self.name
        return f"{label} [{self.get_school_type_display()}]"

    @property
    def display_location(self):
        parts = [self.city, self.state, self.zip_code]
        return ", ".join(part for part in parts if part)


class SchoolDistrict(models.Model):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="school_districts",
        help_text="Organization that owns this school district (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    name = models.CharField(max_length=150)

    class Meta:
        unique_together = ("organization", "name")
        ordering = ["name"]

    def __str__(self):
        return self.name


class School(models.Model):
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="schools",
        help_text="Organization that owns this school (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    name = models.CharField(max_length=150)
    district = models.ForeignKey(
        SchoolDistrict,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="schools",
        verbose_name="School district",
    )
    street_address = models.CharField(max_length=255, blank=True, null=True)
    city = models.CharField(max_length=100, blank=True, null=True)
    state = models.CharField(
        max_length=50, choices=STATE_CHOICES, blank=True, null=True, default="PA"
    )
    zip_code = models.CharField(
        max_length=20, blank=True, null=True, validators=[validate_zip_code]
    )

    class Meta:
        unique_together = ("organization", "name")
        ordering = ["name"]

    def __str__(self):
        return self.name


class RaceEthnicity(models.Model):
    """Canonical race/ethnicity options for Students (multi-select)."""

    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.PROTECT,
        related_name="race_ethnicities",
        help_text="Organization that owns this race/ethnicity option (multi-tenant).",
    )
    objects = OrganizationManager.from_queryset(OrganizationQuerySet)()

    key = models.SlugField(max_length=50)
    name = models.CharField(max_length=100)
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        unique_together = ("organization", "key")
        ordering = ["display_order", "name"]
        verbose_name_plural = "Race/Ethnicity Options"

    def __str__(self):
        return self.name

    @classmethod
    def match_from_text(cls, text: str, organization=None):
        """Best-effort mapping from a free-text race/ethnicity string to option queryset.
        Matches by keyword; supports comma/semicolon-separated lists.
        """
        if not text:
            return cls.objects.none()

        s = (text or "").lower()
        # Split on common separators to get tokens too
        parts = [p.strip() for p in re.split(r"[;,/\\]|\band\b", s) if p.strip()]
        hay = " " + s + " "
        keys = set()

        def has(substr):
            return substr in hay

        # American Indian or Alaska Native
        if (
            any(
                "american indian" in p or "alaska" in p or "native american" in p
                for p in parts
            )
            or has("american indian")
            or has("alaska")
            or has("native american")
        ):
            keys.add("american-indian-or-alaska-native")
        # Asian
        if has(" asian"):
            keys.add("asian")
        # Black or African-American
        if has("black") or has("african-american") or has("african american"):
            keys.add("black-or-african-american")
        # Hispanic or Latino
        if has("hispanic") or has("latino") or has("latina") or has("latinx"):
            keys.add("hispanic-or-latino")
        # Middle Eastern or North African
        if has("middle eastern") or has("north african") or has("mena"):
            keys.add("middle-eastern-or-north-african")
        # Native Hawaiian or Other Pacific Islander
        if has("hawaiian") or has("pacific islander"):
            keys.add("native-hawaiian-or-other-pacific-islander")
        # White
        if has(" white"):
            keys.add("white")
        # Other
        if has("other") or (not keys and s.strip()):
            # If text provided but no match, classify as other
            keys.add("other")
        qs = cls.objects.filter(key__in=keys)
        if organization is not None:
            qs = qs.filter(organization=organization)
        return qs
