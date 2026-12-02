"""Discover, balance, and write Django tests as duration-aware shards."""

import argparse
import json
import math
import os
import sys
from collections import Counter
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]


def iter_test_ids(suite):
    """Yield IDs from a Django/unittest suite, including nested suites."""
    for item in suite:
        if callable(getattr(item, "id", None)):
            yield item.id()
        else:
            yield from iter_test_ids(item)


def allocate_tests(test_durations, shard_count):
    """Greedily assign the longest estimated tests to the lightest shard."""
    if shard_count < 1:
        raise ValueError("shard_count must be at least 1")
    if len(test_durations) < shard_count:
        raise ValueError("shard_count cannot exceed the number of tests")
    if any(
        not math.isfinite(duration) or duration <= 0
        for duration in test_durations.values()
    ):
        raise ValueError("each test duration must be a positive finite number")

    shards = [[] for _ in range(shard_count)]
    shard_durations = [0.0] * shard_count
    ordered_tests = sorted(test_durations.items(), key=lambda item: (-item[1], item[0]))
    for test_id, duration in ordered_tests:
        shard_index = min(
            range(shard_count), key=lambda index: (shard_durations[index], index)
        )
        shards[shard_index].append(test_id)
        shard_durations[shard_index] += duration
    return [sorted(test_ids) for test_ids in shards]


def load_duration_estimates(test_ids, durations_file):
    """Load prior timings, using one second for tests without an estimate."""
    estimates = json.loads(Path(durations_file).read_text(encoding="utf-8"))
    if not isinstance(estimates, dict):
        raise ValueError("duration estimates must be a JSON object")

    known_test_ids = set(test_ids)
    stale_test_ids = sorted(set(estimates) - known_test_ids)
    if stale_test_ids:
        print(
            "Ignoring duration estimates for undiscovered tests: "
            + ", ".join(stale_test_ids[:5]),
            file=sys.stderr,
        )

    durations = {}
    for test_id in test_ids:
        estimate = estimates.get(test_id, 1.0)
        if isinstance(estimate, bool) or not isinstance(estimate, (int, float)):
            raise ValueError(f"duration estimate for {test_id} must be a number")
        if not math.isfinite(estimate) or estimate <= 0:
            raise ValueError(
                f"duration estimate for {test_id} must be a positive finite number"
            )
        durations[test_id] = float(estimate)
    return durations


def verify_test_coverage(expected_ids, actual_ids):
    """Raise when shard label discovery omits or duplicates any discovered test."""
    expected = Counter(expected_ids)
    actual = Counter(actual_ids)
    if expected == actual:
        return

    missing = list((expected - actual).elements())
    unexpected = list((actual - expected).elements())
    details = []
    if missing:
        details.append(f"missing {len(missing)} tests, including {missing[:5]}")
    if unexpected:
        details.append(
            f"unexpected/duplicate {len(unexpected)} tests, including {unexpected[:5]}"
        )
    raise RuntimeError(
        "Shard selections do not match full discovery: " + "; ".join(details)
    )


def write_labels_file(labels, labels_file):
    """Write a non-empty set of verified test labels, one per line."""
    if not labels:
        raise ValueError("Cannot write an empty test-label selection")
    Path(labels_file).write_text(
        "".join(f"{label}\n" for label in labels), encoding="utf-8"
    )


def discover_suite_ids(runner, labels=None):
    return list(iter_test_ids(runner.build_suite(labels or [])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shards", type=int, required=True)
    parser.add_argument("--shard-index", type=int, required=True)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate discovery and print this shard without running its tests",
    )
    parser.add_argument(
        "--labels-file",
        type=Path,
        help="write this shard's verified test IDs to a file",
    )
    parser.add_argument(
        "--durations-file",
        type=Path,
        default=BASE_DIR / ".github" / "scripts" / "django_test_durations.json",
        help="JSON object mapping test IDs to prior runtimes in seconds",
    )
    args = parser.parse_args()
    if args.shards < 1 or not 0 <= args.shard_index < args.shards:
        parser.error("require --shards >= 1 and 0 <= --shard-index < --shards")
    if not args.dry_run and args.labels_file is None:
        parser.error("--labels-file is required unless --dry-run is used")

    sys.path.insert(0, str(BASE_DIR))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "GoSAdminPortal.settings")
    sys.argv.append("test")
    import django

    django.setup()

    from django.conf import settings
    from django.test.utils import get_runner

    runner_class = get_runner(settings)
    runner = runner_class(verbosity=0, interactive=False, parallel=0)
    all_test_ids = discover_suite_ids(runner)
    if not all_test_ids:
        raise RuntimeError("Django test discovery returned no tests")

    test_durations = load_duration_estimates(all_test_ids, args.durations_file)
    test_shards = allocate_tests(test_durations, args.shards)

    selected_test_ids = []
    for test_ids in test_shards:
        selected_test_ids.extend(discover_suite_ids(runner, test_ids))
    verify_test_coverage(all_test_ids, selected_test_ids)

    labels = test_shards[args.shard_index]
    estimated_shard_durations = [
        sum(test_durations[test_id] for test_id in test_ids) for test_ids in test_shards
    ]
    print(
        "Estimated shard runtimes: "
        + ", ".join(
            f"{index}: {duration:.1f}s"
            for index, duration in enumerate(estimated_shard_durations)
        ),
        flush=True,
    )
    print(
        f"Shard {args.shard_index + 1}/{args.shards}: {len(labels)} tests "
        f"(all {len(all_test_ids)} discovered tests "
        "verified exactly once).",
        flush=True,
    )
    if args.dry_run:
        print("Test IDs:")
        print("\n".join(labels))
        return

    write_labels_file(labels, args.labels_file)
    print(f"Wrote {len(labels)} verified test labels to {args.labels_file}.")


if __name__ == "__main__":
    main()
