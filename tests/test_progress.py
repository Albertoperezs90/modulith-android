"""Tests for the ``progress`` module."""

from __future__ import annotations

import io
import unittest

from modulith_android.progress import Progress


class _FakeTTY(io.StringIO):
    """``StringIO`` subclass that pretends to be a TTY for color testing."""

    def __init__(self, *, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:  # noqa: D401 — match TextIO contract
        return self._tty


class ProgressTest(unittest.TestCase):
    def test_step_writes_full_line_with_phase_counter(self):
        buf = _FakeTTY(tty=False)
        progress = Progress(total=3, quiet=False, stream=buf)
        progress.step("foo")
        self.assertEqual(buf.getvalue(), "[1/3] foo\n")

    def test_step_with_suffix_appends_after_label(self):
        buf = _FakeTTY(tty=False)
        progress = Progress(total=3, quiet=False, stream=buf)
        progress.step("foo", suffix="- 5 items")
        self.assertEqual(buf.getvalue(), "[1/3] foo - 5 items\n")

    def test_step_counter_increments_across_calls(self):
        buf = _FakeTTY(tty=False)
        progress = Progress(total=2, quiet=False, stream=buf)
        progress.step("a")
        progress.step("b")
        self.assertEqual(buf.getvalue(), "[1/2] a\n[2/2] b\n")

    def test_finish_writes_done_line(self):
        buf = _FakeTTY(tty=False)
        progress = Progress(total=1, quiet=False, stream=buf)
        progress.finish()
        output = buf.getvalue()
        self.assertTrue(output.startswith("✓ done in "))
        self.assertTrue(output.endswith("s\n"))

    def test_quiet_silences_step_and_finish(self):
        buf = _FakeTTY(tty=False)
        progress = Progress(total=2, quiet=True, stream=buf)
        progress.step("foo")
        progress.step("bar", suffix="- 9 things")
        progress.finish()
        self.assertEqual(buf.getvalue(), "")

    def test_ansi_codes_present_when_isatty_true(self):
        buf = _FakeTTY(tty=True)
        progress = Progress(total=1, quiet=False, stream=buf)
        progress.step("foo")
        progress.finish()
        output = buf.getvalue()
        # Dim-cyan prefix wraps the [1/1] phase counter, green wraps the check.
        self.assertIn("\x1b[2;36m[1/1]\x1b[0m foo", output)
        self.assertIn("\x1b[32m✓\x1b[0m done in ", output)

    def test_ansi_codes_absent_when_isatty_false(self):
        buf = _FakeTTY(tty=False)
        progress = Progress(total=1, quiet=False, stream=buf)
        progress.step("foo")
        progress.finish()
        output = buf.getvalue()
        self.assertNotIn("\x1b[", output)

    def test_stream_without_isatty_attribute_skips_color(self):
        # Some stream-like objects don't implement isatty() at all.
        class BareStream:
            def __init__(self) -> None:
                self.buf: list[str] = []

            def write(self, s: str) -> int:
                self.buf.append(s)
                return len(s)

            def flush(self) -> None:
                pass

        stream = BareStream()
        progress = Progress(total=1, quiet=False, stream=stream)  # type: ignore[arg-type]
        progress.step("foo")
        self.assertEqual("".join(stream.buf), "[1/1] foo\n")


if __name__ == "__main__":
    unittest.main()
