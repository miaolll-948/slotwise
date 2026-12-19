import time
import unittest

from slotwise import SlotwiseError, solve


class ExtremeCalendar(unittest.TestCase):
    def test_weekly_near_year_9999_does_not_overflow(self):
        result = solve({
            "window": {"start": "9999-12-25T00:00:00Z",
                       "end": "9999-12-31T00:00:00Z"},
            "duration_minutes": 60,
            "participants": [{
                "name": "A", "tz": "UTC",
                "weekly": [{"weekday": "MO", "start": "09:00",
                            "end": "10:00"}],
            }],
        })
        self.assertTrue(result["slots"])

    def test_weekly_near_year_1_does_not_overflow(self):
        result = solve({
            "window": {"start": "0001-01-01T00:00:00Z",
                       "end": "0001-01-08T00:00:00Z"},
            "duration_minutes": 60,
            "participants": [{
                "name": "A", "tz": "Pacific/Kiritimati",
                "weekly": [{"weekday": "MO", "start": "09:00",
                            "end": "10:00"}],
            }],
        })
        self.assertTrue(result["slots"])

    def test_buffer_at_calendar_edge_clamps(self):
        result = solve({
            "window": {"start": "9999-12-25T00:00:00Z",
                       "end": "9999-12-31T00:00:00Z"},
            "duration_minutes": 60,
            "buffer_minutes": 1440,
            "participants": [{
                "name": "A", "tz": "UTC",
                "busy": [{"start": "9999-12-30T00:00",
                          "end": "9999-12-30T12:00"}],
            }],
        })
        self.assertTrue(result["slots"])


class Scale(unittest.TestCase):
    def test_fifty_people_a_year_of_weekly_rules(self):
        people = []
        for i in range(50):
            people.append({
                "name": f"P{i}",
                "tz": "America/New_York" if i % 2 else "Asia/Shanghai",
                "weekly": [
                    {"weekday": day, "start": "09:00", "end": "17:00"}
                    for day in ("MO", "TU", "WE", "TH", "FR")
                ],
            })
        request = {
            "window": {"start": "2026-01-01T00:00:00Z",
                       "end": "2027-01-01T00:00:00Z"},
            "duration_minutes": 60,
            "max_results": 5,
            "participants": people,
        }
        started = time.monotonic()
        result = solve(request)
        elapsed = time.monotonic() - started
        self.assertTrue(result["slots"])
        self.assertLess(elapsed, 10.0)

    def test_expansion_bomb_refused_quickly(self):
        # 50 people x 50 weekly rules x a year would expand past the
        # interval cap; it must be refused, not computed.
        people = []
        for i in range(50):
            people.append({
                "name": f"P{i}", "tz": "UTC",
                "weekly": [
                    {"weekday": day, "start": f"{hour:02d}:00",
                     "end": f"{hour:02d}:30"}
                    for day in ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
                    for hour in range(7)
                ][:50],
            })
        request = {
            "window": {"start": "2026-01-01T00:00:00Z",
                       "end": "2027-01-01T00:00:00Z"},
            "duration_minutes": 60,
            "participants": people,
        }
        started = time.monotonic()
        with self.assertRaises(SlotwiseError):
            solve(request)
        self.assertLess(time.monotonic() - started, 10.0)


if __name__ == "__main__":
    unittest.main()
