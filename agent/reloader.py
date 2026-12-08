"""The server picks up its own code changes: a commit (yours, a session's, the nightly fixer's) to any
agent/*.py restarts `python -m agent serve` in place, so it never keeps serving yesterday's code.

It waits until the edit has settled and every file still compiles (a half-saved file never takes the
server down), then until no request is in flight (a cover letter being drafted finishes first, up to
IDLE_WAIT), and re-runs the same command in the same process and terminal.
"""
import os
import sys
import threading
import time

from .config import ROOT

IDLE_WAIT = 300          # seconds to wait for running requests before restarting anyway
_busy = 0
_lock = threading.Lock()


def enter():
    global _busy
    with _lock:
        _busy += 1


def leave():
    global _busy
    with _lock:
        _busy -= 1


def _files():
    return sorted((ROOT / "agent").glob("*.py"))


def signature():
    return "|".join(f"{f.name}:{f.stat().st_mtime_ns}:{f.stat().st_size}" for f in _files())


def compiles():
    """None when every module parses, else the first error."""
    for f in _files():
        try:
            compile(f.read_text(), str(f), "exec")
        except SyntaxError as e:
            return f"{f.name}:{e.lineno}: {e.msg}"
    return None


def watch(every=10):
    started, broken = signature(), None
    while True:
        time.sleep(every)
        now = signature()
        if now in (started, broken):
            continue
        time.sleep(3)                      # an editor or git still writing
        if signature() != now:
            continue
        err = compiles()
        if err:
            print(f"\n  Code changed but doesn't compile ({err}); still running the old code.\n", flush=True)
            broken = now
            continue
        t0 = time.time()
        while _busy > 0 and time.time() - t0 < IDLE_WAIT:
            time.sleep(1)
        print("\n  Code changed: restarting the server with it.\n", flush=True)
        sys.stdout.flush()
        sys.stderr.flush()
        os.chdir(ROOT)
        os.execv(sys.executable, [sys.executable, "-m", "agent", "serve"])
