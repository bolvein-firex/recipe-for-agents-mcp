"""Recipe for Agents MCP server: the site's recipes, catalogue and MCP configs as read-only tools.

Data: the site's published data file (https://recipeforagents.com/data/mcp-server.json),
re-read when the file changes. No outbound calls, no secrets.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from typing import Any
from urllib.parse import unquote, urlparse

from mcp_http import Tool, ToolError, ToolServer, page_html
from search import Index, norm, query_tokens

VERSION = "1.0.0"
SITE = "https://recipeforagents.com"
ENDPOINT = f"{SITE}/mcp-server"
DOCS = f"{SITE}/connect/"
APIFY_MCP_BASE = "https://mcp.apify.com"
TOKEN_PLACEHOLDER = "YOUR_APIFY_TOKEN"
try:  # the hosting deployment's allow-list of Store accounts (not part of the public copy); the data file is already filtered
    from policy import ORGS
except ImportError:  # pragma: no cover
    ORGS = None
CLIENT_KEYS = ["claude-code", "claude-desktop", "cursor", "vscode", "chatgpt", "codex", "gemini-cli", "n8n-agent"]

INFO = {
    "name": "recipe-for-agents",
    "title": "Recipe for Agents",
    "version": VERSION,
    "description": "Find the right Apify Actor, n8n recipe or agent skill for a live-web-data job, and get a ready MCP config for your client.",
    "websiteUrl": DOCS,
    "endpoint": ENDPOINT,
    "icons": [{"src": f"{SITE}/favicon.svg", "mimeType": "image/svg+xml", "sizes": ["any"]}, {"src": f"{SITE}/icon-192.png", "mimeType": "image/png", "sizes": ["192x192"]}],
}

INSTRUCTIONS = (
    "Recipe for Agents answers 'which tool gets my agent this web data, and how do I wire it up?'. "
    "It does not run scrapers or return scraped records: it returns the Apify Actor to use, its MCP URL, example input, "
    "output fields and price, n8n workflows and setup steps, each with a link to the page on recipeforagents.com. "
    "Typical flow: search_tools (or find_recipe for an automation into Sheets/Slack/Notion/HubSpot/email) -> get_tool or "
    "get_recipe for the details -> build_mcp_config to add the chosen Actors to the user's MCP client. Running an Actor "
    "needs the user's own Apify account (OAuth sign-in or an API token); runs are billed to that account. "
    "Use troubleshoot for connection errors (401, 408, 429, client setup). Cite the page URL and its check date."
)


# ---------------- MCP client configs (port of packages/core/src/c/mcp.ts; checked against the build's samples) ----

DANGLING = {"with", "by", "or", "and", "for", "of", "the", "a", "an", "to", "in", "on", "from", "across", "via", "per", "plus", "at", "using"}
CLIENT_NAMES = {"claude-code": "Claude Code", "claude-desktop": "Claude Desktop", "cursor": "Cursor", "vscode": "VS Code", "chatgpt": "ChatGPT", "codex": "Codex CLI", "gemini-cli": "Gemini CLI", "n8n-agent": "n8n AI Agent"}


def mcp_url(ids: list[str]) -> str:
    ids = list(dict.fromkeys(i.replace("~", "/") for i in ids))
    if not ids:
        return APIFY_MCP_BASE
    return f"{APIFY_MCP_BASE}/?tools=" + ",".join(["fetch-actor-details", *ids])


def short_slug(name: str, max_len: int = 40) -> str:
    words = [w for w in name.split("-") if w]
    while len(words) > 1 and (len("-".join(words)) > max_len or words[-1] in DANGLING):
        words.pop()
    return "-".join(words)[:max_len] or name[:max_len]


def server_name(ids: list[str]) -> str:
    if len(ids) == 1:
        parts = re.split(r"[/~]", ids[0])
        return short_slug(parts[1] if len(parts) > 1 else "apify", 60)
    firsts = {(re.split(r"[/~]", i)[1] if len(re.split(r"[/~]", i)) > 1 else "").split("-")[0] for i in ids}
    only = next(iter(firsts)) if len(firsts) == 1 else ""
    return f"apify-{only}" if only and re.fullmatch(r"[a-z0-9]{2,20}", only) else "apify"


def _js(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False)


def mcp_configs(ids: list[str], name: str | None = None) -> list[dict]:
    url = mcp_url(ids)
    name = name or server_name(ids)
    uniq = list(dict.fromkeys(i.replace("~", "/") for i in ids))
    out = []
    for key in CLIENT_KEYS:
        if key == "claude-code":
            text = f'claude mcp add --transport http {name} "{url}"'
            steps = [
                "Run the command in your project folder. Add --scope user to make it available in every project.",
                "Start Claude Code, type /mcp, pick the server and sign in to Apify in the browser window.",
                f'No browser sign-in? Add --header "Authorization: Bearer {TOKEN_PLACEHOLDER}" to the command instead.',
            ]
        elif key == "claude-desktop":
            text = _js({"mcpServers": {name: {"command": "npx", "args": ["-y", "@apify/actors-mcp-server", "--tools", ",".join(["fetch-actor-details", *uniq])], "env": {"APIFY_TOKEN": TOKEN_PLACEHOLDER}}}})
            steps = [
                "Easiest: open Customize, then Connectors, choose Add custom connector, paste the server URL (the ChatGPT tab shows it on its own) and sign in to Apify.",
                f"Local alternative (needs Node.js): merge this into claude_desktop_config.json (Settings, Developer, Edit config) and replace {TOKEN_PLACEHOLDER}.",
                "Restart Claude Desktop and enable the server from the tools menu in a chat.",
            ]
        elif key == "cursor":
            text = _js({"mcpServers": {name: {"url": url, "headers": {"Authorization": "Bearer ${env:APIFY_TOKEN}"}}}})
            steps = [
                "Save as ~/.cursor/mcp.json for every project, or .cursor/mcp.json for one project. Merge with servers you already have.",
                "Set APIFY_TOKEN in the environment Cursor starts from, or replace ${env:APIFY_TOKEN} with your token.",
                "Open Cursor Settings, then MCP, and check that the server lists its tools.",
            ]
        elif key == "vscode":
            text = _js({"inputs": [{"type": "promptString", "id": "apify-token", "description": "Apify API token", "password": True}],
                        "servers": {name: {"type": "http", "url": url, "headers": {"Authorization": "Bearer ${input:apify-token}"}}}})
            steps = [
                "Save as .vscode/mcp.json in your workspace.",
                "Start the server from the file or the MCP servers view. VS Code asks for the token once and stores it securely.",
                "Use the tools from Copilot Chat in agent mode.",
            ]
        elif key == "chatgpt":
            text = url
            steps = [
                "In ChatGPT on the web, open Plugins, select + and choose Add custom MCP server.",
                "Name it, paste the URL under Connection as the Server URL and choose OAuth for authentication.",
                "Accept the risk warning (I understand and want to continue), select Create as a plugin, then install the plugin from your plugins, sign in to Apify and use it in a new chat.",
            ]
        elif key == "codex":
            text = "\n".join([f"[mcp_servers.{re.sub(r'[^A-Za-z0-9_-]', '_', name)}]", f'url = "{url}"', 'bearer_token_env_var = "APIFY_TOKEN"'])
            steps = [
                "Add the block to ~/.codex/config.toml, or .codex/config.toml in a project.",
                "Export APIFY_TOKEN in the shell that starts Codex. Or skip the token line and run codex mcp login to sign in.",
                "Start codex and type /mcp to check that the tools are listed.",
            ]
        elif key == "gemini-cli":
            text = f'gemini mcp add -t http -s user -H "Authorization: Bearer $APIFY_TOKEN" {name} "{url}"'
            steps = [
                "Export APIFY_TOKEN first: the shell expands it and Gemini CLI saves the header, token included, in plain text in ~/.gemini/settings.json (keep that file private). In PowerShell write $env:APIFY_TOKEN instead of $APIFY_TOKEN. Drop -s user to save it in the project's .gemini/settings.json.",
                "Start gemini and type /mcp to check that the server is connected and lists its tools.",
                "Saved by hand, a remote server uses the httpUrl key for streamable HTTP (url means the older SSE transport).",
            ]
        else:  # n8n-agent
            text = url
            steps = [
                "Add an AI Agent node, then attach an MCP Client Tool node to its tool input.",
                "Paste the URL as the endpoint and choose HTTP Streamable as the transport.",
                "Choose Bearer auth and create a credential that holds your Apify token.",
            ]
        out.append({"client": key, "clientName": CLIENT_NAMES[key], "text": text, "steps": steps})
    return out


# ---------------- data ----------------

class Data:
    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()
        self.sig: tuple | None = None
        self.checked = 0.0
        self.d: dict = {}
        self.reload(force=True)

    def _signature(self) -> tuple:
        st = os.stat(self.path)
        return (os.path.realpath(self.path), st.st_ino, st.st_mtime_ns, st.st_size)

    def reload(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self.checked < 15:
            return
        with self.lock:
            if not force and now - self.checked < 15:
                return
            self.checked = now
            try:
                sig = self._signature()
                if sig == self.sig:
                    return
                with open(self.path, encoding="utf-8") as fh:
                    raw = json.load(fh)
                self._index(raw)
                self.sig = sig
                print(f"loaded {self.path}: {raw.get('counts')} generated {raw.get('generated')}", file=sys.stderr, flush=True)
            except Exception as exc:  # noqa: BLE001
                if force and not self.d:
                    raise
                print(f"reload failed, keeping the previous data: {exc}", file=sys.stderr, flush=True)

    def _index(self, raw: dict) -> None:
        actors = [a for a in raw["actors"] if (ORGS is None or a["id"].split("/")[0] in ORGS)]
        cats = {c["key"]: c for c in raw["categories"]}
        by_id = {a["id"].lower(): a for a in actors}
        by_name: dict[str, list[dict]] = {}
        for a in actors:
            by_name.setdefault(a["id"].split("/")[1].lower(), []).append(a)
        websites = [w for w in raw["websites"] if w["actors"]]
        recipes = raw["recipes"]
        new = {
            "raw": raw,
            "actors": actors,
            "by_id": by_id,
            "by_name": by_name,
            "cats": cats,
            "websites": websites,
            "web_by_norm": {norm(w["name"]): w for w in websites} | {norm(w["slug"]): w for w in websites},
            "recipes": recipes,
            "recipe_by_slug": {r["slug"]: r for r in recipes},
            "actor_index": Index(actors, lambda a: [
                (a["title"], 3.0), (a.get("website") or "", 4.0), (" ".join(a.get("uses") or []), 1.2),
                (a.get("summary") or "", 1.0), (a.get("description") or "", 1.0), (" ".join(a.get("outputFields") or []), 1.2),
                (cats.get(a["category"], {}).get("name", ""), 0.6), (a["id"].split("/")[1].replace("-", " "), 1.5),
            ]),
            "recipe_index": Index(recipes, lambda r: [
                (r["title"], 3.0), (r["website"] or "", 3.0), (r["destination"], 3.0), (r["description"], 1.2), (r.get("summary") or "", 1.0),
            ]),
            "usecase_index": Index(raw["useCases"], lambda u: [(u["title"], 3.0), (u["description"], 1.5), (u["answer"], 1.0)]),
            "skill_index": Index(raw["skills"], lambda s: [(s["title"], 3.0), (s["description"], 1.2)]),
            "trouble_index": Index(raw["troubleshooting"], lambda t: [(t["title"], 3.0), (t["q"], 2.5), (t["a"], 1.0), (" ".join(t["topics"]), 1.5)]),
        }
        self.d = new

    def get(self) -> dict:
        self.reload()
        return self.d


def self_check(data: Data) -> list[str]:
    """Differences between this port of the config generator and the site's own (configSamples in the data file)."""
    problems = []
    for sample in data.get()["raw"].get("configSamples", []):
        mine = {c["client"]: c for c in mcp_configs(sample["actors"])}
        for ref in sample["configs"]:
            got = mine.get(ref["client"])
            if not got or got["text"] != ref["text"]:
                problems.append(f"{ref['client']} config differs for {len(sample['actors'])} Actor(s)")
            if "steps" in ref and got and got["steps"] != ref["steps"]:
                problems.append(f"{ref['client']} steps differ")
    return problems


# ---------------- tools ----------------

def _clip(text: str | None, n: int) -> str | None:
    if not text:
        return text
    return text if len(text) <= n else text[: text.rfind(" ", 0, n - 1)].rstrip(",;:") + "..."


def _actor_brief(a: dict, cats: dict) -> dict:
    return {
        "id": a["id"],
        "title": a["title"],
        "website": a.get("website"),
        "category": cats.get(a["category"], {}).get("name"),
        "what": _clip(a.get("summary") or a.get("description"), 260),
        "price": a.get("price"),
        "outputFields": (a.get("outputFields") or [])[:12],
        "requiredInput": a.get("requiredInput") or [],
        "page": a["page"],
        "store": a["store"],
        "mcpUrl": a["mcpUrl"],
    }


def resolve_actor(d: dict, ref: str) -> dict:
    ref = (ref or "").strip()
    if not ref:
        raise ToolError("Give an Actor id such as owner/name (from search_tools).")
    if ref.startswith("http"):
        path = unquote(urlparse(ref).path).strip("/").split("/")
        if path and path[0] == "actors":
            path = path[1:]
        ref = "/".join(path[:2])
    key = ref.replace("~", "/").lower().strip("/")
    if key in d["by_id"]:
        return d["by_id"][key]
    name = key.split("/")[-1]
    hits = d["by_name"].get(name, [])
    if len(hits) == 1:
        return hits[0]
    found = d["actor_index"].search(ref.replace("/", " ").replace("-", " "), limit=3)
    hint = "; ".join(f"{a['id']} ({a['title']})" for a, _ in found) or "none"
    raise ToolError(f"No catalogue Actor matches {ref!r}. Closest: {hint}. Use search_tools to find one.")


def resolve_website(d: dict, name: str) -> dict | None:
    key = norm(name)
    if not key:
        return None
    if key in d["web_by_norm"]:
        return d["web_by_norm"][key]
    for w in d["websites"]:
        if key == norm(w["name"]).replace("com", "") or norm(w["name"]).startswith(key) and len(key) >= 4:
            return w
    return None


DESTINATION_WORDS = [
    ("Google Sheets", r"\b(google sheets?|g ?sheets?|spreadsheets?|sheets?|excel)\b"),
    ("Slack", r"\bslack\b"),
    ("Notion", r"\bnotion\b"),
    ("HubSpot", r"\b(hubspot|crm)\b"),
    ("Discord", r"\bdiscord\b"),
    ("Qdrant", r"\b(qdrant|vector (store|database|db)|rag)\b"),
    ("Webhook", r"\bwebhooks?\b"),
    ("Email", r"\b(e-?mail (me|digest|alert|report)s?|to my (e-?mail|inbox)|inbox|digest)\b"),
]


def infer_destination(task: str) -> str | None:
    low = task.lower()
    for name, pattern in DESTINATION_WORDS:
        if re.search(pattern, low):
            return name
    return None


def build_tools(data: Data) -> list[Tool]:
    def search_tools(args: dict) -> Any:
        d = data.get()
        cats = d["cats"]
        query = args.get("query", "")
        category = args.get("category")
        site = None
        if args.get("website"):
            site = resolve_website(d, args["website"])
            if not site:
                names = ", ".join(w["name"] for w in d["websites"][:25])
                raise ToolError(f"No website named {args['website']!r} in the catalogue. Call list_websites to see all {len(d['websites'])}; the largest: {names}.")
        allowed = set(site["actors"]) if site else None
        keep = lambda a: (not category or a["category"] == category) and (allowed is None or a["id"] in allowed)  # noqa: E731
        limit = args.get("limit", 8)
        if not query_tokens(query) and not (category or site):
            raise ToolError("Describe the data you need in query (e.g. 'Google Maps reviews with owner replies'), or give website or category.")
        hits = d["actor_index"].search(query, keep=keep, limit=limit, tiebreak=lambda a: (a.get("indexable") is True) * 1e6 + (a.get("users") or 0))
        if not hits:
            raise ToolError(f"No catalogue Actor matches {query!r}" + (f" in {category}" if category else "") + ". Try other words, a website name, or list_categories.")
        out: dict = {"query": query, "results": [_actor_brief(a, cats) for a, _ in hits]}
        if site:
            out["website"] = {"name": site["name"], "page": site["page"], "actors": len(site["actors"]),
                              "bundleMcpUrl": mcp_url(site["bundle"]), "bundle": site["bundle"]}
        out["next"] = "get_tool(id) for example input, files and configs; build_mcp_config(actors=[...], client) to install."
        return out

    def get_tool(args: dict) -> Any:
        d = data.get()
        a = resolve_actor(d, args["id"])
        cfgs = mcp_configs([a["id"]])
        recipes = [{"title": r["title"], "slug": r["slug"], "page": r["page"]} for r in d["recipes"] if r["actor"] == a["id"]]
        return {
            "id": a["id"],
            "title": a["title"],
            "website": a.get("website"),
            "category": d["cats"].get(a["category"], {}).get("name"),
            "description": a.get("description"),
            "summary": a.get("summary"),
            "uses": a.get("uses") or [],
            "price": a.get("price"),
            "requiredInput": a.get("requiredInput") or [],
            "exampleInput": a.get("exampleInput"),
            "outputFields": a.get("outputFields") or [],
            "page": a["page"],
            "store": a["store"],
            "mcpUrl": a["mcpUrl"],
            "files": a.get("files"),
            "skill": {"install": f"npx skills add {SITE} --skill {a['skillName']}", "file": a["files"]["skill"]} if a.get("skillName") else None,
            "oneClickInstall": a.get("install"),
            "serverMode": a.get("serverMode"),
            "recipes": recipes,
            "configs": {c["client"]: c["text"] for c in cfgs if c["client"] in ("claude-code", "cursor", "vscode", "codex")},
            "auth": "Runs need the user's Apify account: OAuth sign-in on first use, or Authorization: Bearer <APIFY_TOKEN>. Billed to that account.",
            "checked": a.get("checked"),
        }

    def find_recipe(args: dict) -> Any:
        d = data.get()
        task = args["task"]
        dest = args.get("destination")
        keep = None
        if dest:
            dn = norm(dest)
            keep = lambda r: dn in norm(r["destination"]) or norm(r["destination"]) in dn  # noqa: E731
        limit = args.get("limit", 5)
        hits = d["recipe_index"].search(task + (f" {dest}" if dest else ""), keep=keep, limit=40, tiebreak=lambda r: 1 if r.get("indexable") else 0)
        # a destination named in the task ("into a spreadsheet", "to Slack") puts its recipes first
        wanted = None if dest else infer_destination(task)
        low = f" {' '.join(re.findall(r'[a-z0-9]+', task.lower()))} "
        named = {r["website"] for r, _ in hits if r["website"] and f" {' '.join(re.findall(r'[a-z0-9]+', r['website'].lower()))} " in low}
        if wanted or named:
            hits = sorted(((r, sc * (1.6 if r["destination"] == wanted else 1.0) * (1.8 if r["website"] in named else 1.0)) for r, sc in hits), key=lambda h: -h[1])
        hits = hits[:limit]
        uc = d["usecase_index"].search(task, limit=2)
        sk = d["skill_index"].search(task, limit=2)
        out: dict = {
            "task": task,
            "recipes": [{"slug": r["slug"], "title": r["title"], "what": _clip(r.get("summary") or r["description"], 240), "website": r["website"],
                         "destination": r["destination"], "actor": r["actor"], "schedule": r["schedule"], "page": r["page"]} for r, _ in hits],
            "useCases": [{"title": u["title"], "page": u["page"], "answer": _clip(u["answer"], 300)} for u, s in uc if s > 0],
            "skills": [{"title": s["title"], "page": s["page"], "actor": s["actor"]} for s, sc in sk if sc > 0],
        }
        if not hits:
            dests = sorted({r["destination"] for r in d["recipes"]})
            alt = d["actor_index"].search(task, limit=3)
            out["note"] = f"No ready n8n recipe for this task{' into ' + dest if dest else ''}. Recipes exist for: {', '.join(dests)}. Every catalogue Actor also has a generic n8n workflow (get_tool -> files.n8nWorkflow)."
            out["actors"] = [_actor_brief(a, d["cats"]) for a, _ in alt]
        else:
            out["next"] = "get_recipe(slug) for the steps, the input it sends and the importable n8n workflow."
        return out

    def get_recipe(args: dict) -> Any:
        d = data.get()
        slug = args["slug"].strip().strip("/").split("/")[-1]
        r = d["recipe_by_slug"].get(slug)
        if not r:
            hits = d["recipe_index"].search(slug.replace("-", " "), limit=3)
            raise ToolError(f"No recipe {slug!r}. Closest: " + ("; ".join(f"{h['slug']} ({h['title']})" for h, _ in hits) or "none") + ". Use find_recipe.")
        wf = r["workflow"]
        notes = [n.get("parameters", {}).get("content", "") for n in wf.get("nodes", []) if n.get("type", "").endswith("stickyNote")]
        out = {
            "slug": r["slug"],
            "title": r["title"],
            "description": r["description"],
            "summary": r.get("summary"),
            "website": r["website"],
            "destination": r["destination"],
            "actor": r["actor"],
            "actorPage": d["by_id"].get(r["actor"].lower(), {}).get("page"),
            "schedule": r["schedule"],
            "sendsOnlyNewRecords": bool(r.get("newOnly")),
            "dedupeKey": r.get("newOnly"),
            "input": r["input"],
            "steps": [
                "Get a personal API token in Apify Console: Settings, API and integrations.",
                "In n8n choose Workflows, Import from file (or paste the workflow JSON onto an empty canvas).",
                "Open Run Apify Actor and create a Header Auth credential: name Authorization, value Bearer plus your token.",
                f"Connect the {r['destination']} node to your account (its setup note in the workflow says what to pick).",
                f"Run it once by hand, check the output, then activate it to run {r['schedule'].split(' ')[0]}.",
            ],
            "setupNote": notes[0] if notes else None,
            "limits": r.get("limits") or [],
            "page": r["page"],
        }
        if args.get("include_workflow"):
            out["workflow"] = wf
            out["workflowFile"] = f"{r['slug']}.n8n.json"
        else:
            out["workflow"] = "Call get_recipe with include_workflow=true for the importable n8n JSON (or download it from the page)."
        return out

    def list_categories(args: dict) -> Any:
        d = data.get()
        out = []
        for c in d["raw"]["categories"]:
            sites: dict[str, int] = {}
            for a in d["actors"]:
                if a["category"] == c["key"] and a.get("website"):
                    sites[a["website"]] = sites.get(a["website"], 0) + 1
            top = sorted(sites.items(), key=lambda x: -x[1])[:8]
            out.append({"key": c["key"], "name": c["name"], "about": c["blurb"], "actors": sum(1 for a in d["actors"] if a["category"] == c["key"]),
                        "topWebsites": [s for s, _ in top], "page": c["page"]})
        return {"categories": out, "totals": {"actors": len(d["actors"]), "websites": len(d["websites"]), "recipes": len(d["recipes"])},
                "next": "search_tools(query, category=<key>) to browse one category."}

    def list_websites(args: dict) -> Any:
        d = data.get()
        q = norm(args.get("query") or "")
        cat = args.get("category")
        by_id = d["by_id"]
        rows = []
        for w in d["websites"]:
            if q and q not in norm(w["name"]):
                continue
            if cat and not any(by_id.get(i.lower(), {}).get("category") == cat for i in w["actors"]):
                continue
            rows.append({"name": w["name"], "actors": len(w["actors"]), "page": w["page"] or by_id.get(w["actors"][0].lower(), {}).get("page"),
                         "bundleMcpUrl": mcp_url(w["bundle"])})
        if not rows:
            raise ToolError(f"No website matches {args.get('query')!r}." + (" Try without category." if cat else " Try search_tools with a description of the data."))
        return {"websites": rows[: args.get("limit", 50)], "total": len(rows)}

    def build_mcp_config(args: dict) -> Any:
        d = data.get()
        ids: list[str] = []
        label = None
        if args.get("website"):
            w = resolve_website(d, args["website"])
            if not w:
                raise ToolError(f"No website named {args['website']!r}. Call list_websites.")
            ids = list(w["bundle"])
            label = w["name"]
        for ref in args.get("actors") or []:
            ids.append(resolve_actor(d, ref)["id"])
        ids = list(dict.fromkeys(ids))
        if not ids:
            raise ToolError("Give actors (ids from search_tools) or a website.")
        if len(ids) > 10:
            raise ToolError("At most 10 Actors in one MCP URL; split them into two servers.")
        client = args.get("client", "all")
        cfgs = mcp_configs(ids, args.get("server_name") or None)
        if client != "all":
            cfgs = [c for c in cfgs if c["client"] == client]
        return {
            "serverUrl": mcp_url(ids),
            "serverName": args.get("server_name") or server_name(ids),
            "actors": ids,
            "website": label,
            "transport": "streamable HTTP (Apify's hosted MCP server)",
            "auth": "OAuth sign-in on first use, or Authorization: Bearer <APIFY_TOKEN>. Runs are billed to the Apify account that signs in.",
            "configs": cfgs,
            "clientGuide": f"{SITE}/clients/{client}/" if client != "all" else f"{SITE}/clients/",
        }

    def troubleshoot(args: dict) -> Any:
        d = data.get()
        problem = args["problem"]
        client = args.get("client")
        hits = d["trouble_index"].search(problem + (f" {client}" if client else ""), limit=args.get("limit", 3))
        if not hits:
            raise ToolError("No matching answer. Describe the error text or status code (401, 408, 429...) and the client.")
        return {"answers": [{"question": t["q"], "answer": t["a"], "sources": t["sources"], "page": t["page"]} for t, _ in hits]}

    cat_keys = ["leads", "social", "video", "products", "property", "jobs", "search", "travel", "dev"]
    return [
        Tool("search_tools", "Search the catalogue",
             "Find Apify Actors (ready-made scrapers and data tools) an agent can call for a kind of web data, e.g. "
             "'LinkedIn company headcount', 'Amazon prices', 'Google Maps leads with email'. Returns the best matches with "
             "website, price, output fields, required input, page and scoped MCP URL. Filter by website or category.",
             {"type": "object", "properties": {
                 "query": {"type": "string", "description": "The data you need, in plain words (website, records, fields).", "maxLength": 200},
                 "website": {"type": "string", "description": "Only Actors for this website, e.g. 'LinkedIn', 'Zillow'. Also returns that website's bundled MCP URL.", "maxLength": 80},
                 "category": {"type": "string", "enum": cat_keys, "description": "Only this category (keys from list_categories)."},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 25, "default": 8},
             }, "additionalProperties": False}, search_tools),
        Tool("get_tool", "Get one Actor's details",
             "Everything published about one catalogue Actor: description, price, required and example input, output fields, "
             "MCP URL, configs for Claude Code/Cursor/VS Code/Codex, n8n workflow, SKILL.md and schema files, matching recipes.",
             {"type": "object", "properties": {
                 "id": {"type": "string", "description": "Actor id owner/name (from search_tools), or its recipeforagents.com or Apify Store URL.", "maxLength": 300},
             }, "required": ["id"], "additionalProperties": False}, get_tool),
        Tool("find_recipe", "Find an automation recipe",
             "Find step-by-step n8n recipes that move live web data into a destination (Google Sheets, Slack, Notion, HubSpot, "
             "email, Discord, webhook, Qdrant) for a task such as 'new Zillow listings to Slack', plus matching use cases and "
             "agent skills. Suggests Actors when no recipe fits.",
             {"type": "object", "properties": {
                 "task": {"type": "string", "description": "What should happen, e.g. 'daily Google Maps leads into a spreadsheet'.", "maxLength": 300},
                 "destination": {"type": "string", "description": "Optional: where the data should go (Google Sheets, Slack, Notion, HubSpot, Email, Discord, Webhook, Qdrant).", "maxLength": 40},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
             }, "required": ["task"], "additionalProperties": False}, find_recipe),
        Tool("get_recipe", "Get a recipe",
             "One recipe in full: what it does, the Actor and input it sends, schedule, de-duplication, setup steps, known limits "
             "and, with include_workflow=true, the importable n8n workflow JSON (built-in nodes only).",
             {"type": "object", "properties": {
                 "slug": {"type": "string", "description": "Recipe slug from find_recipe, or the recipe page URL.", "maxLength": 300},
                 "include_workflow": {"type": "boolean", "default": False, "description": "Include the n8n workflow JSON (several KB)."},
             }, "required": ["slug"], "additionalProperties": False}, get_recipe),
        Tool("list_categories", "List categories",
             "The catalogue's categories (leads, social, video, products, property, jobs, search, travel, developer utilities) with "
             "Actor counts and the main websites in each.",
             {"type": "object", "properties": {}, "additionalProperties": False}, list_categories),
        Tool("list_websites", "List covered websites",
             "Websites the catalogue covers, with the number of Actors for each, its page and one MCP URL bundling its main Actors. "
             "Filter by part of the name or by category.",
             {"type": "object", "properties": {
                 "query": {"type": "string", "description": "Part of a website name, e.g. 'google'.", "maxLength": 80},
                 "category": {"type": "string", "enum": cat_keys},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
             }, "additionalProperties": False}, list_websites),
        Tool("build_mcp_config", "Build an MCP client config",
             "Ready-to-paste config that adds chosen Actors (or a website's bundle) to an MCP client through Apify's hosted MCP "
             "server: Claude Code, Claude Desktop, Cursor, VS Code, ChatGPT, Codex CLI, Gemini CLI or n8n AI Agent, with steps.",
             {"type": "object", "properties": {
                 "actors": {"type": "array", "items": {"type": "string"}, "maxItems": 10, "description": "Actor ids (owner/name) to include."},
                 "website": {"type": "string", "description": "Or: a website whose main Actors to bundle, e.g. 'TikTok'.", "maxLength": 80},
                 "client": {"type": "string", "enum": ["all", *CLIENT_KEYS], "default": "all"},
                 "server_name": {"type": "string", "description": "Optional server name in the config.", "maxLength": 60},
             }, "additionalProperties": False}, build_mcp_config),
        Tool("troubleshoot", "Troubleshoot a connection",
             "Sourced fixes for errors when connecting Apify Actors to Claude, Cursor, VS Code, ChatGPT, Codex, Gemini CLI or n8n "
             "(401 unauthorized, 408 timeouts, 429, SSE endpoint gone, tools missing, result too large...).",
             {"type": "object", "properties": {
                 "problem": {"type": "string", "description": "The error message or symptom.", "maxLength": 300},
                 "client": {"type": "string", "description": "Optional: the client, e.g. 'Cursor'.", "maxLength": 40},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 6, "default": 3},
             }, "required": ["problem"], "additionalProperties": False}, troubleshoot),
    ]


def make_server(data_path: str, usage_path: str | None = None) -> tuple[ToolServer, Data]:
    data = Data(data_path)
    tools = build_tools(data)
    page = lambda: page_html("Recipe for Agents MCP server", INFO["description"], ENDPOINT, DOCS, tools)  # noqa: E731
    return ToolServer(INFO, INSTRUCTIONS, tools, usage_path, page), data
