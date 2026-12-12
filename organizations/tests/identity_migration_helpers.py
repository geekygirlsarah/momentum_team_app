from functools import wraps

from django.db import DatabaseError, connection, transaction

_SQLITE_TRIGGERS = {
    "organizations_accountownership_claim_insert": "organizations_accountownership",
    "organizations_accountownership_claim_update": "organizations_accountownership",
    "organizations_accountownership_claim_delete": "organizations_accountownership",
    "organizations_accountownership_claim_repair": "organizations_accountownership",
    "organizations_scopedloginaddress_claim_insert": "organizations_scopedloginaddress",
    "organizations_scopedloginaddress_claim_update": "organizations_scopedloginaddress",
    "organizations_scopedloginaddress_claim_delete": "organizations_scopedloginaddress",
    "organizations_scopedloginaddress_claim_repair": "organizations_scopedloginaddress",
}
_POSTGRESQL_TRIGGERS = {
    "organizations_accountownership_sync_claim": "organizations_accountownership",
    "organizations_scopedloginaddress_sync_claim": "organizations_scopedloginaddress",
}


def _suspend_claim_sync_triggers():
    if connection.vendor == "sqlite":
        expected = _SQLITE_TRIGGERS
        with connection.cursor() as cursor:
            definitions = []
            for name in expected:
                cursor.execute(
                    "SELECT name, tbl_name, sql FROM sqlite_master "
                    "WHERE type = %s AND name = %s",
                    ("trigger", name),
                )
                definition = cursor.fetchone()
                if definition is not None:
                    definitions.append(definition)
    elif connection.vendor == "postgresql":
        expected = _POSTGRESQL_TRIGGERS
        with connection.cursor() as cursor:
            definitions = []
            for name, table in expected.items():
                cursor.execute(
                    "SELECT t.tgname, c.relname, pg_get_triggerdef(t.oid) "
                    "FROM pg_trigger t "
                    "JOIN pg_class c ON c.oid = t.tgrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE NOT t.tgisinternal AND n.nspname = current_schema() "
                    "AND t.tgname = %s AND c.relname = %s",
                    (name, table),
                )
                definition = cursor.fetchone()
                if definition is not None:
                    definitions.append(definition)
    else:
        raise RuntimeError("Identity collision tests require SQLite or PostgreSQL.")

    if {name: table for name, table, _ in definitions} != expected:
        raise RuntimeError("Expected login identity claim triggers are unavailable.")

    quote_name = connection.ops.quote_name
    dropped = []
    try:
        with connection.cursor() as cursor:
            for name, table, definition in definitions:
                if connection.vendor == "sqlite":
                    cursor.execute(f"DROP TRIGGER {quote_name(name)}")
                else:
                    cursor.execute(
                        f"DROP TRIGGER {quote_name(name)} ON {quote_name(table)}"
                    )
                dropped.append((name, table, definition))
    except DatabaseError:
        with connection.cursor() as cursor:
            for _, _, definition in dropped:
                cursor.execute(definition)
        raise
    return definitions


def legacy_identity_collisions(test):
    """Run a collision test without claim synchronization, retaining today's schema."""

    @wraps(test)
    def run(self, *args, **kwargs):
        trigger_definitions = _suspend_claim_sync_triggers()
        try:
            with transaction.atomic():
                try:
                    return test(self, *args, **kwargs)
                finally:
                    transaction.set_rollback(True)
        finally:
            with connection.cursor() as cursor:
                for _, _, definition in trigger_definitions:
                    cursor.execute(definition)

    return run
