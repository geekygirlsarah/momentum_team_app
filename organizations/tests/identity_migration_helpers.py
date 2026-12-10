from functools import wraps

from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor


def historical_identity_schema(test):
    """Run a legacy-collision test against the schema that permits such data."""

    @wraps(test)
    def run(self, *args, **kwargs):
        MigrationExecutor(connection).migrate(
            [("organizations", "0020_loginidentityclaim")]
        )
        try:
            with transaction.atomic():
                try:
                    return test(self, *args, **kwargs)
                finally:
                    transaction.set_rollback(True)
        finally:
            MigrationExecutor(connection).migrate(
                [("organizations", "0021_backfill_login_identity_claims")]
            )

    return run
