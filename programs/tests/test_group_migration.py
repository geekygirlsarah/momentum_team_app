from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from orders.models import OrderItem
from programs.models import Enrollment


class ProgramGroupDataMigrationTests(TransactionTestCase):
    migrate_to = [
        ("orders", "0011_orderitem_groups"),
        ("programs", "0150_remove_adult_insert_insert_and_more"),
    ]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        executor = MigrationExecutor(connection)
        executor.migrate(cls.migrate_to)
        cls.legacy_apps = executor.loader.project_state(cls.migrate_to).apps

    @classmethod
    def tearDownClass(cls):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
        super().tearDownClass()

    def test_legacy_enrollment_and_order_assignments_copy_before_field_removal(self):
        OrganizationModel = self.legacy_apps.get_model("organizations", "Organization")
        ProgramModel = self.legacy_apps.get_model("programs", "Program")
        StudentModel = self.legacy_apps.get_model("programs", "Student")
        CrewModel = self.legacy_apps.get_model("programs", "Crew")
        SubTeamModel = self.legacy_apps.get_model("programs", "SubTeam")
        EnrollmentModel = self.legacy_apps.get_model("programs", "Enrollment")
        OrderItemModel = self.legacy_apps.get_model("orders", "OrderItem")

        organization = OrganizationModel.objects.create(
            name="Group Migration Organization", slug="group-migration"
        )
        program = ProgramModel.objects.create(
            organization=organization, name="Migration Program"
        )
        student = StudentModel.objects.create(
            organization=organization,
            legal_first_name="Migration",
            last_name="Student",
        )
        crew = CrewModel.objects.create(
            organization=organization,
            program=program,
            name="Build",
            color="#123456",
        )
        subteam = SubTeamModel.objects.create(
            organization=organization,
            program=program,
            name="Chassis",
            color="#654321",
        )
        enrollment = EnrollmentModel.objects.create(
            organization=organization,
            student=student,
            program=program,
            crew=crew,
            subteam=subteam,
        )
        item = OrderItemModel.objects.create(
            organization=organization,
            program=program,
            item_name="Build supplies",
            quantity=1,
            unit_price="12.50",
            crew=crew,
            subteam=subteam,
        )

        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

        enrollment = Enrollment.objects.get(pk=enrollment.pk)
        item = OrderItem.objects.get(pk=item.pk)
        expected_groups = {"Build", "Chassis"}
        self.assertSetEqual(
            set(enrollment.groups.values_list("name", flat=True)), expected_groups
        )
        self.assertSetEqual(
            set(item.groups.values_list("name", flat=True)), expected_groups
        )
