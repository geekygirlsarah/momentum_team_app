from copy import deepcopy
from importlib import import_module
from uuid import uuid4

from django.core.management import call_command
from django.db import connection, models
from django.db.migrations.recorder import MigrationRecorder
from django.db.migrations.state import ModelState, ProjectState
from django.test import TransactionTestCase

from organizations.models import Organization, OrganizationSettings


class SchoolDistrictBackfillMigrationTest(TransactionTestCase):
    """Regression tests for the operations in programs.0104_school_district.

    The original migration used AlterField to convert the legacy free-text
    ``School.district`` column into a ForeignKey before backfilling data.
    On PostgreSQL that generates ``USING "district_id"::bigint`` and fails
    with a DataError whenever any school still holds a district name. Run the
    migration against isolated temporary tables so unrelated migrations do not
    need to be replayed for these checks.
    """

    def setUp(self):
        super().setUp()
        suffix = uuid4().hex
        self.school_table = f"test_school_{suffix}"
        self.district_table = f"test_school_district_{suffix}"
        self.addCleanup(self._restore_default_organization)
        self.addCleanup(self._drop_temporary_tables)

    def _restore_default_organization(self):
        organization, _ = Organization.objects.get_or_create(
            subdomain="gos",
            defaults={"name": "Girls of Steel", "is_active": True, "settings": {}},
        )
        OrganizationSettings.objects.get_or_create(organization=organization)

    def _drop_temporary_tables(self):
        tables = set(connection.introspection.table_names())
        with connection.schema_editor() as schema_editor:
            for table in (self.school_table, self.district_table):
                if table in tables:
                    schema_editor.execute(
                        f"DROP TABLE {schema_editor.quote_name(table)}"
                    )

    def _legacy_state(self):
        state = ProjectState()
        state.add_model(
            ModelState(
                app_label="programs",
                name="School",
                fields=[
                    (
                        "id",
                        models.BigAutoField(
                            auto_created=True,
                            primary_key=True,
                            serialize=False,
                            verbose_name="ID",
                        ),
                    ),
                    ("name", models.CharField(max_length=150, unique=True)),
                    (
                        "district",
                        models.CharField(
                            max_length=150,
                            blank=True,
                            null=True,
                            verbose_name="School district",
                        ),
                    ),
                ],
                options={"db_table": self.school_table},
            )
        )
        return state

    def _migration(self):
        migration_module = import_module("programs.migrations.0104_school_district")
        migration = migration_module.Migration("0104_school_district", "programs")
        migration.operations = deepcopy(migration.operations)
        migration.operations[0].options["db_table"] = self.district_table
        return migration

    def test_backfill_after_flush(self):
        call_command("flush", interactive=False, verbosity=0)
        self.assertFalse(Organization.objects.filter(subdomain="gos").exists())
        self.assertIn(
            ("organizations", "0002_seed_gos_organization"),
            MigrationRecorder(connection).applied_migrations(),
        )
        self._check_backfill()
        self.assertFalse(Organization.objects.filter(subdomain="gos").exists())

    def test_backfill_creates_districts_and_links_schools(self):
        self._check_backfill()

    def _check_backfill(self):
        legacy_state = self._legacy_state()
        LegacySchool = legacy_state.apps.get_model("programs", "School")
        with connection.schema_editor() as schema_editor:
            schema_editor.create_model(LegacySchool)

        LegacySchool.objects.create(
            name="Allegheny Valley HS", district="Allegheny Valley School District"
        )
        LegacySchool.objects.create(
            name="Acmetonia Primary", district="Allegheny Valley School District"
        )
        LegacySchool.objects.create(
            name="NA Senior High", district="  North Allegheny School District "
        )
        LegacySchool.objects.create(name="Blank District School", district="")
        LegacySchool.objects.create(name="Null District School", district=None)

        with connection.schema_editor() as schema_editor:
            migrated_state = self._migration().apply(legacy_state, schema_editor)

        School = migrated_state.apps.get_model("programs", "School")
        SchoolDistrict = migrated_state.apps.get_model("programs", "SchoolDistrict")
        av = SchoolDistrict.objects.get(name="Allegheny Valley School District")
        self.assertEqual(School.objects.get(name="Allegheny Valley HS").district, av)
        self.assertEqual(School.objects.get(name="Acmetonia Primary").district, av)
        na = SchoolDistrict.objects.get(name="North Allegheny School District")
        self.assertEqual(School.objects.get(name="NA Senior High").district, na)
        self.assertIsNone(School.objects.get(name="Blank District School").district)
        self.assertIsNone(School.objects.get(name="Null District School").district)
