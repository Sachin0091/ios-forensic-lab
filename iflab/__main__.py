"""Start the GUI:  python -m iflab   (then open http://127.0.0.1:8765)"""
import argparse
import os
import sys
import threading
import time
import webbrowser

from . import APP_NAME, __version__, config


def _exit_with_parent():
    """The Mac app holds our stdin open; when it quits or crashes, stop running tools and exit too."""
    while sys.stdin.buffer.read(1024):
        pass
    from .jobs import MANAGER
    MANAGER.stop_all()
    time.sleep(0.5)
    os._exit(0)


def main():
    ap = argparse.ArgumentParser(prog="iflab", description=f"{APP_NAME} {__version__}")
    ap.add_argument("--port", type=int, default=config.PORT)
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser automatically")
    ap.add_argument("--data", help="folder for cases (default ~/iFLab-cases or $IFLAB_DATA)")
    ap.add_argument("--exit-with-parent", action="store_true",
                    help="stop when standard input closes (used by the Mac app)")
    args = ap.parse_args()
    if args.data:
        from pathlib import Path
        config.DATA_DIR = Path(args.data).expanduser()
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)

    from .web.app import app
    url = f"http://{config.HOST}:{args.port}/"
    print(f"\n  {APP_NAME} {__version__}\n  GUI:   {url}\n  Cases: {config.DATA_DIR}\n  Stop:  Ctrl+C\n", flush=True)
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    if args.exit_with_parent:
        threading.Thread(target=_exit_with_parent, daemon=True).start()
    # threaded so background jobs and page requests run together; loopback only
    app.run(host=config.HOST, port=args.port, debug=False, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
