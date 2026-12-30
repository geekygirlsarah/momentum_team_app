import re
from unittest import mock

from django.core import mail
from django.core.mail import EmailMessage
from django.core.mail.backends.locmem import EmailBackend as LocmemBackend
from django.test import SimpleTestCase

from programs.utils.email_async import (
    _dispatch_worker,
    send_messages_in_background,
)


class EmailAsyncTests(SimpleTestCase):
    def setUp(self):
        mail.outbox = []

    def test_background_dispatch_completes_in_thread(self):
        backend = LocmemBackend()
        messages = [
            EmailMessage("Subj 1", "Body 1", "from@example.com", ["to1@example.com"]),
            EmailMessage("Subj 2", "Body 2", "from@example.com", ["to2@example.com"]),
        ]

        completed_results = []

        def on_complete(sent_count, err):
            completed_results.append((sent_count, err))

        future = send_messages_in_background(
            messages, connection=backend, on_complete=on_complete, sync=False
        )
        sent = future.result(timeout=5)

        self.assertEqual(sent, 2)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(len(completed_results), 1)
        self.assertEqual(completed_results[0], (2, None))

    def test_background_dispatch_handles_exceptions_gracefully(self):
        mock_backend = mock.MagicMock()
        mock_backend.send_messages.side_effect = RuntimeError("SMTP connection dropped")

        messages = [
            EmailMessage("Subj", "Body", "from@example.com", ["to@example.com"])
        ]

        completed_results = []

        def on_complete(sent_count, err):
            completed_results.append((sent_count, err))

        future = send_messages_in_background(
            messages, connection=mock_backend, on_complete=on_complete, sync=False
        )
        sent = future.result(timeout=5)

        self.assertEqual(sent, 0)
        self.assertEqual(len(completed_results), 1)
        sent_res, err_res = completed_results[0]
        self.assertEqual(sent_res, 0)
        self.assertIsInstance(err_res, RuntimeError)

    def test_empty_messages_list(self):
        future = send_messages_in_background([])
        sent = future.result(timeout=5)
        self.assertEqual(sent, 0)

    @mock.patch("programs.utils.email_async.close_old_connections")
    def test_db_connections_closed_before_and_after_send(self, mock_close):
        backend = LocmemBackend()
        messages = [
            EmailMessage("Subj", "Body", "from@example.com", ["to@example.com"])
        ]

        _dispatch_worker(messages, connection=backend)
        # Verify close_old_connections was called at least twice (at start and in finally)
        self.assertGreaterEqual(mock_close.call_count, 2)

    @mock.patch("programs.utils.email_async.close_old_connections")
    def test_sync_dispatch_does_not_close_database_connections(self, mock_close):
        backend = LocmemBackend()
        messages = [
            EmailMessage("Subj", "Body", "from@example.com", ["to@example.com"])
        ]

        future = send_messages_in_background(messages, connection=backend, sync=True)

        sent = future.result(timeout=5)
        self.assertEqual(sent, 1)
        self.assertEqual(len(mail.outbox), 1)
        mock_close.assert_not_called()

    def test_callback_exception_does_not_crash_worker(self):
        backend = LocmemBackend()
        messages = [
            EmailMessage("Subj", "Body", "from@example.com", ["to@example.com"])
        ]

        def broken_callback(sent_count, err):
            raise ValueError("Error in callback")

        sent = _dispatch_worker(
            messages, connection=backend, on_complete=broken_callback
        )
        self.assertEqual(sent, 1)

    def test_dispatch_logs_correlated_counts_without_message_contents(self):
        message = EmailMessage(
            "Private subject", "Private body", "from@example.test", ["to@example.test"]
        )
        message._momentum_organization_id = 42
        with (
            self.assertLogs("programs.utils.email_async", level="INFO") as logs,
            mock.patch("organizations.sending_domains.require_approved_message_sender"),
        ):
            sent = _dispatch_worker(
                [message], connection=LocmemBackend(), manage_connections=False
            )
        self.assertEqual(sent, 1)
        output = "\n".join(logs.output)
        self.assertIn("outcome=started", output)
        self.assertIn("outcome=backend_accepted", output)
        self.assertIn("organization_ids=42", output)
        traces = re.findall(r"run_id=([0-9a-f]{32})", output)
        self.assertEqual(len(traces), 2)
        self.assertEqual(traces[0], traces[1])
        for secret in ("Private subject", "Private body", "to@example.test"):
            self.assertNotIn(secret, output)

    def test_partial_dispatch_is_not_reported_as_success(self):
        backend = mock.MagicMock()
        backend.send_messages.return_value = 0
        message = EmailMessage("Subj", "Body", "from@example.com", ["to@example.com"])
        with self.assertLogs("programs.utils.email_async", level="INFO") as logs:
            sent = _dispatch_worker(
                [message], connection=backend, manage_connections=False
            )
        self.assertEqual(sent, 0)
        self.assertIn("outcome=partial_or_unknown", "\n".join(logs.output))

    def test_delivery_exception_is_reported_as_unknown_without_exception_text(self):
        backend = mock.MagicMock()
        backend.send_messages.side_effect = RuntimeError("private recipient detail")
        message = EmailMessage("Subj", "Body", "from@example.com", ["to@example.com"])
        with self.assertLogs("programs.utils.email_async", level="INFO") as logs:
            sent = _dispatch_worker(
                [message], connection=backend, manage_connections=False
            )
        self.assertEqual(sent, 0)
        output = "\n".join(logs.output)
        self.assertIn("outcome=delivery_unknown", output)
        self.assertIn("error=RuntimeError", output)
        self.assertNotIn("private recipient detail", output)
