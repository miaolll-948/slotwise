"""Regressions from the second hostile-review round.

Each test names the failure it pins: a traceback, a silently dropped
busy block, or an explanation that contradicted itself.
"""

import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

from slotwise import SlotwiseError, solve

ROOT = Path(__file__).resolve().parent.parent


def request(**overrides):
    req = {
        "window": {"start": "2026-12-21T00:00:00Z",
                   "end": "2026-12-22T00:00:00Z"},
        "duration_minutes": 60,
        "participants": [{"name": "Ana", "tz": "America/New_York"}],
    }
    req.update(overrides)
    return req


class HostileTypesAndText(unittest.TestCase):
    def test_weekday_must_be_a_string_not_unhashable(self):
        for bad in ([], {}, 1, None, True):
            req = request()
            req["participants"][0]["weekly"] = [
                {"weekday": bad, "start": "09:00", "end": "10:00"}]
            with self.assertRaises(SlotwiseError):
                solve(req)

    def test_unknown_field_with_lone_surrogate_is_encodable(self):
        req = request()
        req["\ud800"] = 1
        with self.assertRaises(SlotwiseError) as caught:
            solve(req)
        # Must survive an ASCII stderr, not raise UnicodeEncodeError.
        json.dumps(caught.exception.to_dict()).encode("ascii")

    def test_error_does_not_echo_unbounded_input(self):
        req = request()
        req["x" * 900_000] = 1
        with self.assertRaises(SlotwiseError) as caught:
            solve(req)
        self.assertLess(len(json.dumps(caught.exception.to_dict())), 1000)

    def test_trailing_newline_rejected_everywhere(self):
        req = request()
        req["window"]["start"] += "\n"
        with self.assertRaises(SlotwiseError):
            solve(req)
        req = request()
        req["participants"][0]["busy"] = [
            {"start": "2026-12-21T09:00\n", "end": "2026-12-21T10:00"}]
        with self.assertRaises(SlotwiseError):
            solve(req)
        req = request()
        req["participants"][0]["weekly"] = [
            {"weekday": "MO", "start": "09:00\n", "end": "10:00"}]
        with self.assertRaises(SlotwiseError):
            solve(req)
        req = request()
        req["participants"][0]["tz"] = "UTC\n"
        with self.assertRaises(SlotwiseError):
            solve(req)


class CalendarEdges(unittest.TestCase):
    def test_year_9999_alignment_overflow_is_an_answer(self):
        req = request(
            window={"start": "9999-12-31T20:00:00Z",
                    "end": "9999-12-31T23:59:59Z"},
            granularity_minutes=1440,
            participants=[{"name": "Solo", "tz": "UTC"}],
        )
        result = solve(req)
        self.assertEqual(result["slots"], [])
        self.assertIn("near_miss", result)

    def test_year_9999_exact_fit_still_solves(self):
        req = request(
            window={"start": "9999-12-31T22:00:00Z",
                    "end": "9999-12-31T23:00:00Z"},
            participants=[{"name": "Solo", "tz": "UTC"}],
        )
        self.assertEqual(solve(req)["slots"][0]["end"],
                         "9999-12-31T23:00:00Z")


class WeeklyGapHandling(unittest.TestCase):
    def gap_request(self, window, policy="reject"):
        # Sunday 2026-03-08: New York springs forward 02:00 -> 03:00.
        return request(
            window=window,
            gap_policy=policy,
            participants=[{
                "name": "Ana", "tz": "America/New_York",
                "weekly": [{"weekday": "SU", "start": "02:30",
                            "end": "03:30"}],
            }],
        )

    def test_weekly_gap_outside_window_is_clipped_not_an_error(self):
        # The gap occurrence is ~06:30-08:30Z on Mar 8; this window
        # starts the next day, within the old one-day slack.
        result = solve(self.gap_request(
            {"start": "2026-03-09T00:00:00Z",
             "end": "2026-03-09T12:00:00Z"}))
        self.assertTrue(result["slots"])

    def test_weekly_collapsed_by_shift_forward_is_refused(self):
        # 02:30-03:30 shifted forward collapses to 03:30-03:30.
        with self.assertRaises(SlotwiseError) as caught:
            solve(self.gap_request(
                {"start": "2026-03-08T00:00:00Z",
                 "end": "2026-03-09T00:00:00Z"},
                policy="shift_forward"))
        self.assertEqual(caught.exception.code, "invalid_interval")

    def test_weekly_shift_backward_through_solve(self):
        result = solve(self.gap_request(
            {"start": "2026-03-08T00:00:00Z",
             "end": "2026-03-08T12:00:00Z"},
            policy="shift_backward"))
        # Busy becomes 01:30 EST - 03:30 EDT = 06:30-07:30Z, so the
        # 05:00Z slot fits and 06:00Z does not.
        starts = [s["start"] for s in result["slots"]]
        self.assertIn("2026-03-08T05:00:00Z", starts)
        self.assertNotIn("2026-03-08T06:00:00Z", starts)


class AmbiguityThroughSolve(unittest.TestCase):
    def fold_request(self, policy):
        # Sunday 2026-11-01: 01:30 happens twice in New York.
        return request(
            window={"start": "2026-11-01T00:00:00Z",
                    "end": "2026-11-01T12:00:00Z"},
            ambiguity_policy=policy,
            participants=[{
                "name": "Ana", "tz": "America/New_York",
                "busy": [{"start": "2026-11-01T01:30",
                          "end": "2026-11-01T02:30"}],
            }],
        )

    def test_earlier_and_later_differ(self):
        earlier = solve(self.fold_request("earlier"))["slots"]
        later = solve(self.fold_request("later"))["slots"]
        # Earlier reading: busy 05:30-07:30Z. Later: 06:30-07:30Z.
        self.assertNotIn("2026-11-01T05:00:00Z",
                         [s["start"] for s in earlier])
        self.assertIn("2026-11-01T05:00:00Z",
                      [s["start"] for s in later])


class NearMissExplanation(unittest.TestCase):
    def test_alignment_shortfall_is_not_zero_missing(self):
        req = request(
            window={"start": "2026-12-21T14:07:00Z",
                    "end": "2026-12-21T15:07:00Z"},
            granularity_minutes=15,
            participants=[{"name": "Solo", "tz": "UTC"}],
        )
        near = solve(req)["near_miss"]
        self.assertEqual(near["longest_common_free_minutes"], 60)
        self.assertEqual(near["longest_aligned_free_minutes"], 52)
        self.assertEqual(near["missing_minutes"], 8)
        self.assertEqual(near["reason"], "granularity_alignment")


class LimitsAndExamples(unittest.TestCase):
    def test_busy_and_weekly_limits_refused(self):
        req = request()
        req["participants"][0]["busy"] = [
            {"start": "2026-12-21T09:00", "end": "2026-12-21T10:00"}
        ] * 5001
        with self.assertRaises(SlotwiseError):
            solve(req)
        req = request()
        req["participants"][0]["weekly"] = [
            {"weekday": "MO", "start": "09:00", "end": "10:00"}
        ] * 51
        with self.assertRaises(SlotwiseError):
            solve(req)

    def test_expansion_bomb_refused_before_resolving(self):
        req = request(
            window={"start": "2026-01-01T00:00:00Z",
                    "end": "2027-01-01T00:00:00Z"},
            participants=[
                {"name": f"P{i}", "tz": "UTC",
                 "weekly": [{"weekday": day, "start": "09:00",
                             "end": "10:00"}
                            for day in
                            ("MO", "TU", "WE", "TH", "FR", "SA", "SU")] * 7}
                for i in range(50)
            ],
        )
        started = time.monotonic()
        with self.assertRaises(SlotwiseError):
            solve(req)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_every_example_solves(self):
        for path in sorted((ROOT / "examples").glob("*.json")):
            with self.subTest(example=path.name):
                result = solve(json.loads(path.read_text()))
                self.assertIn("slots", result)

    def test_stdin_round_trip(self):
        payload = json.dumps(request(
            participants=[{"name": "Solo", "tz": "UTC"}]))
        proc = subprocess.run(
            [sys.executable, "-m", "slotwise", "find", "-"],
            input=payload, capture_output=True, text=True, cwd=ROOT,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["slots"])


if __name__ == "__main__":
    unittest.main()


class ReviewerRoundTwo(unittest.TestCase):
    def test_one_off_gap_and_fold_outside_window_are_clipped(self):
        for busy in (
            {"start": "2026-03-08T02:30", "end": "2026-03-08T03:30"},
            {"start": "2026-11-01T01:30", "end": "2026-11-01T02:30"},
        ):
            req = request()
            req["participants"][0]["busy"] = [busy]
            self.assertTrue(solve(req)["slots"])

    def test_weekly_buffer_reach_pulls_occurrence_into_window(self):
        # Weekly Mon 09:00-10:00 EST = 14:00-15:00Z; window starts
        # 15:30Z, buffer 60 reaches 16:00Z, so no 60-min slot at
        # 15:30 and the first slot is 16:00Z.
        req = request(
            window={"start": "2026-12-21T15:30:00Z",
                    "end": "2026-12-21T18:00:00Z"},
            buffer_minutes=60,
            participants=[{
                "name": "Ana", "tz": "America/New_York",
                "weekly": [{"weekday": "MO", "start": "09:00",
                            "end": "10:00"}],
            }],
        )
        self.assertEqual(solve(req)["slots"][0]["start"],
                         "2026-12-21T16:00:00Z")

    def test_weekly_collapse_narrow_window_not_silently_dropped(self):
        req = request(
            window={"start": "2026-03-08T07:00:00Z",
                    "end": "2026-03-08T07:30:00Z"},
            duration_minutes=30,
            gap_policy="shift_forward",
            participants=[{
                "name": "Ana", "tz": "America/New_York",
                "weekly": [{"weekday": "SU", "start": "02:30",
                            "end": "03:00"}],
            }],
        )
        with self.assertRaises(SlotwiseError):
            solve(req)

    def test_year_one_output_is_zero_padded(self):
        req = request(
            window={"start": "0001-01-01T00:00:00Z",
                    "end": "0001-01-01T02:00:00Z"},
            participants=[{"name": "Solo", "tz": "UTC"}],
        )
        self.assertEqual(solve(req)["slots"][0]["start"],
                         "0001-01-01T00:00:00Z")

    def test_blocking_minutes_exclude_buffer(self):
        req = request(
            window={"start": "2026-12-21T09:00:00Z",
                    "end": "2026-12-21T12:00:00Z"},
            duration_minutes=180,
            buffer_minutes=60,
            participants=[{
                "name": "Solo", "tz": "UTC",
                "busy": [{"start": "2026-12-21T10:00:00Z",
                          "end": "2026-12-21T11:00:00Z"}],
            }],
        )
        near = solve(req)["near_miss"]
        self.assertEqual(near["blocking"][0]["busy_minutes_in_window"], 60)

    def test_unreal_offsets_refused(self):
        for offset in ("-13:00", "-14:00", "-00:00"):
            req = request()
            req["window"]["start"] = f"2026-12-21T00:00:00{offset}"
            with self.assertRaises(SlotwiseError):
                solve(req)


class ReviewerRoundThree(unittest.TestCase):
    def test_reversed_busy_outside_window_refused_in_every_format(self):
        # Clipping decides relevance; it must not launder an
        # end-before-start interval.  Mixed instant/local pairs used
        # to slip past the order check when wholly outside the window.
        pairs = [
            ("2020-01-02T00:00:00Z", "2020-01-01T00:00:00Z"),
            ("2020-01-02T00:00", "2020-01-01T00:00"),
            ("2020-01-02T00:00:00Z", "2020-01-01T00:00"),
            ("2020-01-02T00:00", "2020-01-01T00:00:00Z"),
        ]
        for start, end in pairs:
            req = request(participants=[{
                "name": "Ana", "tz": "UTC",
                "busy": [{"start": start, "end": end}],
            }])
            with self.assertRaises(SlotwiseError) as ctx:
                solve(req)
            self.assertEqual(ctx.exception.code, "invalid_interval")

    def test_near_miss_reasons_for_no_and_insufficient_free_time(self):
        full = request(participants=[{
            "name": "Ana", "tz": "UTC",
            "busy": [{"start": "2026-12-21T00:00:00Z",
                      "end": "2026-12-22T00:00:00Z"}],
        }])
        near = solve(full)["near_miss"]
        self.assertEqual(near["reason"], "no_common_free_time")
        self.assertEqual(near["longest_common_free_minutes"], 0)
        short = request(
            duration_minutes=120,
            participants=[{
                "name": "Ana", "tz": "UTC",
                "busy": [{"start": "2026-12-21T01:00:00Z",
                          "end": "2026-12-22T00:00:00Z"}],
            }],
        )
        near = solve(short)["near_miss"]
        self.assertEqual(near["reason"], "insufficient_common_free_time")
        self.assertEqual(near["missing_minutes"], 60)


class CalendarEdgeWeekly(unittest.TestCase):
    def test_weekly_at_calendar_edges_not_expansion_bomb(self):
        top = request(
            window={"start": "9999-12-31T20:00:00Z",
                    "end": "9999-12-31T23:00:00Z"},
            participants=[{"name": "A", "tz": "Pacific/Kiritimati",
                           "weekly": [{"weekday": "FR", "start": "09:00",
                                       "end": "10:00"}]}],
        )
        self.assertEqual(solve(top)["slots"][0]["start"],
                         "9999-12-31T20:00:00Z")
        bottom = request(
            window={"start": "0001-01-01T00:00:00Z",
                    "end": "0001-01-01T02:00:00Z"},
            participants=[{"name": "A", "tz": "America/New_York",
                           "weekly": [{"weekday": "MO", "start": "09:00",
                                       "end": "10:00"}]}],
        )
        self.assertEqual(solve(bottom)["slots"][0]["start"],
                         "0001-01-01T00:00:00Z")

    def test_weekly_occurrence_on_unrepresentable_local_date(self):
        # Sunday 23:00 in New York on the last day of year 0 lands
        # inside a year-1 window; it must block, not vanish.
        req = request(
            window={"start": "0001-01-01T03:00:00Z",
                    "end": "0001-01-01T06:00:00Z"},
            participants=[{"name": "A", "tz": "America/New_York",
                           "weekly": [{"weekday": "SU", "start": "23:00",
                                       "end": "23:59"}]}],
        )
        self.assertEqual([s["start"] for s in solve(req)["slots"]],
                         ["0001-01-01T05:00:00Z"])
        # Saturday 09:00 in Kiritimati on the first day of year
        # 10000 is 9999-12-31T19:00Z; with busy covering the rest of
        # the window there is no slot.
        req = request(
            window={"start": "9999-12-31T09:00:00Z",
                    "end": "9999-12-31T20:00:00Z"},
            participants=[{"name": "A", "tz": "Pacific/Kiritimati",
                           "busy": [{"start": "9999-12-31T09:00:00Z",
                                     "end": "9999-12-31T19:00:00Z"}],
                           "weekly": [{"weekday": "SA", "start": "09:00",
                                       "end": "10:00"}]}],
        )
        self.assertEqual(solve(req)["slots"], [])

    def test_edge_busy_outside_window_is_clipped_not_out_of_range(self):
        for window, tz, busy in [
            ({"start": "9999-12-31T00:00:00Z",
              "end": "9999-12-31T12:00:00Z"}, "America/New_York",
             {"start": "9999-12-31T20:00", "end": "9999-12-31T21:00"}),
            ({"start": "0001-01-02T00:00:00Z",
              "end": "0001-01-02T12:00:00Z"}, "Asia/Tokyo",
             {"start": "0001-01-01T00:30", "end": "0001-01-01T01:30"}),
        ]:
            req = request(window=window, participants=[
                {"name": "A", "tz": tz, "busy": [busy]}])
            self.assertTrue(solve(req)["slots"])
        req = request(
            window={"start": "9999-12-31T00:00:00Z",
                    "end": "9999-12-31T12:00:00Z"},
            participants=[{"name": "A", "tz": "America/New_York",
                           "weekly": [{"weekday": "FR", "start": "20:00",
                                       "end": "21:00"}]}],
        )
        self.assertTrue(solve(req)["slots"])

    def test_one_off_collapse_outside_window_clips_like_weekly(self):
        req = request(
            window={"start": "2026-03-08T06:45:00Z",
                    "end": "2026-03-08T06:50:00Z"},
            duration_minutes=5, granularity_minutes=1,
            gap_policy="shift_forward",
            participants=[{"name": "A", "tz": "America/New_York",
                           "busy": [{"start": "2026-03-08T02:30",
                                     "end": "2026-03-08T03:00"}]}],
        )
        self.assertEqual(solve(req)["slots"][0]["start"],
                         "2026-03-08T06:45:00Z")

    def test_blocking_lists_buffer_only_blocker(self):
        req = request(
            window={"start": "2026-12-21T10:00:00Z",
                    "end": "2026-12-21T11:00:00Z"},
            buffer_minutes=60,
            participants=[{"name": "A", "tz": "UTC",
                           "busy": [{"start": "2026-12-21T09:00:00Z",
                                     "end": "2026-12-21T09:30:00Z"}]}],
        )
        blocking = solve(req)["near_miss"]["blocking"]
        self.assertEqual(blocking, [{"name": "A",
                                     "busy_minutes_in_window": 0}])


class HostileRoundThree(unittest.TestCase):
    def test_invisible_and_lookalike_names_refused(self):
        for names in (["Ana", "Ana\u200b"], ["\u00e9", "e\u0301"],
                      ["\u2028"], ["\ufeff"], ["Ana "], ["  "]):
            req = request(participants=[
                {"name": n, "tz": "UTC"} for n in names])
            with self.assertRaises(SlotwiseError):
                solve(req)

    def test_duplicate_weekly_rules_expand_once(self):
        rule = {"weekday": "TH", "start": "09:00", "end": "10:00"}
        req = request(
            window={"start": "2026-01-01T00:00:00Z",
                    "end": "2027-01-01T00:00:00Z"},
            participants=[{"name": f"P{i}", "tz": "UTC",
                           "weekly": [dict(rule) for _ in range(49)]}
                          for i in range(40)],
        )
        self.assertEqual(solve(req)["slots"][0]["start"],
                         "2026-01-01T00:00:00Z")

    def test_error_dict_always_has_path(self):
        err = SlotwiseError("invalid_json", "nope")
        self.assertEqual(err.to_dict(),
                         {"code": "invalid_json", "message": "nope",
                          "path": None})


class HostileRoundFour(unittest.TestCase):
    def test_negative_offset_below_real_world_range_refused(self):
        # -12:01..-12:59 slipped past the -12:00 floor while +14:01
        # was refused; the declared range is -12:00..+14:00.
        for offset in ("-12:01", "-12:59", "-13:00"):
            req = request(participants=[{
                "name": "Ana", "tz": "UTC",
                "busy": [{"start": f"2026-12-21T09:00{offset}",
                          "end": f"2026-12-21T10:00{offset}"}]}])
            with self.assertRaises(SlotwiseError, msg=offset):
                solve(req)

    def test_dst_cross_boundary_busy_minutes_are_absolute(self):
        # Spring-forward 01:00-04:00 wall is 2 absolute hours;
        # fall-back 00:00-03:00 wall is 4. Wall-clock subtraction
        # would report 3 for both.
        cases = [
            ({"start": "2026-03-08T06:00:00Z",
              "end": "2026-03-08T08:00:00Z"},
             "2026-03-08T01:00", "2026-03-08T04:00", 120),
            ({"start": "2026-11-01T04:00:00Z",
              "end": "2026-11-01T08:00:00Z"},
             "2026-11-01T00:00", "2026-11-01T03:00", 240),
        ]
        for window, start, end, minutes in cases:
            req = request(
                window=window, duration_minutes=600,
                participants=[{"name": "Ana", "tz": "America/New_York",
                               "busy": [{"start": start, "end": end}]}])
            blocking = solve(req)["near_miss"]["blocking"]
            self.assertEqual(blocking, [{"name": "Ana",
                                         "busy_minutes_in_window": minutes}])
