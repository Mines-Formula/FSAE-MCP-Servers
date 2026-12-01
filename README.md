# FSAE MCP Server

One read-only MCP endpoint gives Mines Formula coding agents access to the team's
Wiki.js instance. The Python service runs on fsaelinux and uses the Wiki.js [GraphQL API](https://docs.requarks.io/dev/api)
for the catalog and the normal Wiki.js page route for rendered content. The page
route uses read permissions and covers published wiki pages. The Wiki.js folder
and container stay under the wiki maintainer's control.

## Wiki tools

| Tool | Use |
| --- | --- |
| wiki_search_pages | Find pages by keyword across titles, headings, and body text. Results include a page ID, original link, and excerpt. |
| wiki_browse_hierarchy | List immediate pages and branches under a path. Start with an empty path and use the returned locales as needed. |
| wiki_read_page | Read a current page by ID, or select a section by exact title or anchor. Use next_offset and revision to continue a long result. |

Search and browsing share a small in-memory snapshot of published pages that
the Wiki.js reader can open. The first browse or search loads the rendered
pages, and the next request after the refresh interval rebuilds the snapshot
to pick up changes in content or visibility. A page read fetches the current
content directly. Drafts, personal pages, and pages denied by Wiki.js are
excluded.

## Run locally

Install Python 3.12 or later and run:

```sh
python -m pip install ".[dev]"
python -m ruff check .
python -m ruff format --check .
python -m pytest -q
```

The [fixture evaluation](tests/wiki_evaluation.xml) records 10 search and navigation tasks.

Set the environment variables below, then run `formula-mcp` for a local listener
on 127.0.0.1:8000. For Compose, set the same variables or copy .env.example to
.env, fill it in, and run docker compose up --build --wait.

| Variable | Purpose |
| --- | --- |
| WIKIJS_BASE_URL | Wiki.js base URL reachable by the MCP process. |
| WIKIJS_API_TOKEN | Wiki.js API token with read access to all intended pages. |
| FORMULA_MCP_TOKEN | Separate random bearer token of at least 32 characters. Each holder can read the full wiki through the MCP. |
| WIKIJS_ALLOW_HTTP | Defaults to false. Set to true only if the team has approved sending the Wiki.js credential over HTTP on the private network. |
| WIKIJS_REFRESH_SECONDS | Optional search refresh interval in seconds. Default 300. |
| FORMULA_MCP_ALLOWED_HOST | Optional exact Host header sent by the reverse proxy if it preserves the external hostname. Include its port if present. |
| FORMULA_MCP_HOST_PORT | Optional Compose host port. Default 8765. |

## Deploy on fsaelinux

Use the Compose definition in this repo. By default, it publishes
`127.0.0.1:8765` on the host and forwards to port `8000` in the container.
The dedicated host port leaves `8000` available for MF14 Screen Designer.
For an existing install, update any `FORMULA_MCP_HOST_PORT=8000` setting in
`.env` or the GitHub environment to `8765` before recreating the service.
Point the team's HTTPS reverse proxy at that listener, preserve the Authorization
header and the /mcp path, and distribute the MCP bearer credential to approved
team members. The /healthz endpoint checks process liveness.

For SSH tunnel testing, forward your laptop port to the new host port. For
example, keep the existing laptop URL at port `18000` with
`ssh -N -L 127.0.0.1:18000:127.0.0.1:8765 YOUR_USERNAME@fsaelinux.mines.edu`.

The manual GitHub Actions deployment workflow targets a Linux runner labeled
fsaelinux and the fsaelinux GitHub environment. Set the Wiki.js and MCP tokens
as environment secrets and the connection and proxy settings as environment
variables. The workflow deploys from main. An authorized maintainer can also
run the same Compose command on the host.

Register the HTTPS endpoint using the environment variable that holds your MCP
bearer credential:

```sh
codex mcp add formula-wiki --url https://your-server/mcp --bearer-token-env-var FORMULA_MCP_TOKEN
```

After deployment, verify a search, a hierarchy listing, a full page read, and
a section read against the live wiki.

## Later work

Grafana, InfluxDB, Dozzle, and Altium are deferred. A future FSAE-plugins repo
can distribute the connection setup. Any write capability belongs in a
separate MCP server with its own least-privilege permissions.
