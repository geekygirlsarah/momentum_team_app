import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from django_test_shards import (
    allocate_tests,
    load_duration_estimates,
    verify_test_coverage,
    write_labels_file,
)


class AllocateTestsTests(unittest.TestCase):
    def test_allocation_is_complete_deterministic_and_duration_balanced(self):
        test_durations = {
            "a.Test.test_slow_one": 127.5,
            "b.Test.test_slow_two": 126.9,
            **{f"normal.Test.test_{index:03}": 1.0 for index in range(260)},
        }

        shards = allocate_tests(test_durations, 4)

        self.assertEqual(shards, allocate_tests(test_durations, 4))
        self.assertEqual(
            sorted(test_id for shard in shards for test_id in shard),
            sorted(test_durations),
        )
        slow_test_shards = {
            next(index for index, shard in enumerate(shards) if test_id in shard)
            for test_id in ("a.Test.test_slow_one", "b.Test.test_slow_two")
        }
        self.assertEqual(len(slow_test_shards), 2)
        shard_durations = [
            sum(test_durations[test_id] for test_id in shard) for shard in shards
        ]
        self.assertLessEqual(max(shard_durations) - min(shard_durations), 1.0)

    def test_rejects_invalid_shard_counts(self):
        with self.assertRaises(ValueError):
            allocate_tests({"a.Test.test_one": 1}, 0)
        with self.assertRaises(ValueError):
            allocate_tests({"a.Test.test_one": 1}, 2)
        with self.assertRaises(ValueError):
            allocate_tests({"a.Test.test_one": 0}, 1)


class LoadDurationEstimatesTests(unittest.TestCase):
    def test_loads_overrides_and_defaults_unlisted_tests_to_one_second(self):
        with TemporaryDirectory() as directory:
            durations_file = Path(directory) / "durations.json"
            durations_file.write_text('{"a.Test.test_slow": 12.5}', encoding="utf-8")

            durations = load_duration_estimates(
                ["a.Test.test_slow", "b.Test.test_unlisted"], durations_file
            )

        self.assertEqual(
            durations,
            {"a.Test.test_slow": 12.5, "b.Test.test_unlisted": 1.0},
        )

    def test_rejects_invalid_duration_overrides(self):
        with TemporaryDirectory() as directory:
            durations_file = Path(directory) / "durations.json"
            durations_file.write_text('{"a.Test.test_one": 0}', encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "positive finite number"):
                load_duration_estimates(["a.Test.test_one"], durations_file)


class VerifyTestCoverageTests(unittest.TestCase):
    def test_accepts_exact_coverage(self):
        verify_test_coverage(
            ["a.Test.test_one", "b.Test.test_two"],
            ["b.Test.test_two", "a.Test.test_one"],
        )

    def test_rejects_missing_tests(self):
        with self.assertRaisesRegex(RuntimeError, "missing 1 tests"):
            verify_test_coverage(
                ["a.Test.test_one", "b.Test.test_two"], ["a.Test.test_one"]
            )

    def test_rejects_duplicate_tests(self):
        with self.assertRaisesRegex(RuntimeError, "unexpected/duplicate 1 tests"):
            verify_test_coverage(
                ["a.Test.test_one"], ["a.Test.test_one", "a.Test.test_one"]
            )


class WriteLabelsFileTests(unittest.TestCase):
    def test_writes_one_label_per_line(self):
        with TemporaryDirectory() as directory:
            labels_file = Path(directory) / "labels.txt"

            write_labels_file(["a.tests", "b.tests"], labels_file)

            self.assertEqual(
                labels_file.read_text(encoding="utf-8"), "a.tests\nb.tests\n"
            )

    def test_rejects_empty_labels(self):
        with TemporaryDirectory() as directory:
            labels_file = Path(directory) / "labels.txt"

            with self.assertRaisesRegex(ValueError, "empty test-label selection"):
                write_labels_file([], labels_file)

            self.assertFalse(labels_file.exists())


if __name__ == "__main__":
    unittest.main()
