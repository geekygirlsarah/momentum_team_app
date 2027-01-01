import json

from django.db import connection
from django.test import RequestFactory, TestCase
from django.urls import reverse

from programs.models import NCESSchool
from programs.views.schools import NCESSchoolSearchView


class NCESSchoolSearchTests(TestCase):
    def test_private_school_search_uses_ppin_and_returns_catalog_identifier(self):
        NCESSchool.objects.create(
            catalog_id="PPIN00000033",
            ppin="00000033",
            school_type=NCESSchool.SchoolType.PRIVATE,
            name="Private Academy",
            city="Pittsburgh",
            state="PA",
            zip_code="15213",
        )

        request = RequestFactory().get(reverse("nces_school_search"), {"q": "00000033"})
        response = NCESSchoolSearchView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            json.loads(response.content)["results"][0],
            {
                "id": "PPIN00000033",
                "text": "Private Academy (Pittsburgh, PA) [Private]",
                "name": "Private Academy",
                "city": "Pittsburgh",
                "state": "PA",
                "zip_code": "15213",
                "school_type": NCESSchool.SchoolType.PRIVATE,
            },
        )


class NCESSchoolPatternIndexTests(TestCase):
    def test_catalog_id_and_ncessch_keep_separate_pattern_indexes(self):
        self.assertEqual(NCESSchool._meta.pk.name, "catalog_id")
        self.assertTrue(NCESSchool._meta.get_field("ncessch").unique)

        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE schemaname = current_schema() AND tablename = %s",
                    [NCESSchool._meta.db_table],
                )
                index_definitions = dict(cursor.fetchall())

            catalog_id_index = index_definitions["programs_ncesschool_catalog_id_like"]
            ncessch_index = index_definitions[
                "programs_ncesschool_ncessch_8eb3443a_like"
            ]

            self.assertIn("(catalog_id varchar_pattern_ops)", catalog_id_index)
            self.assertIn("(ncessch varchar_pattern_ops)", ncessch_index)
