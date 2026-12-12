"""One live line at the bottom of the `serve` terminal: the countdown to the next scrape.

Anything else printed (scrape errors, uvicorn's warnings, the reloader) clears the line first and
the line is drawn again on the next tick, so log output never runs into it. Only in a real
terminal: when output goes to a file or a pipe, nothing changes."""
import atexit
import sys
import threading
import time

CLEAR = "\r\033[K"
_lock = threading.RLock()
_term = None            # the real stdout, once install() took over
_shown = False          # the live line is on screen right now
_line_start = True      # the last thing printed ended its line (never draw over half a line)


class _Clearing:
    """sys.stdout / sys.stderr: clears the live line before anything else is written."""

    def __init__(self, stream):
        self._s = stream

    def write(self, s):
        global _shown, _line_start
        with _lock:
            if _shown and s:
                _term.write(CLEAR)
                _term.flush()
                _shown = False
            n = self._s.write(s)
            if s:
                _line_start = s.endswith("\n")
            return n

    def __getattr__(self, name):
        return getattr(self._s, name)


def install(out=None, err=None):
    """Take over stdout/stderr (call before uvicorn sets up its logging). False when not a terminal."""
    global _term
    out, err = out or sys.stdout, err or sys.stderr
    if _term is not None or not out.isatty():
        return False
    _term = out
    sys.stdout, sys.stderr = _Clearing(out), _Clearing(err)
    atexit.register(_clear)
    return True


def draw(text):
    """Show text as the live line (empty: no line)."""
    global _shown
    with _lock:
        if _term is None or not _line_start:
            return
        _term.write(CLEAR + (f"\033[2m  {text}\033[0m" if text else ""))
        _term.flush()
        _shown = bool(text)


def run(text, every=1.0):
    """Redraw text() every second, forever (a daemon thread)."""
    while _term is not None:
        try:
            draw(text())
        except Exception:
            pass
        time.sleep(every)


def _clear():
    global _shown
    with _lock:
        if _shown:
            _term.write(CLEAR)
            _term.flush()
            _shown = False
