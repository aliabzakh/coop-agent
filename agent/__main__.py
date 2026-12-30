"""python -m agent <command>

  scrape         pull new postings into the queue
  serve          run the local server + dashboard (http://127.0.0.1:8765)
  gmail-auth     connect Gmail (read-only) for verification codes
  tailor JOB_ID  build a tailored résumé for one job (it's then uploaded instead of the master)
  token          print the pairing token for the Chrome extension
  stats          counts by status
  rescore        re-rank queued/new jobs after you edit targets.yaml
  top N          reserve the N best queued jobs for the 3 am Claude in Chrome run (JSON)
  precheck [N] [--all]  read the pages of the top N queued jobs Blended doesn't take (--all: every system); skip the ones not open to you
  brief JOB_ID   everything needed to fill one job's form (tailored résumé path, work auth, saved answers)
  record JOB_ID ready|needs_you|skipped|applied "note" [--ask "question"]   save a Chrome-run outcome
  failures [H]   JSON report of what went wrong in the last H hours (default 24); the nightly fixer reads it
  harvest [N]    read the forms of the top N Greenhouse/Lever jobs into the question catalog (applies to nothing)
  harvest --reclassify   re-check the question bank after editing rules or profile.yaml
  selfanswer [--redo]    Claude answers the question bank and open "Needs you" questions from your profile
  rejections [--redo]    read Gmail for rejection emails and mark those jobs Rejected (--redo reads every email again)
"""
import os
import pathlib
import sys

# Started with the system Python instead of the project's virtual environment (so uvicorn,
# fastapi etc. are missing)? Re-run the same command with .venv's Python.
_ROOT = pathlib.Path(__file__).resolve().parent.parent
_VENV_PY = _ROOT / ".venv" / "bin" / "python"
if sys.prefix == sys.base_prefix and _VENV_PY.exists() and not os.environ.get("COOP_AGENT_NO_VENV_SWITCH"):
    os.environ["COOP_AGENT_NO_VENV_SWITCH"] = "1"     # never loop
    os.chdir(_ROOT)
    os.execv(str(_VENV_PY), [str(_VENV_PY), "-m", "agent", *sys.argv[1:]])


def stop_with_app(every=2):
    """Stop the server when the Mac app that started it is gone (force-quit, crashed), so none is left
    running with nothing to stop it. A normal Quit stops the server itself."""
    import signal
    import threading
    import time

    def watch():
        while os.getppid() != 1:       # 1: the app died and launchd adopted this process
            time.sleep(every)
        os.kill(os.getpid(), signal.SIGTERM)
    threading.Thread(target=watch, daemon=True).start()


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    if cmd == "scrape":
        from . import scrape
        scrape.run()
    elif cmd == "serve":
        import uvicorn
        from .config import token
        os.environ["COOP_AGENT_SERVING"] = "1"     # the server restarts itself when its code changes
        from . import statusline
        statusline.install()                       # the live "Next scrape in" line at the bottom of this terminal
        port = int(os.environ.get("COOP_AGENT_PORT") or 8765)     # the extension only talks to 8765; others are for testing
        if os.environ.get("COOP_AGENT_APP"):       # started by Co-op Agent.app (mac/): output goes to its log file
            stop_with_app()
            print(f"  Dashboard: http://127.0.0.1:{port}", flush=True)
        else:
            print(f"\n  Dashboard:     http://127.0.0.1:{port}\n  Pairing token: {token()}\n")
        uvicorn.run("agent.server:app", host="127.0.0.1", port=port, log_level="warning")
    elif cmd == "gmail-auth":
        from .gmail_codes import authorize
        authorize()
    elif cmd == "tailor":
        from . import db, tailor
        job = db.get_job(sys.argv[2])
        print(tailor.tailor(job, job.get("jd") or job["title"], force=True))
    elif cmd == "token":
        from .config import token
        print(token())
    elif cmd == "stats":
        from . import db
        with db.conn() as c:
            for s, n in c.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status"):
                print(f"{s:12} {n}")
    elif cmd == "harvest":
        from . import db, harvest
        if len(sys.argv) > 2 and sys.argv[2] == "--reclassify":
            print(f"re-checked {harvest.reclassify()} question types against the current rules")
        elif len(sys.argv) > 3 and sys.argv[2] == "--file":
            job = db.get_job(sys.argv[4]) if len(sys.argv) > 4 else None
            print(harvest.record(job or {"company": "manual", "locations": []}, harvest.from_text(sys.argv[3])))
        else:
            harvest.run(int(sys.argv[2]) if len(sys.argv) > 2 else 150)
    elif cmd in ("top", "brief", "job", "release", "record", "precheck", "accounts", "check"):
        from . import chrome_run
        chrome_run.main(cmd, sys.argv[2:])
    elif cmd == "failures":
        from . import fixer
        fixer.main(sys.argv[2:])
    elif cmd == "selfanswer":
        import json
        from . import selfanswer
        print(json.dumps(selfanswer.run(redo="--redo" in sys.argv), indent=2))
    elif cmd == "rejections":
        import json
        from . import outcomes
        print(json.dumps(outcomes.scan(redo="--redo" in sys.argv), indent=2))
    elif cmd == "rescore":
        from .score import rescore_all
        kept, dropped = rescore_all()
        print(f"rescored {kept}, filtered out {dropped}")
    else:
        print(__doc__)


main()
