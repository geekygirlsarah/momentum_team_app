import json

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
