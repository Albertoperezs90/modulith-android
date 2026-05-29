"""Phase-counter progress logging on stderr.

The tool used to run silently, leaving the user staring at a blank prompt
during a real (multi-second) run. ``Progress`` prints a single-line phase
counter per stage and a final ``done in Xs`` summary, all on stderr so the
JSON / HTML paths printed to stdout stay pipe-friendly.

Design constraints baked in here:

- **stderr only.** Output goes through an injectable ``stream`` so tests
  can capture it. The default is ``sys.stderr``.
- **`--quiet` suppresses every progress line.** Errors are unaffected
  because they live in the CLI's own ``print(..., file=sys.stderr)``
  paths, not in this module.
- **No `logging` dependency.** A tiny `stream.write()` + `flush()` pair
  is enough; bringing in `logging` would force callers to think about
  handlers / levels / propagation for one line each.
- **ANSI only on a TTY.** ``isatty()`` on the target stream gates the
  escape sequences. Non-TTY output (CI logs, piped to a file, ``2>err``)
  stays plain text.
- **Phase total is a hard count, not a guess.** The caller passes
  ``total=`` up-front so the ``[N/M]`` prefix is meaningful. Adding a
  new stage means bumping the constant in one place.
"""

from __future__ import annotations

import sys
import time
from typing import TextIO

# ANSI escape sequences. Kept inline rather than importing a colour
# library — five literals are cheaper than another transitive dep.
_DIM_CYAN = "\x1b[2;36m"
_GREEN = "\x1b[32m"
_RESET = "\x1b[0m"


class Progress:
    """Single-line phase counter for the analysis pipeline.

    Usage:

        progress = Progress(total=7, quiet=False)
        progress.step("reading modulith.toml")
        progress.step("parsing settings.gradle.kts", suffix="- 97 modules found")
        ...
        progress.finish()

    Each ``step`` call emits ``[N/M] <label>[ <suffix>]\\n`` on stderr.
    ``finish`` emits a checkmark line with the elapsed wall-clock time.
    """

    def __init__(
        self,
        total: int,
        *,
        quiet: bool = False,
        stream: TextIO | None = None,
    ) -> None:
        self._total = total
        self._quiet = quiet
        self._stream: TextIO = stream if stream is not None else sys.stderr
        self._current = 0
        self._start = time.monotonic()

    def step(self, label: str, suffix: str | None = None) -> None:
        """Bump the phase counter and emit a full progress line.

        ``label`` is the stage name. ``suffix`` is an optional trailing
        fragment (typically ``"- N foos"``) that callers append once the
        stage's quantitative result is known. Both are written together
        in one ``write()`` call so partial lines never linger in the
        buffer if the process is killed mid-stage.
        """
        self._current += 1
        if self._quiet:
            return
        prefix = f"[{self._current}/{self._total}]"
        if self._use_color():
            prefix = f"{_DIM_CYAN}{prefix}{_RESET}"
        line = f"{prefix} {label}"
        if suffix:
            line = f"{line} {suffix}"
        self._stream.write(line + "\n")
        self._stream.flush()

    def finish(self) -> None:
        """Emit the final ``done in Xs`` line. No-op when ``quiet``."""
        if self._quiet:
            return
        elapsed = time.monotonic() - self._start
        check = "✓"  # heavy check mark
        if self._use_color():
            check = f"{_GREEN}{check}{_RESET}"
        self._stream.write(f"{check} done in {elapsed:.1f}s\n")
        self._stream.flush()

    def _use_color(self) -> bool:
        isatty = getattr(self._stream, "isatty", None)
        if isatty is None:
            return False
        try:
            return bool(isatty())
        except Exception:
            return False
