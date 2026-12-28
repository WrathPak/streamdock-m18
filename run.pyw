"""Double-click / Startup entry point (no console window).

Runs as a small supervisor: it starts the service as a child process and restarts it if it
ever exits abnormally (crash, killed, Explorer/GPU-driver hiccup). Only a clean exit (tray
Quit, or "already running") stops it. So to reload code changes, just kill the process that
owns port 5560; the supervisor starts a fresh one within a few seconds.
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def child():
    import faulthandler

    from m18deck import paths
    faulthandler.enable(open(paths.LOGS / "fault.txt", "a", encoding="utf-8"), all_threads=True)
    try:
        from m18deck.__main__ import main
        main()
    except Exception:
        import traceback
        (paths.LOGS / "crash.txt").write_text(traceback.format_exc(), "utf-8")
        raise


def supervise():
    from m18deck import paths
    log = paths.LOGS / "supervisor.log"

    def note(msg):
        with open(log, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")

    exe = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.join(HERE, "run.pyw")]
    args = sys.argv[1:]
    fails = 0
    while True:
        started = time.time()
        p = subprocess.Popen([*exe, "--child", *args], cwd=HERE)
        args = ["--background"]  # a restart shouldn't pop the editor up again
        code = p.wait()
        if code == 0:
            note("service exited cleanly; supervisor stopping")
            return
        fails = 0 if time.time() - started > 300 else fails + 1
        delay = min(60, 3 * (fails + 1))
        note(f"service exited with code {code} after {time.time() - started:.0f}s; restarting in {delay}s")
        time.sleep(delay)


if "--uninstall" in sys.argv:
    from m18deck.setup import uninstall
    uninstall()
elif "--child" in sys.argv:
    child()
else:
    supervise()
