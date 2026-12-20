"""Strict JSON decoding for requests.

Python's ``json`` module is permissive in ways that bite: it accepts
``NaN`` and ``Infinity``, keeps the last of duplicate keys, and parses
integers with a hundred thousand digits. A request that two parsers
read differently is a wrong meeting waiting to happen, so Slotwise
rejects all three, plus BOMs, invalid UTF-8, lone surrogates, and
nesting deep enough to threaten the recursion limit.
"""

import json

from .errors import SlotwiseError

MAX_BODY_BYTES = 1024 * 1024
MAX_DEPTH = 100
MAX_INT_DIGITS = 19


def _no_duplicates(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            # SlotwiseError bounds and escapes the key in the message.
            raise SlotwiseError(
                "duplicate_key", f"duplicate JSON key: {key}"
            )
        obj[key] = value
    return obj


def _no_constants(name):
    raise SlotwiseError(
        "invalid_json", f"{name} is not valid JSON in a Slotwise request"
    )


def _bounded_int(text):
    if len(text.lstrip("-")) > MAX_INT_DIGITS:
        raise SlotwiseError("invalid_json", "integer literal is too large")
    return int(text)


def _finite_float(text):
    if len(text) > 400:
        raise SlotwiseError("invalid_json", "number literal is too large")
    value = float(text)
    if value != value or value in (float("inf"), float("-inf")):
        raise SlotwiseError("invalid_json", "number is outside the finite range")
    return value


def _check_depth(value, depth=0):
    if depth > MAX_DEPTH:
        raise SlotwiseError("invalid_json", "JSON nesting is too deep")
    if isinstance(value, dict):
        for key, item in value.items():
            if any(0xD800 <= ord(ch) <= 0xDFFF for ch in key):
                raise SlotwiseError(
                    "invalid_json", "string contains a lone surrogate"
                )
            _check_depth(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_depth(item, depth + 1)
    elif isinstance(value, str):
        if any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
            raise SlotwiseError(
                "invalid_json", "string contains a lone surrogate"
            )


def decode_request(raw):
    """Decode request bytes to a Python object, or raise SlotwiseError."""
    if len(raw) > MAX_BODY_BYTES:
        raise SlotwiseError(
            "body_too_large",
            f"request exceeds {MAX_BODY_BYTES} bytes",
        )
    if raw.startswith(b"\xef\xbb\xbf"):
        raise SlotwiseError("invalid_json", "BOM is not allowed in JSON input")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SlotwiseError(
            "invalid_encoding", "request is not valid UTF-8"
        ) from None
    if not text.strip():
        raise SlotwiseError("empty_input", "request is empty")
    try:
        value = json.loads(
            text,
            object_pairs_hook=_no_duplicates,
            parse_constant=_no_constants,
            parse_int=_bounded_int,
            parse_float=_finite_float,
        )
    except SlotwiseError:
        raise
    except json.JSONDecodeError as exc:
        raise SlotwiseError(
            "invalid_json",
            f"request is not valid JSON "
            f"(line {exc.lineno}, column {exc.colno})",
        ) from None
    except (ValueError, RecursionError):
        raise SlotwiseError(
            "invalid_json", "request is not valid JSON"
        ) from None
    _check_depth(value)
    return value
