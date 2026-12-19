import unittest
from datetime import timezone

from slotwise.errors import SlotwiseError
from slotwise.timeparse import (
    format_instant,
    format_local,
    load_zone,
    parse_clock,
    parse_instant,
    parse_local,
    resolve_local,
)


class InstantParsing(unittest.TestCase):
    def test_zulu_and_offsets_agree(self):
        self.assertEqual(
            parse_instant("2026-12-21T09:00:00Z"),
            parse_instant("2026-12-21T17:00:00+08:00"),
        )
        self.assertEqual(
            format_instant(parse_instant("2026-12-21T04:00:00-05:00")),
            "2026-12-21T09:00:00Z",
        )

    def test_seconds_optional_fraction_kept(self):
        moment = parse_instant("2026-12-21T09:00+00:00")
        self.assertEqual(format_instant(moment), "2026-12-21T09:00:00Z")
        moment = parse_instant("2026-12-21T09:00:00.250000Z")
        self.assertEqual(format_instant(moment), "2026-12-21T09:00:00.25Z")

    def test_leap_day_real_and_fake(self):
        parse_instant("2024-02-29T00:00:00Z")
        parse_instant("2000-02-29T00:00:00Z")
        for bad in ("2026-02-29T00:00:00Z", "1900-02-29T00:00:00Z"):
            with self.assertRaises(SlotwiseError, msg=bad):
                parse_instant(bad)

    def test_hostile_instants_rejected(self):
        bad_values = [
            "", " ", "2026-12-21", "2026-12-21 09:00:00Z",
            "2026-12-21t09:00:00z", "2026-12-21T09:00:00",  # naive
            "2026-12-21T23:59:60Z",   # leap second: rejected, not rolled
            "2026-12-21T24:00:00Z", "2026-13-01T00:00:00Z",
            "2026-00-10T00:00:00Z", "2026-12-00T00:00:00Z",
            "0000-01-01T00:00:00Z", "10000-01-01T00:00:00Z",
            "2026-12-21T09:00:00+24:00", "2026-12-21T09:00:00+08:60",
            "2026-12-21T09:00:00+14:01", "2026-12-21T09:00:00+0800",
            "2026-12-21T09:00:00.1234567Z",  # beyond microseconds
            "2026-12-21T09:00:00Zjunk", " 2026-12-21T09:00:00Z",
            "２０２６-12-21T09:00:00Z",  # full-width digits
            None, 1234567890, True, ["2026-12-21T09:00:00Z"],
            "x" * 5000,
        ]
        for bad in bad_values:
            with self.assertRaises(SlotwiseError, msg=repr(bad)):
                parse_instant(bad)

    def test_max_real_offset_accepted(self):
        parse_instant("2026-01-01T00:00:00+14:00")
        parse_instant("2026-01-01T00:00:00-12:00")


class ZoneLoading(unittest.TestCase):
    def test_real_zones(self):
        for name in ("UTC", "Etc/UTC", "Asia/Shanghai", "America/New_York",
                     "Australia/Lord_Howe", "Asia/Kathmandu",
                     "Pacific/Chatham", "Etc/GMT+8"):
            load_zone(name)

    def test_zone_attacks_rejected(self):
        for bad in ("", "../etc/passwd", "/etc/passwd", "Mars/Olympus",
                    "asia/shanghai", "CST", "PST", "UTC+8", "+08:00",
                    "Factory", "localtime", "America/New York",
                    "America/New_York;rm", "Asia/Shanghai\x00",
                    "Asia／Shanghai", None, 8):
            with self.assertRaises(SlotwiseError, msg=repr(bad)):
                load_zone(bad)

    def test_etc_gmt_sign_is_reversed_by_design(self):
        # IANA Etc/GMT+8 means UTC-8. Pin it so nobody "fixes" it.
        zone = load_zone("Etc/GMT+8")
        moment = resolve_local(
            parse_local("2026-06-01T12:00"), zone, "reject", "reject"
        )
        self.assertEqual(format_instant(moment), "2026-06-01T20:00:00Z")


class GapAndFold(unittest.TestCase):
    def setUp(self):
        self.ny = load_zone("America/New_York")

    def test_spring_forward_gap_rejected_by_default(self):
        with self.assertRaises(SlotwiseError) as ctx:
            resolve_local(
                parse_local("2026-03-08T02:30"), self.ny, "reject", "reject"
            )
        self.assertEqual(ctx.exception.code, "nonexistent_local_time")

    def test_gap_shift_forward_and_backward(self):
        fwd = resolve_local(
            parse_local("2026-03-08T02:30"), self.ny, "shift_forward", "reject"
        )
        back = resolve_local(
            parse_local("2026-03-08T02:30"), self.ny, "shift_backward", "reject"
        )
        self.assertEqual(format_local(fwd, self.ny), "2026-03-08T03:30:00-04:00")
        self.assertEqual(format_local(back, self.ny), "2026-03-08T01:30:00-05:00")

    def test_fall_back_fold_policies_differ_by_one_hour(self):
        naive = parse_local("2026-11-01T01:30")
        earlier = resolve_local(naive, self.ny, "reject", "earlier")
        later = resolve_local(naive, self.ny, "reject", "later")
        self.assertEqual((later - earlier).total_seconds(), 3600)
        with self.assertRaises(SlotwiseError) as ctx:
            resolve_local(naive, self.ny, "reject", "reject")
        self.assertEqual(ctx.exception.code, "ambiguous_local_time")

    def test_gap_edges_are_normal_times(self):
        # 01:59:59 EST and 03:00:00 EDT both really happened.
        resolve_local(parse_local("2026-03-08T01:59:59"), self.ny,
                      "reject", "reject")
        resolve_local(parse_local("2026-03-08T03:00:00"), self.ny,
                      "reject", "reject")

    def test_lord_howe_half_hour_dst(self):
        zone = load_zone("Australia/Lord_Howe")
        naive = parse_local("2026-04-05T01:45")  # fold, 30-minute shift
        earlier = resolve_local(naive, zone, "reject", "earlier")
        later = resolve_local(naive, zone, "reject", "later")
        self.assertEqual((later - earlier).total_seconds(), 1800)
        gap = resolve_local(
            parse_local("2026-10-04T02:15"), zone, "shift_forward", "reject"
        )
        self.assertEqual(format_local(gap, zone), "2026-10-04T02:45:00+11:00")

    def test_apia_skipped_a_whole_day(self):
        zone = load_zone("Pacific/Apia")
        with self.assertRaises(SlotwiseError):
            resolve_local(parse_local("2011-12-30T10:00"), zone,
                          "reject", "reject")
        shifted = resolve_local(
            parse_local("2011-12-30T10:00"), zone, "shift_forward", "reject"
        )
        self.assertEqual(
            format_local(shifted, zone), "2011-12-31T10:00:00+14:00"
        )

    def test_quarter_hour_offsets(self):
        kathmandu = load_zone("Asia/Kathmandu")  # +05:45
        moment = resolve_local(
            parse_local("2026-06-01T12:00"), kathmandu, "reject", "reject"
        )
        self.assertEqual(format_instant(moment), "2026-06-01T06:15:00Z")
        self.assertEqual(
            format_local(moment, kathmandu), "2026-06-01T12:00:00+05:45"
        )

    def test_southern_hemisphere_dst_direction(self):
        sydney = load_zone("Australia/Sydney")
        january = resolve_local(
            parse_local("2026-01-15T12:00"), sydney, "reject", "reject"
        )
        july = resolve_local(
            parse_local("2026-07-15T12:00"), sydney, "reject", "reject"
        )
        self.assertTrue(format_local(january, sydney).endswith("+11:00"))
        self.assertTrue(format_local(july, sydney).endswith("+10:00"))


class ClockParsing(unittest.TestCase):
    def test_clock_bounds(self):
        self.assertEqual(parse_clock("00:00"), (0, 0))
        self.assertEqual(parse_clock("23:59"), (23, 59))
        for bad in ("24:00", "12:60", "9:00", "09:00:00", "", None):
            with self.assertRaises(SlotwiseError, msg=repr(bad)):
                parse_clock(bad)


if __name__ == "__main__":
    unittest.main()
