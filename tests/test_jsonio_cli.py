import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from slotwise.cli import main
from slotwise.errors import SlotwiseError
from slotwise.jsonio import decode_request


class StrictJson(unittest.TestCase):
    def assert_refused(self, raw):
        with self.assertRaises(SlotwiseError, msg=repr(raw[:60])):
            decode_request(raw)

    def test_valid_json_passes(self):
        self.assertEqual(decode_request(b'{"a": [1, 2]}'), {"a": [1, 2]})

    def test_python_json_permissiveness_refused(self):
        self.assert_refused(b'{"a": NaN}')
        self.assert_refused(b'{"a": Infinity}')
        self.assert_refused(b'{"a": -Infinity}')
        self.assert_refused(b'{"a": 1e999}')          # overflows to inf
        self.assert_refused(b'{"a": 1, "a": 2}')      # duplicate key
        self.assert_refused(b'{"a": {"b": 1, "b": 2}}')
        self.assert_refused(b'{"a": ' + b'9' * 100 + b'}')  # huge int

    def test_malformed_refused(self):
        self.assert_refused(b"")
        self.assert_refused(b"   \n")
        self.assert_refused(b'{"a": 1,}')
        self.assert_refused(b"{'a': 1}")
        self.assert_refused(b'{"a": 1} {"b": 2}')
        self.assert_refused(b'\xef\xbb\xbf{"a": 1}')   # BOM
        self.assert_refused(b'{"a": "\xff"}')          # invalid UTF-8
        self.assert_refused(b'{"a": "\\ud800"}')       # lone surrogate
        self.assert_refused(b"[" * 500 + b"]" * 500)   # deep nesting
        self.assert_refused(b"x" * (1024 * 1024 + 1))  # oversized body


class Cli(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_demo_runs(self):
        code, out, _ = self.run_cli(["demo"])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["slots"])

    def test_find_from_file(self):
        request = {
            "window": {"start": "2026-12-21T00:00:00Z",
                       "end": "2026-12-21T12:00:00Z"},
            "duration_minutes": 30,
            "participants": [{"name": "Solo", "tz": "UTC", "busy": []}],
        }
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as handle:
            json.dump(request, handle)
            path = handle.name
        try:
            code, out, _ = self.run_cli(["find", path])
        finally:
            os.unlink(path)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["slots"][0]["start"],
                         "2026-12-21T00:00:00Z")

    def test_refusal_is_structured_without_traceback(self):
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as handle:
            handle.write('{"duration_minutes": true}')
            path = handle.name
        try:
            code, out, err = self.run_cli(["find", path])
        finally:
            os.unlink(path)
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertNotIn("Traceback", err)
        self.assertIn("error", json.loads(err))

    def test_missing_file_and_usage(self):
        code, _, err = self.run_cli(["find", "/nonexistent/nope.json"])
        self.assertEqual(code, 2)
        self.assertIn("error", json.loads(err))
        code, _, err = self.run_cli([])
        self.assertEqual(code, 64)
        self.assertIn("usage", err)
        code, _, _ = self.run_cli(["find"])
        self.assertEqual(code, 64)
        code, _, _ = self.run_cli(["frobnicate", "x"])
        self.assertEqual(code, 64)


if __name__ == "__main__":
    unittest.main()
