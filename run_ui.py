"""Launch the RegWatch review workspace (FastAPI + server-sent events).

    python run_ui.py                       # http://127.0.0.1:8765, history kept
    python run_ui.py --port 9000
    python run_ui.py --reset               # demo mode: empty out/ at every scan
    python run_ui.py --host 0.0.0.0        # inside a container, behind a proxy

Environment variables (see .env.example): REGWATCH_OUT, REGWATCH_REVIEWER,
REGWATCH_RESET_ON_SCAN, REGWATCH_USE_LLM, ANTHROPIC_API_KEY, REGWATCH_MODEL,
TAVILY_API_KEY.
"""

from __future__ import annotations

import argparse
import os


def main() -> None:
    ap = argparse.ArgumentParser(description="RegWatch review workspace")
    ap.add_argument("--host", default=os.environ.get("REGWATCH_HOST", "127.0.0.1"),
                    help="interface to bind (default 127.0.0.1: local only)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("REGWATCH_PORT", "8765")))
    ap.add_argument("--reset", action="store_true",
                    help="demo mode: delete tasks, audit log and ledger at every scan")
    ap.add_argument("--reload", action="store_true", help="auto-reload on code changes (dev)")
    args = ap.parse_args()

    if args.reset:
        os.environ["REGWATCH_RESET_ON_SCAN"] = "1"

    import uvicorn

    uvicorn.run("ui.server:app", host=args.host, port=args.port, reload=args.reload,
                log_level="info", proxy_headers=True)


if __name__ == "__main__":
    main()
