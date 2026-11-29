import os
import runpy
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase


class DatabaseConfigurationTests(SimpleTestCase):
    def test_database_url_enables_health_checks_for_persistent_connections(self):
        with (
            patch.dict(
                os.environ,
                {
                    "DATABASE_URL": "postgres://localhost/example",
                    "CONN_MAX_AGE": "60",
                    "DEBUG": "True",
                },
            ),
            patch("sys.argv", ["manage.py", "runserver"]),
        ):
            settings_path = Path(__file__).resolve().parents[1] / "settings.py"
            config = runpy.run_path(str(settings_path))["DATABASES"]["default"]

        self.assertTrue(config["CONN_HEALTH_CHECKS"])
        self.assertEqual(config["CONN_MAX_AGE"], 60)
        self.assertNotIn("CONNECTION_HEALTH_CHECKS", config)
