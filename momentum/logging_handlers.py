import logging
import os
import threading
import time
from collections import OrderedDict

from django.conf import settings
from django.core import mail


class ApplicationErrorEmailHandler(logging.Handler):
    """Email diagnostic locations without exposing log or exception contents."""

    def __init__(self):
        super().__init__()
        self._recent = OrderedDict()
        self._sending = threading.local()

    def emit(self, record):
        if (
            settings.DEBUG
            or not settings.ADMINS
            or getattr(self._sending, "active", False)
        ):
            return

        exception_type = record.exc_info[0].__name__ if record.exc_info else None
        location = (record.name, record.pathname, record.lineno, exception_type)
        now = time.monotonic()
        if location in self._recent and now - self._recent[location] < 300:
            return

        filename = os.path.basename(record.pathname)
        subject = f"Application error: {filename}:{record.lineno}"
        body = (
            f"An error was logged at {filename}:{record.lineno} "
            f"in {record.funcName or '<unknown>'}.\n"
            f"Exception type: {exception_type or 'not recorded'}.\n\n"
            "Consult the server logs for details."
        )
        self._sending.active = True
        try:
            mail.mail_admins(subject, body, fail_silently=False)
        except Exception as exc:
            logging.getLogger(__name__).error(
                "Application error alert delivery failed (%s).", type(exc).__name__
            )
        else:
            self._recent[location] = now
            self._recent.move_to_end(location)
            if len(self._recent) > 1024:
                self._recent.popitem(last=False)
        finally:
            self._sending.active = False
