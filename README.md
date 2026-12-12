# Recipe for Agents MCP server
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-bolvein-firex-recipe-for-agents-mcp-2abf626b/badge.svg)](https://www.tensorblock.co/mcp/servers/github-bolvein-firex-recipe-for-agents-mcp-2abf626b)


Your agent can ask which Apify Actor gets the web data it needs, what input that Actor wants, and which n8n workflow
moves the results into Google Sheets, Slack, Notion or HubSpot. The answers come from
[recipeforagents.com](https://recipeforagents.com), a cookbook of MCP configs, n8n workflows and agent skills for live
web data.

```
https://recipeforagents.com/mcp-server
```

Streamable HTTP. Free, read-only, no sign-in, no API key.

## Add it to your client

**Claude Code**

```bash
claude mcp add --transport http recipe-for-agents https://recipeforagents.com/mcp-server
```

**Claude Desktop / claude.ai**: Customize > Connectors > Add custom connector, then paste the URL.

**Cursor** (`~/.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "recipe-for-agents": { "url": "https://recipeforagents.com/mcp-server" }
  }
}
```

**VS Code** (`.vscode/mcp.json`)

```json
{
  "servers": {
    "recipe-for-agents": { "type": "http", "url": "https://recipeforagents.com/mcp-server" }
  }
}
```

**Codex CLI** (`~/.codex/config.toml`)

```toml
[mcp_servers.recipe_for_agents]
url = "https://recipeforagents.com/mcp-server"
```

**Gemini CLI**

```bash
gemini mcp add -t http recipe-for-agents https://recipeforagents.com/mcp-server
```

**ChatGPT** (Plugins > + > Add custom MCP server) and **n8n** (MCP Client Tool node, HTTP Streamable): paste the URL
and choose no authentication.

More on the setup page: https://recipeforagents.com/connect/

## Tools

| Tool | What it answers |
|---|---|
| `search_tools` | Which catalogue Actors fit a kind of data ("LinkedIn company headcount"), with website, price, output fields, required input and a scoped MCP URL. Filter by website or category. |
| `get_tool` | One Actor in full: description, example input, output fields, price, n8n workflow, SKILL.md and schema files, configs for Claude Code, Cursor, VS Code and Codex. |
| `find_recipe` | n8n recipes for a task ("new Zillow listings to Slack"), plus matching use cases and agent skills. |
| `get_recipe` | A recipe's input, schedule, de-duplication, setup steps, known limits and, on request, the importable workflow JSON. |
| `list_categories` | The nine categories with Actor counts and their main websites. |
| `list_websites` | The websites covered, each with one MCP URL that bundles its main Actors. |
| `build_mcp_config` | A ready config for Claude Code, Claude Desktop, Cursor, VS Code, ChatGPT, Codex CLI, Gemini CLI or n8n, for the Actors you picked or a website's bundle. |
| `troubleshoot` | Sourced fixes for 401, 408, 429, missing tools and other errors when connecting Apify to an MCP client or n8n. |

Every answer links the page it comes from on recipeforagents.com, with the date its data was checked.

## A typical session

> I want new Indeed jobs for "data engineer" in Slack every morning.

1. `find_recipe` returns *Indeed jobs to Slack* (daily, sends only jobs it has not posted before).
2. `get_recipe` with `include_workflow: true` returns the Actor input, the five setup steps and the n8n workflow JSON.
3. The agent saves the workflow file; you import it in n8n, add an Apify token and a Slack credential, and run it.

Or, for an agent that should fetch the data itself: `search_tools` -> `get_tool` -> `build_mcp_config`, which writes the
config that adds the chosen Actors (through Apify's hosted MCP server) to your client.

## What it does not do

It runs nothing and returns no scraped records. It tells your agent what to use and how to set it up. Running an Actor
happens on Apify with your own account (OAuth sign-in or an API token), and Apify bills that account. How the catalogue
is chosen: https://recipeforagents.com/disclosure/

## Protocol

- MCP streamable HTTP at one URL. JSON responses (one SSE event when a client accepts only `text/event-stream`).
- Protocol versions 2024-11-05, 2025-03-26, 2025-06-18 and 2025-11-25 through `initialize`, and the stateless
  2026-07-28 revision (`server/discover`, per-request `_meta`, `MCP-Protocol-Version` / `Mcp-Method` / `Mcp-Name`
  headers). No sessions: any request can be retried on its own.
- Tools only, all `readOnlyHint: true`, with input schemas; invalid arguments come back as tool errors the model can read.
- CORS open. Fair use: about two requests a second per address with bursts allowed, then HTTP 429.
- A browser opening the URL gets a short description page.

## Run it yourself

The server is Python 3.10+ with the standard library only, and it reads the same public data file the hosted endpoint
uses:

```bash
curl -sO https://recipeforagents.com/data/mcp-server.json
python3 src/server.py --data mcp-server.json --port 8000
# then point your client at http://127.0.0.1:8000/mcp-server
```

## Registry

Official MCP Registry name: `com.recipeforagents/recipe-for-agents` ([server.json](server.json)).

## Privacy

No accounts and no cookies. The web server keeps its access log with shortened IP addresses for 14 days; the MCP server
itself stores only a count of calls per tool per day, never the arguments.

## License

Code: MIT ([LICENSE](LICENSE)). The data belongs to recipeforagents.com; cite the page URL and its check date.
