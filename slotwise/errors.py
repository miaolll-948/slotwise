"""Structured errors: every refusal names the field that caused it."""

_MAX_ERROR_TEXT = 240


def _safe_text(value):
    """Bound and escape text before it can reach a terminal or log.

    Error messages may mention a field supplied by the caller.  That
    field can be enormous, contain control characters, or contain a
    lone surrogate (when ``solve`` is called directly rather than via
    strict JSON decoding).  None of those may turn a structured
    refusal into an unbounded or unencodable stderr write.
    """
    text = str(value)
    out = []
    for ch in text[:_MAX_ERROR_TEXT]:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            out.append(f"\\u{code:04x}")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\x{code:02x}")
        else:
            out.append(ch)
    if len(text) > _MAX_ERROR_TEXT:
        out.append("... [truncated]")
    return "".join(out)


class SlotwiseError(Exception):
    """An input problem the caller can fix. Never a crash.

    ``code`` is a stable machine-readable tag, ``path`` points at the
    offending field (``participants[1].busy[0].end``), and ``message``
    is a human sentence that does not echo unbounded user input.
    """

    def __init__(self, code, message, path=None):
        self.code = _safe_text(code)
        self.message = _safe_text(message)
        self.path = None if path is None else _safe_text(path)
        super().__init__(self.message)

    def to_dict(self):
        out = {"code": self.code, "message": self.message}
        if self.path is not None:
            out["path"] = self.path
        return out
