"""Command line interface.

Exit codes: 0 = solved (including "no slot exists", which is an
answer, not a failure); 2 = the request was refused, with a structured
JSON error on stderr; 64 = usage error; 1 = the result could not be
written (for example a full disk behind stdout). Stdout only ever
carries the result JSON, so the CLI pipes cleanly into other tools.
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
    # Flush inside main's error handling: a buffered write that only
    # fails at interpreter shutdown would surface as "Exception
    # ignored" with exit code 120, outside the documented contract.
    stream.flush()


def _read_input(source):
    if source == "-":
        try:
            return sys.stdin.buffer.read(MAX_BODY_BYTES + 1)
        except OSError as exc:
            raise SlotwiseError(
                "unreadable_input",
                f"cannot read request from stdin: {exc.strerror or exc}",
            ) from None
    try:
        with open(source, "rb") as handle:
            return handle.read(MAX_BODY_BYTES + 1)
    except OSError as exc:
        raise SlotwiseError(
            "unreadable_input", f"cannot read request file: {exc.strerror or exc}"
        ) from None


def _silence_streams():
    """Point stdout/stderr at /dev/null after a write failure.

    Buffered output that failed to flush is retried by the
    interpreter at shutdown, which reports "Exception ignored" and
    exits 120 -- outside the documented exit codes.  Redirecting the
    fds makes that final flush succeed harmlessly.
    """
    try:
        import os
        devnull = os.open(os.devnull, os.O_WRONLY)
        for stream in (sys.stdout, sys.stderr):
            try:
                os.dup2(devnull, stream.fileno())
            except (OSError, ValueError):
                pass
    except OSError:
        pass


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
        sys.stderr.flush()
        return 64
    except SlotwiseError as exc:
        try:
            _emit({"error": exc.to_dict()}, sys.stderr)
        except OSError:
            _silence_streams()
            return 1
        return 2
    except BrokenPipeError:
        # The reader went away; that is not a solver failure.
        _silence_streams()
        return 0
    except OSError:
        # The result could not be written (full disk, closed fd).
        _silence_streams()
        return 1
