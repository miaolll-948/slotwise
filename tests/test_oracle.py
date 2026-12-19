"""Cross-checks: the interval solver against a brute-force oracle,
and a seeded fuzzer proving hostile input never crashes the solver.

The oracle knows nothing about interval algebra. It walks every
candidate start minute by minute and asks, for each participant,
"are you busy at any minute of this slot?" The two implementations
must agree exactly, on every seeded case, forever.
"""

import copy
import random
import unittest
from datetime import datetime, timedelta, timezone

from slotwise import SlotwiseError, solve
from slotwise.timeparse import format_instant

UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def brute_force(window_start, window_end, duration, granularity,
                buffer_minutes, busy_per_person, max_results):
    """Minute-grid oracle with the same declared semantics."""
    step = timedelta(minutes=granularity)
    # First candidate: smallest epoch-aligned start >= window start.
    offset = (window_start - EPOCH).total_seconds()
    first = EPOCH + timedelta(
        seconds=-(-int(offset) // (granularity * 60)) * granularity * 60
    )
    slots = []
    cursor = first
    needed = timedelta(minutes=duration)
    buffer_delta = timedelta(minutes=buffer_minutes)
    while cursor + needed <= window_end and len(slots) < max_results:
        blocked = False
        for busy in busy_per_person:
            for lo, hi in busy:
                if lo - buffer_delta < cursor + needed and \
                        cursor < hi + buffer_delta:
                    blocked = True
        if not blocked:
            slots.append(cursor)
            # Non-overlapping alternatives, like the real solver.
            nxt = cursor + needed
            offset = (nxt - EPOCH).total_seconds()
            cursor = EPOCH + timedelta(
                seconds=-(-int(offset) // (granularity * 60))
                * granularity * 60
            )
        else:
            cursor += step
    return slots


class OracleAgreement(unittest.TestCase):
    def test_seeded_random_cases_match_oracle(self):
        rng = random.Random(20261219)
        for case in range(300):
            day = datetime(2026, 12, 21, tzinfo=UTC) + timedelta(
                days=rng.randrange(0, 60)
            )
            window_start = day + timedelta(minutes=rng.choice([0, 7, 30]))
            window_end = window_start + timedelta(
                hours=rng.choice([6, 12, 24, 48])
            )
            duration = rng.choice([15, 30, 45, 60, 90])
            granularity = rng.choice([5, 15, 30])
            buffer_minutes = rng.choice([0, 0, 10, 30])
            max_results = rng.choice([1, 3, 5])
            people = []
            busy_per_person = []
            for index in range(rng.randrange(1, 5)):
                busy = []
                raw = []
                for _ in range(rng.randrange(0, 6)):
                    start = window_start + timedelta(
                        minutes=rng.randrange(-120, 24 * 60)
                    )
                    end = start + timedelta(
                        minutes=rng.choice([15, 30, 60, 180, 600])
                    )
                    busy.append((start, end))
                    raw.append({"start": format_instant(start),
                                "end": format_instant(end)})
                busy_per_person.append(busy)
                people.append({"name": f"P{index}", "tz": "UTC",
                               "busy": raw})
            request = {
                "window": {"start": format_instant(window_start),
                           "end": format_instant(window_end)},
                "duration_minutes": duration,
                "granularity_minutes": granularity,
                "buffer_minutes": buffer_minutes,
                "max_results": max_results,
                "participants": people,
            }
            expected = [
                format_instant(moment)
                for moment in brute_force(
                    window_start, window_end, duration, granularity,
                    buffer_minutes, busy_per_person, max_results,
                )
            ]
            got = [slot["start"] for slot in solve(request)["slots"]]
            self.assertEqual(got, expected, f"case {case}: {request}")


HOSTILE_VALUES = [
    None, True, False, 0, -1, 10 ** 30, 1.5, float("nan"), "", " ",
    "x" * 10000, [], [[]], {}, {"a": 1}, "2026-13-45T99:99:99Z",
    "../../etc/passwd", "\x00\x01", "MO", "reject", "UTC",
    "2026-03-08T02:30", "9999-12-31T23:59:59Z", "0001-01-01T00:00:00Z",
]


def mutate(rng, value, depth=0):
    value = copy.deepcopy(value)
    if depth > 4:
        return rng.choice(HOSTILE_VALUES)
    if isinstance(value, dict) and value:
        key = rng.choice(list(value))
        action = rng.random()
        if action < 0.5:
            value[key] = mutate(rng, value[key], depth + 1)
        elif action < 0.7:
            value[key] = rng.choice(HOSTILE_VALUES)
        elif action < 0.85:
            del value[key]
        else:
            value["surprise"] = rng.choice(HOSTILE_VALUES)
        return value
    if isinstance(value, list) and value:
        index = rng.randrange(len(value))
        value[index] = mutate(rng, value[index], depth + 1)
        return value
    return rng.choice(HOSTILE_VALUES)


class HostileFuzz(unittest.TestCase):
    def test_mutated_requests_never_crash(self):
        base = {
            "window": {"start": "2026-12-21T00:00:00Z",
                       "end": "2026-12-22T00:00:00Z"},
            "duration_minutes": 60,
            "participants": [
                {"name": "Ana", "tz": "America/New_York",
                 "busy": [{"start": "2026-12-21T09:00",
                           "end": "2026-12-21T12:00"}],
                 "weekly": [{"weekday": "MO", "start": "13:00",
                             "end": "14:00"}]},
            ],
        }
        rng = random.Random(424242)
        refused = solved = 0
        for _ in range(2000):
            request = mutate(rng, base)
            try:
                result = solve(request)
            except SlotwiseError:
                refused += 1
                continue
            # Any other exception type propagates and fails the test:
            # hostile input may be refused, but it may never crash us.
            self.assertIn("slots", result)
            solved += 1
        # The fuzzer must actually exercise both paths.
        self.assertGreater(refused, 500)
        self.assertGreater(solved, 0)


if __name__ == "__main__":
    unittest.main()
