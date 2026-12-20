"""Request validation and the slot solver.

Validation is total and happens before any solving: if the last
participant is malformed, the whole request fails even when the first
participants already determine the answer. Partial answers to partly
broken questions are how wrong meetings get booked.
"""

import unicodedata
from datetime import date, datetime, time, timedelta

from .errors import SlotwiseError
from .intervals import align_up, clip, expand, merge, subtract, total_minutes
from .timeparse import (
    UTC,
    format_instant,
    format_local,
    load_zone,
    parse_clock,
    parse_instant,
    parse_local,
    resolve_local,
)

MAX_PARTICIPANTS = 50
MAX_BUSY_PER_PERSON = 5000
MAX_WEEKLY_PER_PERSON = 50
MAX_EXPANDED_INTERVALS = 100000
MAX_WINDOW_DAYS = 366
MAX_NAME_LENGTH = 64

_WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_GAP_POLICIES = ("reject", "shift_forward", "shift_backward")
_AMBIGUITY_POLICIES = ("reject", "earlier", "later")

_TOP_KEYS = {
    "window", "duration_minutes", "granularity_minutes", "buffer_minutes",
    "max_results", "gap_policy", "ambiguity_policy", "participants",
}
_PARTICIPANT_KEYS = {"name", "tz", "busy", "weekly"}


def _reject_unknown(obj, allowed, path):
    for key in obj:
        if key not in allowed:
            # Do not echo the caller-supplied key: it may be enormous
            # or contain characters that cannot be encoded on stderr.
            # SlotwiseError also bounds/escapes the path as a backstop.
            raise SlotwiseError(
                "unknown_field", "unknown field", f"{path}.{key}" if path else key
            )


def _require_object(value, path):
    if not isinstance(value, dict):
        raise SlotwiseError("type_error", "expected an object", path)
    return value


def _require_list(value, path, limit, what):
    if not isinstance(value, list):
        raise SlotwiseError("type_error", f"{what} must be a list", path)
    if len(value) > limit:
        raise SlotwiseError(
            "too_many", f"{what} exceeds the limit of {limit}", path
        )
    return value


def _int_field(obj, key, path, lo, hi, default=None):
    if key not in obj:
        if default is not None:
            return default
        raise SlotwiseError("missing_field", f"{key} is required", path)
    value = obj[key]
    # bool is a subclass of int; True is not a duration.
    if isinstance(value, bool) or not isinstance(value, int):
        raise SlotwiseError(
            "type_error", f"{key} must be an integer", f"{path}.{key}" if path else key
        )
    if not lo <= value <= hi:
        raise SlotwiseError(
            "out_of_range",
            f"{key} must be between {lo} and {hi}",
            f"{path}.{key}" if path else key,
        )
    return value


def _policy_field(obj, key, allowed):
    value = obj.get(key, "reject")
    if value not in allowed:
        raise SlotwiseError(
            "invalid_policy", f"{key} must be one of {', '.join(allowed)}", key
        )
    return value


def _parse_moment(value, zone, gap_policy, ambiguity_policy, path):
    """A busy bound: offset-bearing instant, or local wall time in zone."""
    if not isinstance(value, str):
        raise SlotwiseError("type_error", "time must be a string", path)
    if value.endswith("Z") or _has_offset(value):
        return parse_instant(value, path)
    naive = parse_local(value, path)
    return resolve_local(naive, zone, gap_policy, ambiguity_policy, path)


def _has_offset(value):
    # An offset sign can only appear after the T separator; the date
    # part uses '-' as its own separator.
    tail = value[10:] if len(value) > 10 else ""
    return "+" in tail or "-" in tail


_MIN_INSTANT = datetime.min.replace(tzinfo=UTC)
_MAX_INSTANT = datetime.max.replace(tzinfo=UTC)


def _reading(naive, zone, fold):
    """One fold reading as a UTC instant, clamped at calendar edges.

    A wall time near year 1 / 9999 can resolve to an instant outside
    the representable calendar.  Clamping to the nearer edge keeps
    relevance arithmetic sound (such a reading is certainly before
    every window, or after every window) instead of forcing the
    caller to treat it as relevant and then fail resolving it.
    """
    try:
        return naive.replace(tzinfo=zone, fold=fold).astimezone(UTC)
    except OverflowError:
        return _MAX_INSTANT if naive.year > 5000 else _MIN_INSTANT


def _approx_bounds(naive, zone):
    """Widest UTC span a local wall time can resolve to, any policy."""
    readings = [_reading(naive, zone, fold) for fold in (0, 1)]
    return min(readings), max(readings)


def _collapsed_touches_window(span_lo, span_hi, slack,
                              window_start, window_end):
    """True if a collapsed span, widened by buffer, reaches the window."""
    try:
        lo = span_lo - slack
    except OverflowError:
        lo = _MIN_INSTANT
    try:
        hi = span_hi + slack
    except OverflowError:
        hi = _MAX_INSTANT
    if span_lo == span_hi and not slack:
        return window_start <= span_lo < window_end
    return lo < window_end and hi > window_start


def _busy_intervals(person, zone, gap_policy, ambiguity_policy, path,
                    window_start, window_end, buffer_minutes):
    busy = _require_list(
        person.get("busy", []), f"{path}.busy", MAX_BUSY_PER_PERSON, "busy"
    )
    slack = timedelta(minutes=buffer_minutes)
    intervals = []
    for i, item in enumerate(busy):
        item_path = f"{path}.busy[{i}]"
        _require_object(item, item_path)
        _reject_unknown(item, {"start", "end"}, item_path)
        for key in ("start", "end"):
            if key not in item:
                raise SlotwiseError(
                    "missing_field", f"{key} is required", f"{item_path}.{key}"
                )
        raw_start, raw_end = item["start"], item["end"]
        for raw, key in ((raw_start, "start"), (raw_end, "end")):
            if not isinstance(raw, str):
                raise SlotwiseError(
                    "type_error", "time must be a string", f"{item_path}.{key}"
                )
        collapse_may_clip = False
        if all(v.endswith("Z") or _has_offset(v) for v in (raw_start, raw_end)):
            start = parse_instant(raw_start, f"{item_path}.start")
            end = parse_instant(raw_end, f"{item_path}.end")
        else:
            # Local wall times (a mixed pair resolves each bound by
            # its own form below).  Decide relevance from the widest
            # fold readings first: an occurrence wholly outside the
            # window (buffer included) is clipped without applying
            # gap/fold policy, exactly like a weekly occurrence.
            naive = {}
            bounds = {}
            approx_lo = approx_hi = None
            for raw, key in ((raw_start, "start"), (raw_end, "end")):
                if raw.endswith("Z") or _has_offset(raw):
                    instant = parse_instant(raw, f"{item_path}.{key}")
                    naive[key] = instant
                    lo = hi = instant
                else:
                    wall = parse_local(raw, f"{item_path}.{key}")
                    naive[key] = wall
                    lo, hi = _approx_bounds(wall, zone)
                bounds[key] = (lo, hi)
                approx_lo = lo if approx_lo is None else min(approx_lo, lo)
                approx_hi = hi if approx_hi is None else max(approx_hi, hi)
            # A pair that is reversed under every fold reading is
            # refused even when it lies wholly outside the window,
            # in every format combination: clipping decides relevance,
            # it never launders an end-before-start interval.
            if (bounds["end"][1] <= bounds["start"][0]
                    and not (bounds["end"][1] == bounds["start"][0]
                             and bounds["end"][1]
                             in (_MIN_INSTANT, _MAX_INSTANT))):
                raise SlotwiseError(
                    "invalid_interval",
                    "busy end must be after start "
                    "(intervals are never auto-swapped)",
                    item_path,
                )
            wall_start, wall_end = naive["start"], naive["end"]
            if (isinstance(wall_start, datetime)
                    and isinstance(wall_end, datetime)
                    and wall_start.tzinfo is None
                    and wall_end.tzinfo is None
                    and wall_end <= wall_start):
                raise SlotwiseError(
                    "invalid_interval",
                    "busy end must be after start "
                    "(intervals are never auto-swapped)",
                    item_path,
                )
            try:
                irrelevant = (
                    approx_hi + slack <= window_start
                    or approx_lo - slack >= window_end
                )
            except OverflowError:
                irrelevant = False
            if irrelevant:
                continue
            collapse_may_clip = True
            start = _parse_moment(
                raw_start, zone, gap_policy, ambiguity_policy,
                f"{item_path}.start",
            )
            end = _parse_moment(
                raw_end, zone, gap_policy, ambiguity_policy,
                f"{item_path}.end",
            )
        if end <= start:
            # A gap shift can collapse an interval whose start is in
            # the gap.  Refuse it when the collapsed span (buffer
            # included) touches the window, rather than inventing
            # free time; when the span lies wholly outside, clip it
            # exactly like a collapsed weekly occurrence.  A pair
            # reversed under every reading was refused above, and a
            # reversed instant pair is never clipped.
            if collapse_may_clip and not _collapsed_touches_window(
                    end, start, slack, window_start, window_end):
                continue
            raise SlotwiseError(
                "invalid_interval",
                "busy end must be after start (intervals are never auto-swapped)",
                item_path,
            )
        intervals.append((start, end))
    return intervals

def _weekly_rules(person, path):
    weekly = _require_list(
        person.get("weekly", []), f"{path}.weekly",
        MAX_WEEKLY_PER_PERSON, "weekly",
    )
    rules = []
    for i, item in enumerate(weekly):
        item_path = f"{path}.weekly[{i}]"
        _require_object(item, item_path)
        _reject_unknown(item, {"weekday", "start", "end"}, item_path)
        weekday = item.get("weekday")
        if not isinstance(weekday, str) or weekday not in _WEEKDAYS:
            raise SlotwiseError(
                "invalid_weekday",
                "weekday must be one of MO TU WE TH FR SA SU",
                f"{item_path}.weekday",
            )
        for key in ("start", "end"):
            if key not in item:
                raise SlotwiseError(
                    "missing_field", f"{key} is required", f"{item_path}.{key}"
                )
        start = parse_clock(item["start"], f"{item_path}.start")
        end = parse_clock(item["end"], f"{item_path}.end")
        if end <= start:
            raise SlotwiseError(
                "invalid_interval",
                "weekly end must be after start on the same local day "
                "(overnight weekly spans are not supported)",
                item_path,
            )
        rules.append((_WEEKDAYS[weekday], start, end, item_path))
    # Identical rules block identical intervals; expanding each copy
    # only multiplies work (and the expansion count) without changing
    # the answer, so keep one of each.
    seen = set()
    unique = []
    for rule in rules:
        key = rule[:3]
        if key not in seen:
            seen.add(key)
            unique.append(rule)
    return unique


def _expand_weekly(rules, zone, window_start, window_end,
                   gap_policy, ambiguity_policy, buffer_minutes=0,
                   budget=MAX_EXPANDED_INTERVALS):
    """Expand weekly wall-clock rules to UTC intervals near the window.

    Occurrences are generated per local calendar date, so a 09:00 rule
    keeps 09:00 local across DST while its UTC instant moves. An
    occurrence that cannot overlap the window under any fold reading
    is skipped without applying gap/fold policy, so a spring-forward
    Sunday outside the search range cannot fail the request.  The
    relevance bounds already span both fold readings and both gap
    shift directions, so no extra slack day is added: an occurrence
    wholly outside the window is clipped, never an error.
    """
    if not rules:
        return []
    # Local dates that could touch the window, with two days of slack
    # for zone offsets up to +14/-12 and whole-day skips.
    # Overflow direction matters: a window at the top of the calendar
    # in a positive-offset zone has local dates past date.max, and
    # clamping that to date.min would span all of history.
    def _local_date(moment):
        try:
            return moment.astimezone(zone).date()
        except OverflowError:
            return date.max if moment.year > 5000 else date.min

    try:
        first_date = _local_date(window_start) - timedelta(days=2)
    except OverflowError:
        first_date = date.min
    try:
        last_date = _local_date(window_end) + timedelta(days=2)
    except OverflowError:
        last_date = date.max
    # Reject expansion bombs before resolving any occurrence.  The
    # lower bound counts only occurrences that must fall in the date
    # span (minus the two slack dates at each end), so it never
    # rejects a request whose relevant expansion fits the budget;
    # the exact relevant count is still checked by the caller.
    span_days = (last_date - first_date).days + 1
    lower_bound = len(rules) * max(0, (span_days - 4) // 7)
    if lower_bound > budget:
        raise SlotwiseError(
            "too_many",
            "weekly expansion exceeds the interval limit",
            "participants",
        )
    by_weekday = {}
    for rule in rules:
        by_weekday.setdefault(rule[0], []).append(rule)
    intervals = []
    slack = timedelta(minutes=buffer_minutes)

    def consider(day, shift_days):
        # shift_days != 0 only for occurrences whose local date falls
        # just outside year 1..9999: the same weekday one week inside
        # the calendar is resolved instead and moved back by a week,
        # so an occurrence whose instant lands in the window is not
        # silently dropped at the calendar edge.
        shift = timedelta(days=shift_days)
        for weekday, (sh, sm), (eh, em), rule_path in by_weekday.get(day.weekday(), ()):
            naive_start = datetime.combine(day, time(sh, sm))
            naive_end = datetime.combine(day, time(eh, em))
            # Bounds under both fold readings: if even the widest
            # reading misses the window, policy never applies.  A
            # gap-shifted endpoint lands between its two fold
            # readings, so these bounds need no extra slack.
            # Both endpoints: a gap shift can move the start past
            # the end's readings (and vice versa), so the relevance
            # span covers every reading of both.  Buffer can pull an
            # occurrence just outside the window into it, so
            # relevance includes the buffer reach.
            readings = []
            for naive in (naive_start, naive_end):
                for fold in (0, 1):
                    reading = _reading(naive, zone, fold)
                    if shift and reading not in (_MIN_INSTANT, _MAX_INSTANT):
                        try:
                            reading = reading - shift
                        except OverflowError:
                            reading = (_MAX_INSTANT if shift_days < 0
                                       else _MIN_INSTANT)
                    readings.append(reading)
            approx_lo, approx_hi = min(readings), max(readings)
            try:
                irrelevant = (
                    approx_hi + slack <= window_start
                    or approx_lo - slack >= window_end
                )
            except OverflowError:
                irrelevant = False
            if irrelevant:
                continue
            start = resolve_local(
                naive_start, zone, gap_policy, ambiguity_policy, rule_path
            )
            end = resolve_local(
                naive_end, zone, gap_policy, ambiguity_policy, rule_path
            )
            if shift:
                try:
                    start, end = start - shift, end - shift
                except OverflowError:
                    raise SlotwiseError(
                        "out_of_range",
                        "weekly occurrence is outside the "
                        "representable range",
                        rule_path,
                    ) from None
            if end <= start:
                # A gap shift can collapse an occurrence whose start
                # is in the gap and whose end is after it (e.g.
                # 02:30-03:30 shifted forward to 03:30-03:30).
                # Silently dropping it would invent free time, so
                # refuse it like a collapsed one-off interval --
                # unless the collapsed point lies wholly outside
                # the window, where clipping applies instead.
                if _collapsed_touches_window(
                        end, start, slack, window_start, window_end):
                    raise SlotwiseError(
                        "invalid_interval",
                        "weekly occurrence collapses under the gap policy; "
                        "choose the other shift direction or move the rule",
                        rule_path,
                    )
                continue
            intervals.append((start, end))
            if len(intervals) > budget:
                raise SlotwiseError(
                    "too_many",
                    "weekly expansion exceeds the interval limit",
                    "participants",
                )
    day = first_date
    while True:
        consider(day, 0)
        if day == last_date:
            break
        day += timedelta(days=1)
    # Occurrences on local dates just outside the representable
    # calendar can still land inside an edge window (a Sunday-night
    # rule in New York on the last day of year 0, a Saturday rule in
    # Kiritimati on the first day of year 10000).
    if first_date == date.min:
        for back in (2, 1):
            consider(date.min + timedelta(days=7 - back), 7)
    if last_date == date.max:
        for forward in (1, 2):
            consider(date.max - timedelta(days=7 - forward), -7)
    return intervals

def solve(request):
    """Validate ``request`` (a decoded JSON object) and find slots."""
    _require_object(request, None)
    _reject_unknown(request, _TOP_KEYS, "")

    window = _require_object(request.get("window"), "window")
    _reject_unknown(window, {"start", "end"}, "window")
    for key in ("start", "end"):
        if key not in window:
            raise SlotwiseError(
                "missing_field", f"window.{key} is required", f"window.{key}"
            )
    window_start = parse_instant(window["start"], "window.start")
    window_end = parse_instant(window["end"], "window.end")
    if window_end <= window_start:
        raise SlotwiseError(
            "invalid_window", "window end must be after start", "window"
        )
    if window_end - window_start > timedelta(days=MAX_WINDOW_DAYS):
        raise SlotwiseError(
            "window_too_large",
            f"window exceeds {MAX_WINDOW_DAYS} days",
            "window",
        )

    duration = _int_field(request, "duration_minutes", "", 1, 7 * 24 * 60)
    granularity = _int_field(request, "granularity_minutes", "", 1, 24 * 60, 15)
    buffer_minutes = _int_field(request, "buffer_minutes", "", 0, 24 * 60, 0)
    max_results = _int_field(request, "max_results", "", 1, 100, 10)
    gap_policy = _policy_field(request, "gap_policy", _GAP_POLICIES)
    ambiguity_policy = _policy_field(
        request, "ambiguity_policy", _AMBIGUITY_POLICIES
    )

    if "participants" not in request:
        raise SlotwiseError(
            "missing_field", "participants is required", "participants"
        )
    people = _require_list(
        request["participants"], "participants",
        MAX_PARTICIPANTS, "participants",
    )
    if not people:
        raise SlotwiseError(
            "empty_participants",
            "at least one participant is required",
            "participants",
        )

    # Expansion-bomb precheck, before parsing any interval: count
    # busy entries plus a lower bound on weekly occurrences.  The
    # lower bound never rejects a request that fits the exact limit,
    # but a 50-person x 50-rule x 366-day bomb is refused here
    # instead of after resolving most of it.
    window_days = (window_end - window_start).days
    weekly_lower = max(0, (window_days - 2) // 7)
    lower_bound = 0
    for person in people:
        if isinstance(person, dict):
            busy_raw = person.get("busy", [])
            weekly_raw = person.get("weekly", [])
            if isinstance(busy_raw, list):
                lower_bound += len(busy_raw)
            if isinstance(weekly_raw, list):
                lower_bound += len(weekly_raw) * weekly_lower
    if lower_bound > MAX_EXPANDED_INTERVALS:
        raise SlotwiseError(
            "too_many", "expanded intervals exceed the limit", "participants"
        )

    parsed_people = []
    seen_names = set()
    total_expanded = 0
    for i, person in enumerate(people):
        path = f"participants[{i}]"
        _require_object(person, path)
        _reject_unknown(person, _PARTICIPANT_KEYS, path)
        name = person.get("name")
        if not isinstance(name, str) or not name or len(name) > MAX_NAME_LENGTH:
            raise SlotwiseError(
                "invalid_name",
                f"name must be a string of 1-{MAX_NAME_LENGTH} characters",
                f"{path}.name",
            )
        if any(
            ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F
            or 0xD800 <= ord(ch) <= 0xDFFF
            or ord(ch) in (0x2028, 0x2029, 0xFEFF)
            or (unicodedata.category(ch) == "Cf"
                and ord(ch) not in (0x200C, 0x200D))
            for ch in name
        ):
            raise SlotwiseError(
                "invalid_name", "name contains control characters", f"{path}.name"
            )
        if name != name.strip() or not any(
                unicodedata.category(ch)[0] in "LNSP" for ch in name):
            # A name that is only whitespace/invisible marks, or that
            # differs from another only by edge whitespace, cannot be
            # told apart in the output it keys.
            raise SlotwiseError(
                "invalid_name",
                "name must contain a visible character and no "
                "leading or trailing whitespace",
                f"{path}.name",
            )
        # Uniqueness is judged after NFC normalisation, so the same
        # visible name in composed and decomposed form collides.
        name_key = unicodedata.normalize("NFC", name)
        if name_key in seen_names:
            raise SlotwiseError(
                "duplicate_name", "duplicate participant name",
                f"{path}.name",
            )
        seen_names.add(name_key)
        if "tz" not in person:
            raise SlotwiseError(
                "missing_field", "tz is required", f"{path}.tz"
            )
        zone = load_zone(person["tz"], f"{path}.tz")
        busy = _busy_intervals(
            person, zone, gap_policy, ambiguity_policy, path,
            window_start, window_end, buffer_minutes,
        )
        rules = _weekly_rules(person, path)
        weekly = _expand_weekly(
            rules, zone, window_start, window_end, gap_policy,
            ambiguity_policy, buffer_minutes=buffer_minutes,
            budget=MAX_EXPANDED_INTERVALS - total_expanded - len(busy),
        )
        total_expanded += len(busy) + len(weekly)
        if total_expanded > MAX_EXPANDED_INTERVALS:
            raise SlotwiseError(
                "too_many", "expanded intervals exceed the limit", "participants"
            )
        blocked = merge(clip(
            expand(busy + weekly, buffer_minutes), window_start, window_end
        ))
        # Near-miss reporting counts actual busy minutes, not the
        # buffer-inflated blocked span.
        busy_in_window = merge(clip(busy + weekly, window_start, window_end))
        parsed_people.append(
            {"name": name, "tz": person["tz"], "zone": zone,
             "blocked": blocked, "busy_in_window": busy_in_window}
        )

    everyone_busy = merge(
        [interval for p in parsed_people for interval in p["blocked"]]
    )
    free = subtract(window_start, window_end, everyone_busy)

    slots = []
    needed = timedelta(minutes=duration)
    for lo, hi in free:
        try:
            cursor = align_up(lo, granularity)
        except OverflowError:
            continue  # next aligned start is past year 9999
        # Compare durations instead of adding to cursor: at the
        # calendar edge cursor + needed can overflow even when the
        # answer is simply "does not fit".
        while needed <= hi - cursor and len(slots) < max_results:
            slot_end = cursor + needed
            slots.append((cursor, slot_end))
            if len(slots) >= max_results or slot_end >= hi:
                break
            # Next option starts no earlier than this slot ends, so
            # alternatives are distinct meetings, not minute-shifts.
            try:
                cursor = align_up(slot_end, granularity)
            except OverflowError:
                break
        if len(slots) >= max_results:
            break

    result = {
        "slots": [
            {
                "start": format_instant(start),
                "end": format_instant(end),
                "local": {
                    p["name"]: {
                        "tz": p["tz"],
                        "start": format_local(start, p["zone"]),
                        "end": format_local(end, p["zone"]),
                    }
                    for p in parsed_people
                },
            }
            for start, end in slots
        ]
    }
    if not slots:
        result["near_miss"] = _near_miss(
            free, parsed_people, duration, granularity,
            window_start, window_end,
        )
    return result


def _near_miss(free, parsed_people, duration, granularity,
               window_start, window_end):
    """Explain a no-slot answer instead of returning a bare empty list.

    ``missing_minutes`` is measured against the longest free stretch
    that remains after aligning its start to the granularity grid --
    the stretch a slot could actually use.  Measuring against the
    raw stretch could report 0 missing minutes for a window whose
    only free hour starts off-grid, which explains nothing.
    """
    longest = max(free, key=lambda iv: iv[1] - iv[0], default=None)
    longest_minutes = (
        (longest[1] - longest[0]).total_seconds() / 60.0 if longest else 0.0
    )
    aligned_minutes = 0.0
    for lo, hi in free:
        try:
            start = align_up(lo, granularity)
        except OverflowError:
            continue
        if start < hi:
            aligned_minutes = max(
                aligned_minutes, (hi - start).total_seconds() / 60.0
            )
    if not free:
        reason = "no_common_free_time"
    elif longest_minutes >= duration:
        reason = "granularity_alignment"
    else:
        reason = "insufficient_common_free_time"
    blockers = []
    for person in parsed_people:
        minutes = total_minutes(person["busy_in_window"])
        # A participant whose busy time sits outside the window but
        # whose buffer reaches into it still blocks the slot; list
        # them (with their actual in-window busy minutes, possibly
        # 0) instead of reporting an empty blocking list.
        if minutes > 0 or person["blocked"]:
            blockers.append(
                {"name": person["name"], "busy_minutes_in_window": _tidy(minutes)}
            )
    blockers.sort(key=lambda b: (-b["busy_minutes_in_window"], b["name"]))
    return {
        "reason": reason,
        "longest_common_free_minutes": _tidy(longest_minutes),
        "longest_aligned_free_minutes": _tidy(aligned_minutes),
        "missing_minutes": _tidy(max(0.0, duration - aligned_minutes)),
        "window_minutes": _tidy(
            (window_end - window_start).total_seconds() / 60.0
        ),
        "blocking": blockers,
    }
def _tidy(value):
    return int(value) if float(value).is_integer() else value
