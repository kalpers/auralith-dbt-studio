"""Start dbt Studio: python webapp/run.py [port] [--open] (with the project's .venv)."""
import argparse
import json
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))


def listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def is_studio(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/project", timeout=3) as reply:
            return "seeds" in json.load(reply)
    except (OSError, ValueError, TypeError):
        return False


def open_when_ready(port: int):
    for _ in range(120):
        if listening(port):
            webbrowser.open(f"http://127.0.0.1:{port}")
            return
        time.sleep(0.25)


def main():
    parser = argparse.ArgumentParser(description="Start dbt Studio.")
    parser.add_argument("port", nargs="?", type=int, default=8000)
    parser.add_argument("--open", action="store_true", help="open the page in your browser")
    args = parser.parse_args()

    if not (HERE / "frontend" / "dist").is_dir():
        sys.exit("The page hasn't been built yet. Double-click \"Start dbt Studio.cmd\" to set it up.")
    if listening(args.port):
        if not is_studio(args.port):
            sys.exit(f"Another program is using port {args.port}. Close it and try again.")
        print("dbt Studio is already running.")
        if args.open:
            webbrowser.open(f"http://127.0.0.1:{args.port}")
        return
    if args.open:
        threading.Thread(target=open_when_ready, args=(args.port,), daemon=True).start()
    uvicorn.run("webapp.backend.main:create_app", factory=True, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
