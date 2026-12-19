import copy
import unittest

from slotwise import SlotwiseError, solve


def base_request():
    return {
        "window": {"start": "2026-12-21T00:00:00Z",
                   "end": "2026-12-22T00:00:00Z"},
        "duration_minutes": 60,
        "participants": [
            {"name": "Ana", "tz": "America/New_York",
             "busy": [{"start": "2026-12-20T19:00",
                       "end": "2026-12-21T09:00"}]},
            {"name": "Bo", "tz": "Asia/Shanghai", "busy": []},
        ],
    }


class Solving(unittest.TestCase):
    def test_earliest_common_slot_with_local_rendering(self):
        result = solve(base_request())
        first = result["slots"][0]
        self.assertEqual(first["start"], "2026-12-21T14:00:00Z")
        self.assertEqual(first["local"]["Ana"]["start"],
                         "2026-12-21T09:00:00-05:00")
        self.assertEqual(first["local"]["Bo"]["start"],
                         "2026-12-21T22:00:00+08:00")
        self.assertNotIn("near_miss", result)

    def test_slots_do_not_overlap_each_other(self):
        request = base_request()
        request["max_results"] = 3
        starts = [s["start"] for s in solve(request)["slots"]]
        self.assertEqual(starts, ["2026-12-21T14:00:00Z",
                                  "2026-12-21T15:00:00Z",
                                  "2026-12-21T16:00:00Z"])

    def test_exact_fit_and_one_minute_short(self):
        request = base_request()
        request["window"] = {"start": "2026-12-21T14:00:00Z",
                             "end": "2026-12-21T15:00:00Z"}
        self.assertEqual(len(solve(request)["slots"]), 1)
        request["window"]["end"] = "2026-12-21T14:59:00Z"
        result = solve(request)
        self.assertEqual(result["slots"], [])
        self.assertEqual(result["near_miss"]["missing_minutes"], 1)

    def test_touching_busy_blocks_leave_no_phantom_gap(self):
        request = base_request()
        request["participants"][0]["busy"] = [
            {"start": "2026-12-21T14:00:00Z", "end": "2026-12-21T15:00:00Z"},
            {"start": "2026-12-21T15:00:00Z", "end": "2026-12-21T16:00:00Z"},
        ]
        request["window"] = {"start": "2026-12-21T14:00:00Z",
                             "end": "2026-12-21T17:00:00Z"}
        result = solve(request)
        self.assertEqual(result["slots"][0]["start"], "2026-12-21T16:00:00Z")

    def test_buffer_expands_busy_on_both_sides(self):
        request = base_request()
        request["buffer_minutes"] = 30
        result = solve(request)
        self.assertEqual(result["slots"][0]["start"], "2026-12-21T14:30:00Z")

    def test_granularity_aligns_to_epoch_not_window(self):
        request = base_request()
        request["window"] = {"start": "2026-12-21T14:07:00Z",
                             "end": "2026-12-21T18:00:00Z"}
        request["participants"] = [
            {"name": "Solo", "tz": "UTC", "busy": []}
        ]
        request["granularity_minutes"] = 15
        result = solve(request)
        self.assertEqual(result["slots"][0]["start"], "2026-12-21T14:15:00Z")

    def test_busy_outside_window_is_clipped_not_an_error(self):
        request = base_request()
        request["participants"][1]["busy"] = [
            {"start": "2020-01-01T00:00:00Z", "end": "2020-01-02T00:00:00Z"},
            {"start": "2026-12-20T00:00:00Z", "end": "2026-12-21T13:00:00Z"},
        ]
        self.assertEqual(solve(request)["slots"][0]["start"],
                         "2026-12-21T14:00:00Z")

    def test_no_slot_explains_itself(self):
        request = base_request()
        request["participants"][1]["busy"] = [
            {"start": "2026-12-21T08:00", "end": "2026-12-22T07:00"}
        ]
        request["duration_minutes"] = 120
        result = solve(request)
        self.assertEqual(result["slots"], [])
        near = result["near_miss"]
        self.assertGreater(near["missing_minutes"], 0)
        self.assertEqual(near["blocking"][0]["name"], "Bo")

    def test_duration_longer_than_window_is_empty_not_error(self):
        request = base_request()
        request["duration_minutes"] = 7 * 24 * 60
        self.assertEqual(solve(request)["slots"], [])

    def test_deterministic_output(self):
        self.assertEqual(solve(base_request()), solve(base_request()))

    def test_unicode_name_round_trips(self):
        request = base_request()
        request["participants"][0]["name"] = "淼淼 🌊"
        result = solve(request)
        self.assertIn("淼淼 🌊", result["slots"][0]["local"])


class WeeklyRules(unittest.TestCase):
    def weekly_request(self, window):
        return {
            "window": window,
            "duration_minutes": 60,
            "participants": [{
                "name": "Ana", "tz": "America/New_York",
                "weekly": [{"weekday": "MO", "start": "09:00",
                            "end": "17:00"}],
            }],
        }

    def test_weekly_stays_on_wall_clock_across_dst(self):
        # Mon 2026-03-02 is EST (UTC-5): busy 14:00-22:00Z.
        before = solve(self.weekly_request(
            {"start": "2026-03-02T00:00:00Z", "end": "2026-03-03T00:00:00Z"}))
        self.assertEqual(before["slots"][0]["start"], "2026-03-02T00:00:00Z")
        # Mon 2026-03-09 is EDT (UTC-4): busy 13:00-21:00Z, so a slot
        # ending exactly at 13:00Z exists and none starts inside.
        after = solve(self.weekly_request(
            {"start": "2026-03-09T12:00:00Z", "end": "2026-03-09T23:00:00Z"}))
        self.assertEqual(after["slots"][0]["start"], "2026-03-09T12:00:00Z")
        starts = [s["start"] for s in after["slots"]]
        self.assertNotIn("2026-03-09T13:00:00Z", starts)
        self.assertIn("2026-03-09T21:00:00Z", starts)

    def test_weekly_gap_occurrence_follows_policy(self):
        # Sunday 2026-03-08 02:00-03:00 never happened in New York.
        request = {
            "window": {"start": "2026-03-08T00:00:00Z",
                       "end": "2026-03-09T00:00:00Z"},
            "duration_minutes": 30,
            "participants": [{
                "name": "Ana", "tz": "America/New_York",
                "weekly": [{"weekday": "SU", "start": "02:00",
                            "end": "02:30"}],
            }],
        }
        with self.assertRaises(SlotwiseError) as ctx:
            solve(request)
        self.assertEqual(ctx.exception.code, "nonexistent_local_time")
        request["gap_policy"] = "shift_forward"
        self.assertTrue(solve(request)["slots"])

    def test_weekly_gap_outside_window_does_not_fail_request(self):
        request = {
            "window": {"start": "2026-03-15T00:00:00Z",
                       "end": "2026-03-16T00:00:00Z"},
            "duration_minutes": 30,
            "participants": [{
                "name": "Ana", "tz": "America/New_York",
                "weekly": [{"weekday": "SU", "start": "02:00",
                            "end": "02:30"}],
            }],
        }
        self.assertTrue(solve(request)["slots"])

    def test_overnight_weekly_rejected(self):
        request = base_request()
        request["participants"][0]["weekly"] = [
            {"weekday": "MO", "start": "22:00", "end": "02:00"}
        ]
        with self.assertRaises(SlotwiseError):
            solve(request)


class Validation(unittest.TestCase):
    def assert_refused(self, mutate):
        request = base_request()
        mutate(request)
        with self.assertRaises(SlotwiseError):
            solve(request)

    def test_type_confusion_refused(self):
        self.assert_refused(lambda r: r.update(duration_minutes=True))
        self.assert_refused(lambda r: r.update(duration_minutes="60"))
        self.assert_refused(lambda r: r.update(duration_minutes=60.0))
        self.assert_refused(lambda r: r.update(duration_minutes=0))
        self.assert_refused(lambda r: r.update(duration_minutes=-5))
        self.assert_refused(lambda r: r.update(buffer_minutes=False))
        self.assert_refused(lambda r: r.update(max_results=0))
        self.assert_refused(lambda r: r.update(granularity_minutes=0))
        self.assert_refused(lambda r: r.update(duration_minutes=10 ** 18))

    def test_unknown_and_missing_fields_refused(self):
        self.assert_refused(lambda r: r.update(duraton_minutes=60))
        self.assert_refused(lambda r: r.pop("duration_minutes"))
        self.assert_refused(lambda r: r.pop("participants"))
        self.assert_refused(lambda r: r["participants"][0].update(room="x"))
        self.assert_refused(lambda r: r.update(gap_policy="guess"))
        self.assert_refused(lambda r: r.update(ambiguity_policy="EARLIER"))

    def test_participant_problems_refused(self):
        self.assert_refused(lambda r: r.update(participants=[]))
        self.assert_refused(lambda r: r.update(participants={}))
        self.assert_refused(
            lambda r: r["participants"][1].update(name="Ana"))
        self.assert_refused(lambda r: r["participants"][0].update(name=""))
        self.assert_refused(
            lambda r: r["participants"][0].update(name="a\x00b"))
        self.assert_refused(lambda r: r["participants"][0].pop("tz"))
        self.assert_refused(
            lambda r: r["participants"][0].update(busy=None))

    def test_interval_problems_refused(self):
        def backwards(r):
            r["participants"][0]["busy"] = [
                {"start": "2026-12-21T10:00", "end": "2026-12-21T09:00"}]
        self.assert_refused(backwards)

        def zero_length(r):
            r["participants"][0]["busy"] = [
                {"start": "2026-12-21T09:00", "end": "2026-12-21T09:00"}]
        self.assert_refused(zero_length)

    def test_window_problems_refused(self):
        self.assert_refused(lambda r: r.update(window={
            "start": "2026-12-21T00:00", "end": "2026-12-22T00:00:00Z"}))
        self.assert_refused(lambda r: r.update(window={
            "start": "2026-12-22T00:00:00Z", "end": "2026-12-21T00:00:00Z"}))
        self.assert_refused(lambda r: r.update(window={
            "start": "2026-01-01T00:00:00Z", "end": "2027-06-01T00:00:00Z"}))

    def test_error_names_the_field(self):
        request = base_request()
        request["participants"][1]["busy"] = [
            {"start": "2026-12-21T09:00", "end": "not-a-time"}]
        with self.assertRaises(SlotwiseError) as ctx:
            solve(request)
        self.assertEqual(ctx.exception.path, "participants[1].busy[0].end")

    def test_late_participant_error_still_fails_everything(self):
        request = base_request()
        request["participants"].append(
            {"name": "Cy", "tz": "Mars/Olympus", "busy": []})
        with self.assertRaises(SlotwiseError):
            solve(request)

    def test_limits_refused_not_truncated(self):
        request = base_request()
        request["participants"] = [
            {"name": f"P{i}", "tz": "UTC", "busy": []} for i in range(51)
        ]
        with self.assertRaises(SlotwiseError):
            solve(request)

    def test_request_object_itself_must_be_object(self):
        for bad in (None, [], "x", 42, True):
            with self.assertRaises(SlotwiseError):
                solve(bad)

    def test_input_not_mutated(self):
        request = base_request()
        snapshot = copy.deepcopy(request)
        solve(request)
        self.assertEqual(request, snapshot)


if __name__ == "__main__":
    unittest.main()
