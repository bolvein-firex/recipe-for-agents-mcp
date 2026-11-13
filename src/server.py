#!/usr/bin/env python3
"""Run the server. Python 3.10+, standard library only.

  curl -sO https://recipeforagents.com/data/mcp-server.json
  python3 src/server.py --data mcp-server.json --port 8000
  # MCP endpoint: http://127.0.0.1:8000/mcp-server   (the hosted one: https://recipeforagents.com/mcp-server)
  python3 src/server.py --data mcp-server.json --check    # load the data and run the self-check
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import recipeforagents  # noqa: E402
from mcp_http import serve  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True, help="the published data file (https://recipeforagents.com/data/mcp-server.json)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8782)
    ap.add_argument("--usage", help="optional JSON file for per-day tool-call counters")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    server, data = recipeforagents.make_server(args.data, args.usage)
    problems = recipeforagents.self_check(data)
    for p in problems:
        print(f"self-check: {p}", file=sys.stderr)
    if args.check:
        print(f"{len(server.tools)} tools, {data.get()['raw'].get('counts')}, {len(problems)} problem(s)")
        return 1 if problems else 0
    serve(server, args.host, args.port, "/mcp-server")
    return 0


if __name__ == "__main__":
    sys.exit(main())
