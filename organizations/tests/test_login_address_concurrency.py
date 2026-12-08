from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth import get_user_model
from django.db import (
    IntegrityError,
    OperationalError,
    close_old_connections,
    connection,
)
from django.test import TransactionTestCase

from organizations.login_address_reservation import reserve_login_address
from organizations.models import AccountOwnership, Organization, ScopedLoginAddress


class LoginAddressConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Race", slug="address-race"
        )
        self.owners = []
        for index in range(2):
            user = get_user_model().objects.create_user(
                username=f"address-race-{index}"
            )
            self.owners.append(
                AccountOwnership.objects.create(
                    user=user, organization=self.organization
                )
            )

    def test_competing_accounts_cannot_reserve_same_address(self):
        barrier = Barrier(2)

        def reserve(index):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                reserve_login_address(
                    self.owners[index],
                    kind="personal",
                    email="SAME@example.test" if index else "same@example.test",
                )
                return "reserved"
            except IntegrityError:
                return "duplicate"
            except OperationalError as exc:
                if connection.vendor != "sqlite" or "locked" not in str(exc).lower():
                    raise
                return "locked"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reserve, range(2)))
        self.assertEqual(results.count("reserved"), 1, results)
        self.assertEqual(ScopedLoginAddress.objects.count(), 1)
        if connection.vendor == "postgresql":
            self.assertEqual(results.count("duplicate"), 1, results)

    def test_competing_reservations_cannot_fill_same_slot(self):
        barrier = Barrier(2)

        def reserve(index):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                reserve_login_address(
                    self.owners[0], kind="personal", email=f"person{index}@example.test"
                )
                return "reserved"
            except IntegrityError:
                return "duplicate"
            except OperationalError as exc:
                if connection.vendor != "sqlite" or "locked" not in str(exc).lower():
                    raise
                return "locked"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(reserve, range(2)))
        self.assertEqual(results.count("reserved"), 1, results)
        self.assertEqual(ScopedLoginAddress.objects.count(), 1)
        if connection.vendor == "postgresql":
            self.assertEqual(results.count("duplicate"), 1, results)
