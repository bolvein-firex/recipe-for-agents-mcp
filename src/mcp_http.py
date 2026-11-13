"""Minimal, dependency-free MCP server over Streamable HTTP (Python standard library only).

Dual-era, per the MCP specification:
  * modern (2026-07-28): stateless; every request carries `_meta` with the protocol version and client capabilities,
    mirrored in the MCP-Protocol-Version / Mcp-Method / Mcp-Name headers; `server/discover`; results carry
    `resultType`; list results carry `ttlMs` + `cacheScope`.
  * legacy (2024-11-05 .. 2025-11-25): `initialize` handshake. No session id is minted (allowed: sessions are
    optional), so every request is served on its own and any number of server processes could answer.

Read-only tools only: no sampling, elicitation, subscriptions or server-initiated messages. Responses are a single
JSON object (`application/json`), or one SSE event when the client accepts only `text/event-stream`.

The process sits behind nginx (rate limits, body size, TLS) and binds to 127.0.0.1. It keeps no client data: no
addresses, no arguments; only per-day counters of tool calls (ToolServer.usage_path).
"""
from __future__ import annotations

import base64
import html
import json
import os
import re
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

MODERN_VERSIONS = ["2026-07-28"]
LEGACY_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
ALL_VERSIONS = MODERN_VERSIONS + LEGACY_VERSIONS
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CAPS = "io.modelcontextprotocol/clientCapabilities"
META_SERVER = "io.modelcontextprotocol/serverInfo"

# JSON-RPC / MCP error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
HEADER_MISMATCH = -32020
UNSUPPORTED_VERSION = -32022

MAX_BODY = 64 * 1024
MAX_CONCURRENT = 12
LIST_TTL_MS = 3_600_000


class ToolError(Exception):
    """A tool could not answer (bad argument, nothing found): reported as a tool result with isError, not a
    protocol error, so the model can read the message and try again."""


class RpcError(Exception):
    def __init__(self, code: int, message: str, http_status: int = 200, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.data = data


class Tool:
    def __init__(self, name: str, title: str, description: str, schema: dict, fn: Callable[[dict], Any]):
        self.name = name
        self.title = title
        self.description = description
        self.schema = schema
        self.fn = fn

    def definition(self) -> dict:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.schema,
            "annotations": {"title": self.title, "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        }


def check_args(schema: dict, args: Any) -> dict:
    """Validates call arguments against the small JSON Schema subset the tools use (object, string, integer,
    boolean, array of strings, enum, min/max, minLength/maxLength, maxItems, required, additionalProperties false)."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise RpcError(INVALID_PARAMS, "arguments must be an object")
    props = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in args or args[key] in (None, ""):
            raise RpcError(INVALID_PARAMS, f"missing required argument: {key}")
    out: dict = {}
    for key, value in args.items():
        spec = props.get(key)
        if spec is None:
            if schema.get("additionalProperties") is False:
                raise RpcError(INVALID_PARAMS, f"unknown argument: {key} (accepted: {', '.join(props) or 'none'})")
            continue
        if value is None:
            continue
        kind = spec.get("type")
        if kind == "string":
            if not isinstance(value, str):
                raise RpcError(INVALID_PARAMS, f"{key} must be a string")
            value = value.strip()
            if len(value) > spec.get("maxLength", 500):
                raise RpcError(INVALID_PARAMS, f"{key} is longer than {spec.get('maxLength', 500)} characters")
            if len(value) < spec.get("minLength", 0):
                raise RpcError(INVALID_PARAMS, f"{key} is too short")
        elif kind == "integer":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
                raise RpcError(INVALID_PARAMS, f"{key} must be an integer")
            value = int(value)
            if "minimum" in spec and value < spec["minimum"] or "maximum" in spec and value > spec["maximum"]:
                raise RpcError(INVALID_PARAMS, f"{key} must be between {spec.get('minimum')} and {spec.get('maximum')}")
        elif kind == "boolean":
            if not isinstance(value, bool):
                raise RpcError(INVALID_PARAMS, f"{key} must be true or false")
        elif kind == "array":
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise RpcError(INVALID_PARAMS, f"{key} must be an array of strings")
            if len(value) > spec.get("maxItems", 50) or len(value) < spec.get("minItems", 0):
                raise RpcError(INVALID_PARAMS, f"{key} must hold {spec.get('minItems', 0)} to {spec.get('maxItems', 50)} items")
            value = [v.strip() for v in value if v.strip()]
        if "enum" in spec and value not in spec["enum"]:
            raise RpcError(INVALID_PARAMS, f"{key} must be one of: {', '.join(map(str, spec['enum']))}")
        out[key] = value
    for key, spec in props.items():
        if key not in out and "default" in spec:
            out[key] = spec["default"]
    return out


def decode_header_value(value: str) -> str:
    m = re.fullmatch(r"=\?base64\?([A-Za-z0-9+/=]*)\?=", value)
    if not m:
        return value
    try:
        return base64.b64decode(m.group(1), validate=True).decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        raise RpcError(HEADER_MISMATCH, "Header mismatch: invalid base64 header value", 400) from exc


class ToolServer:
    """Protocol logic, independent of the HTTP layer (the tests drive it directly and over HTTP)."""

    def __init__(self, info: dict, instructions: str, tools: list[Tool], usage_path: str | None = None, page: Callable[[], str] | None = None):
        self.info = info
        self.instructions = instructions
        self.tools = {t.name: t for t in tools}
        self.order = [t.name for t in tools]
        self.usage_path = usage_path
        self.page = page
        self._usage: dict = {}
        self._usage_lock = threading.Lock()
        self._usage_flushed = 0.0

    # ---- usage counters (per UTC day and tool; nothing about the caller) ----
    def count(self, key: str) -> None:
        if not self.usage_path:
            return
        day = time.strftime("%Y-%m-%d", time.gmtime())
        with self._usage_lock:
            if not self._usage:
                try:
                    with open(self.usage_path, encoding="utf-8") as fh:
                        self._usage = json.load(fh)
                except Exception:  # noqa: BLE001
                    self._usage = {}
                self._usage.setdefault("days", {})
            days = self._usage["days"]
            bucket = days.setdefault(day, {})
            bucket[key] = bucket.get(key, 0) + 1
            for old in sorted(days)[:-35]:
                days.pop(old, None)
            if time.time() - self._usage_flushed > 60:
                self._flush_usage()

    def _flush_usage(self) -> None:
        try:
            tmp = f"{self.usage_path}.tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(self._usage, fh, separators=(",", ":"))
            os.replace(tmp, self.usage_path)
            self._usage_flushed = time.time()
        except Exception as exc:  # noqa: BLE001
            print(f"usage write failed: {exc}", file=sys.stderr)
            self._usage_flushed = time.time()

    # ---- results ----
    def _tools_list(self) -> dict:
        return {"tools": [self.tools[n].definition() for n in self.order]}

    def _call(self, params: dict) -> dict:
        name = params.get("name")
        if not isinstance(name, str) or name not in self.tools:
            raise RpcError(INVALID_PARAMS, f"Unknown tool: {name}. Tools: {', '.join(self.order)}")
        tool = self.tools[name]
        try:
            args = check_args(tool.schema, params.get("arguments"))
        except RpcError as exc:
            # input validation errors are tool execution errors (2025-11-25+), so the model can correct the call
            return {"content": [{"type": "text", "text": f"Invalid arguments: {exc.message}"}], "isError": True}
        self.count(name)
        try:
            result = tool.fn(args)
        except ToolError as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, separators=(", ", ": "))
        return {"content": [{"type": "text", "text": text}], "isError": False}

    def _capabilities(self) -> dict:
        return {"tools": {"listChanged": False}}

    def handle(self, msg: Any, headers: dict[str, str]) -> tuple[int, dict | None]:
        """One JSON-RPC message -> (HTTP status, response object or None for an accepted notification)."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return 400, error_obj(msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST, "Invalid JSON-RPC request")
        method = msg["method"]
        has_id = "id" in msg and msg["id"] is not None
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            return 400, error_obj(msg.get("id"), INVALID_PARAMS, "params must be an object")
        if not has_id:
            # notifications (notifications/initialized, notifications/cancelled, ...): nothing to do
            return 202, None
        rid = msg["id"]
        try:
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            if META_VERSION in meta and meta.get(META_VERSION) not in LEGACY_VERSIONS:
                result = self._modern(method, params, meta, headers)
            else:
                result = self._legacy(method, params, headers)
            return 200, {"jsonrpc": "2.0", "id": rid, "result": result}
        except RpcError as exc:
            return exc.http_status, error_obj(rid, exc.code, exc.message, exc.data)
        except Exception:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            return 500, error_obj(rid, INTERNAL_ERROR, "Internal error")

    def _modern(self, method: str, params: dict, meta: dict, headers: dict[str, str]) -> dict:
        version = meta.get(META_VERSION)
        if version not in MODERN_VERSIONS:
            raise RpcError(UNSUPPORTED_VERSION, "Unsupported protocol version", 400, {"supported": ALL_VERSIONS, "requested": version})
        if not isinstance(meta.get(META_CAPS), dict):
            raise RpcError(INVALID_PARAMS, f"_meta must carry {META_CAPS}", 400)
        hv = headers.get("mcp-protocol-version")
        if hv != version:
            raise RpcError(HEADER_MISMATCH, f"Header mismatch: MCP-Protocol-Version {hv!r} does not match _meta {version!r}", 400)
        hm = headers.get("mcp-method")
        if hm != method:
            raise RpcError(HEADER_MISMATCH, f"Header mismatch: Mcp-Method {hm!r} does not match body {method!r}", 400)
        if method == "tools/call":
            hn = headers.get("mcp-name")
            if hn is None or decode_header_value(hn) != params.get("name"):
                raise RpcError(HEADER_MISMATCH, f"Header mismatch: Mcp-Name {hn!r} does not match body {params.get('name')!r}", 400)
        stamp = {"resultType": "complete", "_meta": {META_SERVER: self._identity()}}
        if method == "server/discover":
            self.count("_discover")
            return {**stamp, "supportedVersions": ALL_VERSIONS, "capabilities": self._capabilities(), "instructions": self.instructions, "ttlMs": LIST_TTL_MS, "cacheScope": "public"}
        if method == "tools/list":
            self.count("_list")
            return {**stamp, **self._tools_list(), "ttlMs": LIST_TTL_MS, "cacheScope": "public"}
        if method == "tools/call":
            return {**stamp, **self._call(params)}
        raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}", 404)

    def _legacy(self, method: str, params: dict, headers: dict[str, str]) -> dict:
        hv = headers.get("mcp-protocol-version")
        if hv is not None and method != "initialize" and hv not in LEGACY_VERSIONS:
            if hv in MODERN_VERSIONS:  # a modern request must carry its version and capabilities in _meta
                raise RpcError(INVALID_PARAMS, f"params._meta must carry {META_VERSION} and {META_CAPS}", 400)
            raise RpcError(UNSUPPORTED_VERSION, "Unsupported protocol version", 400, {"supported": ALL_VERSIONS, "requested": hv})
        if method == "initialize":
            self.count("_initialize")
            asked = params.get("protocolVersion")
            version = asked if asked in LEGACY_VERSIONS else LEGACY_VERSIONS[0]
            return {"protocolVersion": version, "capabilities": self._capabilities(), "serverInfo": self._identity(), "instructions": self.instructions}
        if method == "ping":
            return {}
        if method == "tools/list":
            self.count("_list")
            return self._tools_list()
        if method == "tools/call":
            return self._call(params)
        if method in ("resources/list", "resources/templates/list", "prompts/list"):
            key = {"resources/list": "resources", "resources/templates/list": "resourceTemplates", "prompts/list": "prompts"}[method]
            return {key: []}
        if method == "logging/setLevel":
            return {}
        raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}", 404 if method.startswith("server/") else 200)

    def _identity(self) -> dict:
        return dict(self.info)


def error_obj(rid: Any, code: int, message: str, data: Any = None) -> dict:
    err: dict = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    out: dict = {"jsonrpc": "2.0", "error": err}
    if rid is not None:
        out["id"] = rid
    return out


CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "POST, GET, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Accept, Authorization, MCP-Protocol-Version, Mcp-Method, Mcp-Name, Mcp-Session-Id, Last-Event-ID",
    "Access-Control-Expose-Headers": "MCP-Protocol-Version",
    "Access-Control-Max-Age": "86400",
}


def make_handler(server: ToolServer, path: str):
    slots = threading.BoundedSemaphore(MAX_CONCURRENT)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "mcp"
        sys_version = ""
        timeout = 15

        def log_message(self, fmt: str, *args: Any) -> None:  # nginx keeps the access log
            return

        def _send(self, status: int, body: bytes = b"", ctype: str | None = None, extra: dict | None = None) -> None:
            self.send_response(status)
            for k, v in CORS.items():
                self.send_header(k, v)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if ctype:
                self.send_header("Content-Type", ctype)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body and self.command != "HEAD":
                self.wfile.write(body)

        def _path_ok(self) -> bool:
            p = self.path.split("?", 1)[0]
            if p in (path, "/healthz"):
                return True
            self._send(404, b'{"error":"not found"}', "application/json")
            return False

        def do_OPTIONS(self) -> None:  # CORS preflight
            if self._path_ok():
                self._send(204)

        def do_GET(self) -> None:
            if not self._path_ok():
                return
            if self.path.split("?", 1)[0] == "/healthz":
                self._send(200, b'{"ok":true}', "application/json")
                return
            accept = self.headers.get("Accept", "")
            if "text/event-stream" in accept and "text/html" not in accept:
                # no standalone SSE stream (legacy GET) and none in the modern transport: 405 per both revisions
                self._send(405, b"", None, {"Allow": "POST, OPTIONS"})
                return
            if "text/html" in accept and server.page:
                self._send(200, server.page().encode("utf-8"), "text/html; charset=utf-8")
            else:
                body = {"name": server.info.get("title"), "description": server.info.get("description"), "transport": "streamable-http",
                        "endpoint": server.info.get("endpoint"), "docs": server.info.get("websiteUrl"), "protocolVersions": ALL_VERSIONS,
                        "tools": [{"name": t.name, "description": t.description.split("\n")[0]} for t in server.tools.values()]}
                self._send(200, json.dumps(body, indent=1).encode("utf-8"), "application/json")

        do_HEAD = do_GET

        def do_DELETE(self) -> None:  # legacy session termination: there are no sessions
            if self._path_ok():
                self._send(405, b"", None, {"Allow": "POST, OPTIONS"})

        def do_POST(self) -> None:
            if not self._path_ok() or self.path.split("?", 1)[0] != path:
                if self.path.split("?", 1)[0] == "/healthz":
                    self._send(405, b"", None, {"Allow": "GET"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._send(413, json.dumps(error_obj(None, INVALID_REQUEST, "Body too large")).encode(), "application/json")
                return
            if not slots.acquire(blocking=False):
                self._send(503, json.dumps(error_obj(None, INTERNAL_ERROR, "Busy, retry shortly")).encode(), "application/json", {"Retry-After": "2"})
                return
            try:
                raw = self.rfile.read(length) if length else b""
                headers = {k.lower(): v for k, v in self.headers.items()}
                try:
                    msg = json.loads(raw.decode("utf-8"))
                except Exception:  # noqa: BLE001
                    self._send(400, json.dumps(error_obj(None, PARSE_ERROR, "Parse error")).encode(), "application/json")
                    return
                if isinstance(msg, list):  # JSON-RPC batch (2025-03-26 clients)
                    if not msg:
                        self._send(400, json.dumps(error_obj(None, INVALID_REQUEST, "Empty batch")).encode(), "application/json")
                        return
                    replies = [r for _, r in (server.handle(m, headers) for m in msg[:20]) if r is not None]
                    if not replies:
                        self._send(202)
                        return
                    self._reply(200, replies, headers)
                    return
                status, reply = server.handle(msg, headers)
                if reply is None:
                    self._send(202)
                    return
                self._reply(status, reply, headers)
            finally:
                slots.release()

        def _reply(self, status: int, reply: Any, headers: dict[str, str]) -> None:
            accept = headers.get("accept", "")
            body = json.dumps(reply, ensure_ascii=False, separators=(",", ":"))
            if "text/event-stream" in accept and "application/json" not in accept and "*/*" not in accept and status == 200:
                self._send(200, f"event: message\ndata: {body}\n\n".encode("utf-8"), "text/event-stream", {"X-Accel-Buffering": "no"})
            else:
                self._send(status, body.encode("utf-8"), "application/json")

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


def serve(server: ToolServer, host: str, port: int, path: str) -> None:
    httpd = Server((host, port), make_handler(server, path))
    print(f"{server.info.get('name')} {server.info.get('version')} listening on {host}:{port}{path}", file=sys.stderr, flush=True)
    try:
        httpd.serve_forever(poll_interval=1.0)
    finally:
        if server.usage_path and server._usage:
            with server._usage_lock:
                server._flush_usage()


def page_html(title: str, lede: str, endpoint: str, docs: str, tools: list[Tool], extra: str = "") -> str:
    """The short human page a browser gets on GET (the MCP endpoint itself answers POST)."""
    items = "".join(f"<li><code>{html.escape(t.name)}</code>: {html.escape(t.description.split(chr(10))[0])}</li>" for t in tools)
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title><meta name="robots" content="noindex"><link rel="canonical" href="{html.escape(docs)}">
<style>body{{font:16px/1.55 system-ui,sans-serif;max-width:46rem;margin:2.5rem auto;padding:0 1rem;color:#1b1f24}}code,pre{{font:14px ui-monospace,monospace;background:#f3f4f6;border-radius:4px}}code{{padding:.1rem .3rem}}pre{{padding:.8rem;overflow:auto}}a{{color:#0b57d0}}</style></head>
<body><h1>{html.escape(title)}</h1><p>{html.escape(lede)}</p>
<p>This address is an MCP endpoint (Streamable HTTP): MCP clients send it POST requests. Add it to your client:</p>
<pre>claude mcp add --transport http {html.escape(title.split(' MCP')[0].lower().replace(' ', '-'))} {html.escape(endpoint)}</pre>
<p>No sign-in, no API key, read-only. Setup for Claude Desktop, Cursor, VS Code and others: <a href="{html.escape(docs)}">{html.escape(docs)}</a></p>
<h2>Tools</h2><ul>{items}</ul>{extra}</body></html>"""
