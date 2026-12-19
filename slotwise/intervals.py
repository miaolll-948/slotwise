"""Half-open interval algebra on UTC instants.

Every interval is ``[start, end)``: the start minute is busy, the end
minute is free again. That convention is what makes back-to-back
meetings compose without phantom gaps or double-counted minutes, and
every function here preserves it. Inputs may be unsorted, overlapping,
duplicated, or partly outside the window; outputs are sorted, merged,
and clipped.
"""

from datetime import datetime, timedelta, timezone

UTC = timezone.utc
_MIN = datetime.min.replace(tzinfo=UTC)
_MAX = datetime.max.replace(tzinfo=UTC)


def clip(intervals, start, end):
    """Keep only the parts of ``intervals`` inside ``[start, end)``."""
    out = []
    for lo, hi in intervals:
        lo, hi = max(lo, start), min(hi, end)
        if lo < hi:
            out.append((lo, hi))
    return out


def merge(intervals):
    """Sort and coalesce overlapping or touching intervals."""
    merged = []
    for lo, hi in sorted(intervals):
        if lo >= hi:
            continue
        if merged and lo <= merged[-1][1]:
            if hi > merged[-1][1]:
                merged[-1] = (merged[-1][0], hi)
        else:
            merged.append((lo, hi))
    return merged


def expand(intervals, buffer_minutes):
    """Widen each interval by the buffer on both sides, clamped.

    Clamping instead of overflowing matters at the edges of the
    representable calendar: a busy block ending in year 9999 with a
    buffer must not raise OverflowError.
    """
    if not buffer_minutes:
        return list(intervals)
    delta = timedelta(minutes=buffer_minutes)
    out = []
    for lo, hi in intervals:
        try:
            new_lo = lo - delta
        except OverflowError:
            new_lo = _MIN
        try:
            new_hi = hi + delta
        except OverflowError:
            new_hi = _MAX
        out.append((new_lo, new_hi))
    return out


def subtract(start, end, busy):
    """Free intervals inside ``[start, end)`` given merged busy list."""
    free = []
    cursor = start
    for lo, hi in busy:
        if hi <= cursor:
            continue
        if lo > cursor:
            free.append((cursor, min(lo, end)))
        cursor = max(cursor, hi)
        if cursor >= end:
            return free
    if cursor < end:
        free.append((cursor, end))
    return free


def total_minutes(intervals):
    return sum((hi - lo).total_seconds() for lo, hi in intervals) / 60.0


def align_up(moment, granularity_minutes):
    """Round a moment up to the next granularity step since the epoch.

    Alignment is anchored to the Unix epoch in UTC, so a 15-minute
    granularity always means :00/:15/:30/:45 UTC regardless of where
    the search window starts. A moment already on a step stays put,
    including one carrying microseconds only if it is exact.
    """
    step = granularity_minutes * 60
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    # Integer arithmetic only: float seconds would lose microseconds
    # far from the epoch.
    delta = moment - epoch
    whole = delta.days * 86400 + delta.seconds
    if delta.microseconds:
        whole += 1  # any fraction rounds up to the next whole second
        remainder = whole % step
        if remainder == 0:
            return epoch + timedelta(seconds=whole)
        return epoch + timedelta(seconds=whole + (step - remainder))
    remainder = whole % step
    if remainder == 0:
        return moment
    return epoch + timedelta(seconds=whole + (step - remainder))
