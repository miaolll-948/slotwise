"""Command line interface.

Exit codes: 0 = solved (including "no slot exists", which is an
answer, not a failure); 2 = the request was refused, with a structured
JSON error on stderr; 64 = usage error. Stdout only ever carries the
result JSON, so the CLI pipes cleanly into other tools.
"""

import json
import sys

from .errors import SlotwiseError
from .jsonio import MAX_BODY_BYTES, decode_request
from .solver import solve

USAGE = """usage:
  python3 -m slotwise find <request.json | ->
  python3 -m slotwise demo
"""

DEMO_REQUEST = {
    "window": {"start": "2026-12-21T00:00:00Z", "end": "2026-12-22T00:00:00Z"},
    "duration_minutes": 60,
    "granularity_minutes": 15,
    "max_results": 3,
    "participants": [
        {
            "name": "Ana",
            "tz": "America/New_York",
            "busy": [{"start": "2026-12-21T00:00", "end": "2026-12-21T09:00"}],
            "weekly": [{"weekday": "MO", "start": "12:00", "end": "13:00"}],
        },
        {
            "name": "Bo",
            "tz": "Asia/Shanghai",
            "busy": [{"start": "2026-12-21T00:00", "end": "2026-12-21T18:00"}],
            "weekly": [],
        },
        {
            "name": "Cy",
            "tz": "Europe/Berlin",
            "busy": [{"start": "2026-12-21T00:00", "end": "2026-12-21T15:00"}],
            "weekly": [],
        },
    ],
}


def _emit(payload, stream):
    stream.write(json.dumps(payload, indent=2, ensure_ascii=True) + "\n")


def _read_input(source):
    if source == "-":
        return sys.stdin.buffer.read(MAX_BODY_BYTES + 1)
    try:
        with open(source, "rb") as handle:
            return handle.read(MAX_BODY_BYTES + 1)
    except OSError as exc:
        raise SlotwiseError(
            "unreadable_input", f"cannot read request file: {exc.strerror or exc}"
        ) from None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv == ["demo"]:
            _emit(solve(DEMO_REQUEST), sys.stdout)
            return 0
        if len(argv) == 2 and argv[0] == "find":
            request = decode_request(_read_input(argv[1]))
            _emit(solve(request), sys.stdout)
            return 0
        sys.stderr.write(USAGE)
        return 64
    except SlotwiseError as exc:
        _emit({"error": exc.to_dict()}, sys.stderr)
        return 2
    except BrokenPipeError:
        # The reader went away; that is not a solver failure.
        try:
            sys.stdout.close()
        except OSError:
            pass
        return 0
