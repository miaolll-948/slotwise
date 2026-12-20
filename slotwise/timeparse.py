"""Strict time parsing: instants, local wall times, DST gap/fold policy.

Two kinds of time enter Slotwise and they are never confused:

- An *instant* carries an explicit offset (``2026-12-21T09:00:00Z`` or
  ``...+08:00``). It names one point on the UTC timeline.
- A *local wall time* (``2026-12-21T09:00``) names what a clock on the
  wall showed in some zone. Around DST transitions a wall time may
  never have happened (a gap) or have happened twice (a fold). Those
  cases follow the caller's declared policy; the default is to reject,
  because silently picking one is how meetings land an hour wrong.

Parsing is deliberately stricter than ISO 8601 allows: ASCII digits
only, ``T`` separator only, at most microsecond precision, offsets
within the real-world range. Anything else is an error, not a guess.
"""

import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

from .errors import SlotwiseError

UTC = timezone.utc

_INSTANT_RE = re.compile(
    r"^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]{1,6}))?)?"
    r"(Z|[+-][0-9]{2}:[0-9]{2})\Z"
)
_LOCAL_RE = re.compile(
    r"^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.([0-9]{1,6}))?)?\Z"
)
_CLOCK_RE = re.compile(r"^([0-9]{2}):([0-9]{2})\Z")
_TZ_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-.]+)*\Z")

MAX_TIME_STRING = 64
MAX_TZ_STRING = 64
_REJECTED_ZONES = {"Factory", "localtime", "posixrules", "leapseconds",
                   "etcetera", "backward", "tzdata.zi"}
_REJECTED_ZONE_PREFIXES = ("posix/", "right/")

_zones_cache = None


def _check_string(value, path, what):
    if not isinstance(value, str):
        raise SlotwiseError("type_error", f"{what} must be a string", path)
    if len(value) > MAX_TIME_STRING:
        raise SlotwiseError("too_long", f"{what} is too long", path)
    return value


def _build_naive(parts, path, what):
    year, month, day, hour, minute, second, frac = parts
    micro = int(frac.ljust(6, "0")) if frac else 0
    try:
        return datetime(
            int(year), int(month), int(day), int(hour), int(minute),
            int(second or 0), micro,
        )
    except ValueError as exc:
        # Covers 2026-02-29, month 13, 24:00, leap second :60, year 0000.
        raise SlotwiseError(
            "invalid_datetime", f"{what} is not a real date/time: {exc}", path
        ) from None


def parse_instant(value, path=None):
    """Parse an offset-bearing instant to an aware UTC datetime."""
    _check_string(value, path, "instant")
    match = _INSTANT_RE.match(value)
    if not match:
        raise SlotwiseError(
            "invalid_instant",
            "expected ISO 8601 instant with offset, e.g. 2026-12-21T09:00:00Z",
            path,
        )
    *parts, offset = match.groups()
    naive = _build_naive(parts, path, "instant")
    if offset == "Z":
        return naive.replace(tzinfo=UTC)
    sign = 1 if offset[0] == "+" else -1
    off_h, off_m = int(offset[1:3]), int(offset[4:6])
    if (off_m > 59 or off_h > 14 or (off_h == 14 and off_m > 0)
            or (sign < 0 and off_h > 12)
            or (sign < 0 and off_h == 12 and off_m > 0)
            or (sign < 0 and off_h == 0 and off_m == 0)):
        # Real offsets run -12:00..+14:00; -00:00 means "unknown
        # local offset" in RFC 3339, which is not an instant.
        raise SlotwiseError(
            "invalid_offset", "UTC offset outside the real-world range", path
        )
    delta = sign * timedelta(hours=off_h, minutes=off_m)
    try:
        return (naive - delta).replace(tzinfo=UTC)
    except OverflowError:
        raise SlotwiseError(
            "out_of_range", "instant is outside the representable range", path
        ) from None


def parse_local(value, path=None):
    """Parse a naive local wall time (no offset) to a naive datetime."""
    _check_string(value, path, "local time")
    match = _LOCAL_RE.match(value)
    if not match:
        raise SlotwiseError(
            "invalid_local_time",
            "expected local wall time like 2026-12-21T09:00 (no offset)",
            path,
        )
    return _build_naive(match.groups(), path, "local time")


def parse_clock(value, path=None):
    """Parse a weekly-rule clock time ``HH:MM`` to (hour, minute)."""
    _check_string(value, path, "clock time")
    match = _CLOCK_RE.match(value)
    if not match:
        raise SlotwiseError(
            "invalid_clock", "expected clock time like 09:30", path
        )
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise SlotwiseError(
            "invalid_clock", "clock time outside 00:00-23:59", path
        )
    return hour, minute


def load_zone(name, path=None):
    """Resolve an IANA zone name, rejecting lookalikes and paths."""
    global _zones_cache
    if not isinstance(name, str):
        raise SlotwiseError("type_error", "tz must be a string", path)
    if len(name) > MAX_TZ_STRING or not _TZ_RE.match(name) or ".." in name:
        raise SlotwiseError("invalid_tz", "not an IANA time zone name", path)
    if name in _REJECTED_ZONES or name.startswith(_REJECTED_ZONE_PREFIXES):
        # posix/ and right/ trees duplicate zones (right/ with leap
        # seconds, which Slotwise rejects elsewhere); they are not
        # zone names a caller should schedule in.
        raise SlotwiseError("invalid_tz", "not an IANA time zone name", path)
    if _zones_cache is None:
        _zones_cache = available_timezones()
    if name not in _zones_cache:
        raise SlotwiseError(
            "unknown_tz",
            "unknown time zone (use an IANA name like Europe/Berlin; "
            "on Windows install the tzdata package)",
            path,
        )
    try:
        return ZoneInfo(name)
    except Exception:
        # Listed but unloadable (damaged tzdb): refuse structurally
        # instead of crashing.
        raise SlotwiseError(
            "unknown_tz", "time zone could not be loaded", path
        ) from None


def _round_trips(aware, naive):
    """True if converting to UTC and back reproduces the wall time."""
    back = aware.astimezone(UTC).astimezone(aware.tzinfo)
    return back.replace(tzinfo=None) == naive and back.utcoffset() == aware.utcoffset()


def classify_local(naive, zone):
    """Classify a wall time as 'normal', 'gap', or 'fold'.

    Both fold interpretations are built and round-tripped through UTC.
    A normal time round-trips identically either way; a fold time
    round-trips with two different offsets; a gap time round-trips
    with neither, because it never occurred.
    """
    first = naive.replace(tzinfo=zone, fold=0)
    second = naive.replace(tzinfo=zone, fold=1)
    if first.utcoffset() == second.utcoffset():
        return "normal", first, second
    ok_first = _round_trips(first, naive)
    ok_second = _round_trips(second, naive)
    if ok_first and ok_second:
        return "fold", first, second
    if not ok_first and not ok_second:
        return "gap", first, second
    # A transition smaller than the wall-time precision can leave one
    # side valid; treat the valid side as the time itself.
    return "normal", (first if ok_first else second), second


def resolve_local(naive, zone, gap_policy, ambiguity_policy, path=None):
    """Resolve a wall time in ``zone`` to a UTC instant under policy.

    Gap shifts move by the exact gap length (one hour in New York,
    thirty minutes in Lord Howe, a full day in Apia in 2011), so
    02:30 in a 02:00-03:00 gap shifts forward to 03:30 local.
    """
    try:
        return _resolve_cached(naive, zone, gap_policy, ambiguity_policy)
    except SlotwiseError as exc:
        if exc.path is None and path is not None:
            raise SlotwiseError(exc.code, exc.message, path) from None
        raise
    except OverflowError:
        raise SlotwiseError(
            "out_of_range", "local time is outside the representable range", path
        ) from None


@lru_cache(maxsize=65536)
def _resolve_cached(naive, zone, gap_policy, ambiguity_policy):
    # Weekly expansion resolves the same wall times for many
    # participants and duplicate rules; caching keeps a near-limit
    # expansion from re-deriving every occurrence.  Errors are not
    # cached by lru_cache, so refusals stay exact.
    return _resolve_local(naive, zone, gap_policy, ambiguity_policy, None)


def _resolve_local(naive, zone, gap_policy, ambiguity_policy, path=None):
    kind, first, second = classify_local(naive, zone)
    if kind == "normal":
        return first.astimezone(UTC)
    if kind == "fold":
        if ambiguity_policy == "earlier":
            return first.astimezone(UTC)
        if ambiguity_policy == "later":
            return second.astimezone(UTC)
        raise SlotwiseError(
            "ambiguous_local_time",
            "local time happened twice (DST fall-back); "
            "set ambiguity_policy to earlier or later",
            path,
        )
    # kind == "gap": fold=0 carries the pre-transition offset and
    # fold=1 the post-transition offset, so their difference is the
    # exact length of the skipped span.
    gap = second.utcoffset() - first.utcoffset()
    if gap_policy == "shift_forward":
        return resolve_local(
            naive + gap, zone, "reject", ambiguity_policy, path
        )
    if gap_policy == "shift_backward":
        return resolve_local(
            naive - gap, zone, "reject", ambiguity_policy, path
        )
    raise SlotwiseError(
        "nonexistent_local_time",
        "local time never happened (DST spring-forward gap); "
        "set gap_policy to shift_forward or shift_backward",
        path,
    )


def format_instant(moment):
    """Format an aware UTC datetime as ``...Z`` with needed precision."""
    moment = moment.astimezone(UTC)
    # Manual formatting: strftime %Y does not zero-pad years below
    # 1000 on every platform, and our own parser requires 4 digits.
    text = (f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}"
            f"T{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}")
    if moment.microsecond:
        text += (".%06d" % moment.microsecond).rstrip("0")
    return text + "Z"


def format_local(moment, zone):
    """Render an instant in a zone: wall time plus numeric offset."""
    try:
        local = moment.astimezone(zone)
    except OverflowError:
        # The instant is valid but its wall-clock reading falls
        # outside the representable calendar (year 1 / 9999 edges).
        # Say so instead of crashing or inventing a date.
        return format_instant(moment) + " (local time outside calendar range)"
    offset = local.utcoffset()
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    suffix = f"{sign}{hours:02d}:{minutes:02d}"
    if seconds:
        suffix += f":{seconds:02d}"
    base = (f"{local.year:04d}-{local.month:02d}-{local.day:02d}"
            f"T{local.hour:02d}:{local.minute:02d}:{local.second:02d}")
    if local.microsecond:
        base += (".%06d" % local.microsecond).rstrip("0")
    return base + suffix
