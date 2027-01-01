"""Re-encrypt all encrypted model fields after a cryptographic key rotation.

Covers every ``EncryptedTextField`` / ``EncryptedCharField`` and
``EncryptedFileField`` in the project (currently Student medical fields and
``TaxForm.file``).

Key inputs:
  * Old decryptors (any of these may match existing ciphertext):
      - ``--old-file-key`` / ``OLD_FILE_ENCRYPTION_KEY``: a rotated-away
        ``FILE_ENCRYPTION_KEY``.
      - the currently-configured ``FILE_ENCRYPTION_KEY``.
  * Target encryptor (defaults to the current ``FILE_ENCRYPTION_KEY``):
      - ``--new-file-key`` / ``NEW_FILE_ENCRYPTION_KEY``: pre-encrypt data with
        a key before it becomes the configured value.

Values that no supplied key can decrypt are reported and left unchanged.
"""

import os
from collections import Counter
from contextlib import suppress

from cryptography.fernet import Fernet, InvalidToken
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from programs.models import (
    EncryptedCharField,
    EncryptedFileField,
    EncryptedTextField,
    get_fernet,
)


def _try_decrypt(ciphertext, fernet):
    """Decrypt *ciphertext* (str or bytes) or return None."""
    try:
        if isinstance(ciphertext, bytes):
            return fernet.decrypt(ciphertext)
        return fernet.decrypt(ciphertext.encode()).decode()
    except (
        InvalidToken,
        ValueError,
        UnicodeEncodeError,
        UnicodeDecodeError,
    ):
        return None


class Command(BaseCommand):
    help = (
        "Re-encrypt every encrypted model field with the current "
        "FILE_ENCRYPTION_KEY (see module docstring). "
        "Run with --dry-run first to preview what would change."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--old-file-key",
            dest="old_file_key",
            default=None,
            help="A rotated-away FILE_ENCRYPTION_KEY that can decrypt existing "
            "data. May also be set via the OLD_FILE_ENCRYPTION_KEY env var.",
        )
        parser.add_argument(
            "--new-file-key",
            dest="new_file_key",
            default=None,
            help="Fernet key to re-encrypt data with, overriding the currently "
            "configured FILE_ENCRYPTION_KEY (useful to pre-encrypt before "
            "deploying a key rotation). May also be set via the "
            "NEW_FILE_ENCRYPTION_KEY env var.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would change without writing anything.",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]

        new_key_value = options["new_file_key"] or os.environ.get(
            "NEW_FILE_ENCRYPTION_KEY"
        )
        old_file_key_value = options["old_file_key"] or os.environ.get(
            "OLD_FILE_ENCRYPTION_KEY"
        )
        try:
            current_fernet = get_fernet()
        except RuntimeError as exc:
            current_fernet = None
            self.stdout.write(self.style.WARNING(str(exc)))

        if new_key_value:
            target_fernet = self._fernet_from_value(
                new_key_value,
                "--new-file-key / NEW_FILE_ENCRYPTION_KEY",
            )
        elif current_fernet is not None:
            target_fernet = current_fernet
        else:
            raise CommandError(
                "No key to re-encrypt with. Set FILE_ENCRYPTION_KEY or pass "
                "--new-file-key / NEW_FILE_ENCRYPTION_KEY."
            )

        # Ordered candidates. The first one that decrypts a value wins.
        decryptors = [("current key", target_fernet)]
        if current_fernet is not None:
            decryptors.append(("current settings key", current_fernet))
        if old_file_key_value:
            decryptors.append(
                (
                    "old file key (CLI/env)",
                    self._fernet_from_value(
                        old_file_key_value,
                        "--old-file-key / OLD_FILE_ENCRYPTION_KEY",
                    ),
                )
            )
        self.updated = 0
        self.skipped = 0
        self.failed = 0
        self.sources = Counter()

        for model, fields in self._iter_encrypted_models():
            text_fields = [f for kind, f in fields if kind == "text"]
            file_fields = [f for kind, f in fields if kind == "file"]
            if text_fields:
                self._reencrypt_text_fields(
                    model,
                    text_fields,
                    target_fernet,
                    decryptors,
                    dry_run,
                )
            if file_fields:
                self._reencrypt_file_fields(
                    model, file_fields, target_fernet, decryptors, dry_run
                )

        self._print_summary()

    # ------------------------------------------------------------------
    # Key parsing / model discovery
    # ------------------------------------------------------------------

    @staticmethod
    def _fernet_from_value(value, label):
        try:
            return Fernet(value.encode() if isinstance(value, str) else value)
        except (ValueError, TypeError) as exc:
            raise CommandError(f"Invalid Fernet key for {label}: {exc}")

    @staticmethod
    def _iter_encrypted_models():
        """Yield ``(model, [(kind, field), ...])`` for every model that has
        encrypted fields, so future encrypted columns are covered automatically."""
        from django.apps import apps

        for model in apps.get_models():
            fields = []
            for field in model._meta.get_fields(include_parents=True):
                if isinstance(field, (EncryptedTextField, EncryptedCharField)):
                    fields.append(("text", field))
                elif isinstance(field, EncryptedFileField):
                    fields.append(("file", field))
            if fields:
                yield model, fields

    # ------------------------------------------------------------------
    # Text fields (EncryptedTextField / EncryptedCharField)
    # ------------------------------------------------------------------

    def _reencrypt_text_fields(self, model, fields, target_fernet, decryptors, dry_run):
        qn = connection.ops.quote_name
        pk_column = model._meta.pk.column
        pk_col = qn(pk_column)
        columns = ", ".join(qn(f.column) for f in fields)
        table = qn(model._meta.db_table)
        # Identifiers come strictly from model metadata and are safely quoted.
        sql = " ".join(["SELECT", f"{pk_col}, {columns}", "FROM", table])
        with connection.cursor() as cursor:
            cursor.execute(sql)
            rows = cursor.fetchall()
        self.stdout.write(
            self.style.NOTICE(
                f"Scanning {len(rows)} {model._meta.verbose_name_plural} row(s)..."
            )
        )

        for row in rows:
            pk, *values = row
            for field, raw in zip(fields, values):
                if raw is None or raw == "":
                    continue
                if _try_decrypt(raw, target_fernet) is not None:
                    self.skipped += 1
                    continue

                plaintext = None
                source = None
                for label, fernet in decryptors:
                    plaintext = _try_decrypt(raw, fernet)
                    if plaintext is not None:
                        source = label
                        break

                if plaintext is None:
                    self.failed += 1
                    self.stdout.write(
                        self.style.ERROR(
                            f"Could not decrypt {model.__name__}#{pk} "
                            f"field {field.name}"
                        )
                    )
                    continue

                if dry_run:
                    self.stdout.write(
                        self.style.WARNING(
                            f"[DRY-RUN] Would re-encrypt {model.__name__}#{pk} "
                            f"field {field.name}"
                        )
                    )
                    continue

                self._write_text_field(
                    model, pk_column, pk, field, plaintext, target_fernet
                )
                self.sources[source] += 1
                self.updated += 1

    @staticmethod
    def _write_text_field(model, pk_col, pk, field, plaintext, target_fernet):
        cipher = target_fernet.encrypt(plaintext.encode()).decode()
        qn = connection.ops.quote_name
        table = qn(model._meta.db_table)
        field_col = qn(field.column)
        pk_col_quoted = qn(pk_col)
        # Identifiers come strictly from model metadata; values are parameterized via prepared query parameters.
        sql = " ".join(
            [
                "UPDATE",
                table,
                "SET",
                f"{field_col} = %s",
                "WHERE",
                f"{pk_col_quoted} = %s",
            ]
        )
        with connection.cursor() as cursor:
            cursor.execute(sql, [cipher, pk])

    # ------------------------------------------------------------------
    # File fields (EncryptedFileField)
    # ------------------------------------------------------------------

    def _reencrypt_file_fields(self, model, fields, target_fernet, decryptors, dry_run):
        for instance in model.objects.all().iterator():
            for field in fields:
                name = getattr(getattr(instance, field.name), "name", None) or ""
                if not name:
                    continue
                try:
                    with default_storage.open(name, "rb") as fh:
                        raw = fh.read()
                except Exception as exc:  # noqa: BLE001 - report-before-continue
                    self.failed += 1
                    self.stdout.write(
                        self.style.ERROR(f"Could not read file '{name}': {exc}")
                    )
                    continue

                if _try_decrypt(raw, target_fernet) is not None:
                    self.skipped += 1
                    continue

                plaintext = None
                source = None
                for label, fernet in decryptors:
                    plaintext = _try_decrypt(raw, fernet)
                    if plaintext is not None:
                        source = label
                        break

                if plaintext is None:
                    self.failed += 1
                    self.stdout.write(
                        self.style.ERROR(f"Could not decrypt file '{name}'")
                    )
                    continue

                if dry_run:
                    self.stdout.write(
                        self.style.WARNING(f"[DRY-RUN] Would re-encrypt file '{name}'")
                    )
                    continue

                try:
                    self._rewrite_file(name, raw, plaintext, target_fernet)
                except Exception as exc:  # noqa: BLE001
                    self.failed += 1
                    self.stdout.write(
                        self.style.ERROR(f"Failed to re-encrypt file '{name}': {exc}")
                    )
                    continue
                self.sources[source] += 1
                self.updated += 1

    @staticmethod
    def _rewrite_file(name, original_raw, plaintext, target_fernet):
        encrypted = target_fernet.encrypt(plaintext)
        try:
            with default_storage.open(name, "wb") as fh:
                fh.write(encrypted)
        except Exception:  # noqa: BLE001 - keep scanning other files
            # Restore the original ciphertext so a failed rewrite is not data loss.
            with suppress(Exception):
                with default_storage.open(name, "wb") as fh:
                    fh.write(original_raw)
            raise

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------

    def _print_summary(self):
        summary = (
            f"Done. Updated: {self.updated}, "
            f"Skipped (already current): {self.skipped}, "
            f"Failed (unrecoverable): {self.failed}"
        )
        if self.sources:
            parts = ", ".join(
                f"{label}: {count}" for label, count in self.sources.most_common()
            )
            summary += f". Recovered via: {parts}"
        self.stdout.write(self.style.SUCCESS(summary))
