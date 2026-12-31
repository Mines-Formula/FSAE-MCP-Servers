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
| wiki_grep | Find every literal occurrence in published article text. Returns counts and short snippets grouped by page, with links and heading anchors when available. |
| wiki_browse_hierarchy | List immediate pages and branches under a path. Start with an empty path and use the returned locales as needed. |
| wiki_read_page | Read a current page by ID, or select a section by exact title or anchor. Use next_offset and revision to continue a long result. |

Search, grep, and browsing share a small in-memory snapshot of published pages
that the Wiki.js reader can open. The server loads it at startup and starts
refreshing it in the background at 80% of its configured lifetime. Search,
grep, and browse use the current snapshot until it expires. If no valid
snapshot is available, those calls return a temporary error while the server
continues refreshing. A page read fetches the current content directly.
Drafts, personal pages, and pages denied by Wiki.js are excluded.
The initial load checks the full catalog and its published pages, so a large
or slow wiki may increase startup time before the health endpoint responds.

### Find every occurrence of a word or phrase

Ask Codex to use `wiki_grep` for a wiki-wide occurrence search. For example:

> Use `wiki_grep` to find every occurrence of `DAQ`. Give me the total and
> group the matching snippets by page with links.

The default is a case-insensitive substring match. Set `whole_word: true`
to count standalone terms, or `case_sensitive: true` to match capitalization.
For a multi-word phrase, grep normalizes whitespace within a text block,
including inline formatting. It counts non-overlapping matches in article
text, headings, and code. Page titles, link destinations, and navigation
elements outside the article are excluded. Use ranked search when the page
title or related keywords matter.

The response includes `match_count` and `page_count` for the entire query.
Each page group shows that page's total match count and the snippets in the
current batch. By default the tool returns up to 50 snippets, with a maximum of
100 per call. Use `limit: 0` for counts without snippets.

When `next_offset` is present, pass it as `offset` on another `wiki_grep` call,
with the returned `snapshot_revision` and the same phrase and filters. A
null `next_offset` marks the last batch. If the wiki or query changed since
the last batch, restart from offset zero. A page read is useful when you need
context beyond the matched snippets.

## Local setup

Use [the team server](#connect-your-laptop-to-fsaelinux) for day-to-day testing.
Use [a local container](#run-the-mcp-container-on-your-laptop) when you need to
test changes to the MCP itself. The commands below use Bash, including Git Bash
on Windows. In Windows PowerShell, use `curl.exe` for the health check.

### Connect your laptop to fsaelinux

Connect to Mines GlobalProtect and follow the [FSAEPlugin installation instructions](https://github.com/Mines-Formula/FSAEPlugin).
Once [the proxy is deployed](#deploy-on-fsaelinux), the plugin uses
`http://fsaelinux.mines.edu:8766/mcp`. Members need no Formula tokens.

### Run the MCP container on your laptop

You need Docker with Compose, a connection to Wiki.js from Docker, and a
read-only Wiki.js API token. A Wiki.js admin must enable **Administration →
API Access** and issue a token with page-read access to the intended published
pages. [Wiki.js API setup](https://docs.requarks.io/dev/api)

1. From the repo root, create a local `.env` from the template. The conditional
   copy preserves an existing file. Open it in your editor, such as `nvim .env`.

   ```bash
   umask 077
   [ -f .env ] || cp .env.example .env
   ```

2. Fill in the three required values. Generate a separate MCP bearer token
   with `openssl rand -hex 32` and paste the output into the local file. For
   `WIKIJS_BASE_URL`, use the base URL with no `/graphql` suffix. The
   example uses the team wiki's HTTP address. Use an HTTPS address if one is
   available, or set `WIKIJS_ALLOW_HTTP=true` for HTTP only when the team has
   approved sending the Wiki.js credential over that private connection.

   ```dotenv
   WIKIJS_BASE_URL=http://fsaelinux.mines.edu:4000
   WIKIJS_API_TOKEN=<read-only Wiki.js API token>
   FORMULA_MCP_TOKEN=<your generated MCP bearer token>
   WIKIJS_ALLOW_HTTP=true
   FORMULA_MCP_HOST_PORT=8765
   ```

   Keep `.env` local to the machine running Compose. Git ignores it.

3. Validate the configuration without printing the tokens, then build and
   start the service.

   ```bash
   docker compose config --quiet && docker compose up --build --detach --wait
   curl --max-time 5 -fsS http://127.0.0.1:8765/healthz
   ```

4. Register the laptop container under a separate name so you can keep the
   team-server registration. At the hidden prompt, use the MCP bearer token
   you generated for your local container. Run each line separately.

   ```bash
   codex mcp add formula-wiki-local --url http://127.0.0.1:8765/mcp --bearer-token-env-var FORMULA_MCP_TOKEN
   IFS= read -r -s -p 'Paste the local FORMULA_MCP_TOKEN: ' FORMULA_MCP_TOKEN
   FORMULA_MCP_TOKEN="$FORMULA_MCP_TOKEN" codex
   ```

   If you set a different host port in `.env`, use that port for both the
   health check and the Codex URL. When you're done with the laptop container,
   stop it from the same repo with `docker compose down`.

### Verify the wiki tools in Codex

Ask Codex to use `formula` or `formula-wiki-local`, depending on which
endpoint you set up. This test uses a known team wiki result:

> Use the Formula Wiki MCP to search for `all the data` and show the top
> three results with links. Open `AllYouNeedToKnowATD5`, list its headings,
> and read one section. Then browse the wiki root and find the branch that
> contains that page.

Look for successful calls to `wiki_search_pages`, `wiki_read_page`, and
`wiki_browse_hierarchy`. Read requests return a `next_offset` and a
`revision` when more content is available. Pass both back to continue.

Also try the [wiki-wide grep example](#find-every-occurrence-of-a-word-or-phrase).
Check that Codex calls `wiki_grep` and can report counts and snippets directly.

| Symptom | What to check |
| --- | --- |
| Compose reports a missing variable | Use a populated `.env` next to `compose.yml` and run `docker compose config --quiet`. |
| Team endpoint unavailable | Check GlobalProtect and proxy access to port 8766. For local Compose, run `docker compose ps`. |
| HTTP 401 | Check that the proxy and MCP service use the same bearer. Direct requests to the loopback backend require authentication. |
| Codex connects but the wiki tool reports a catalog failure | Check that Wiki.js API Access is enabled and that `WIKIJS_API_TOKEN` is current. The Wiki.js URL must resolve from the MCP container. |
| An exact search returns zero results | Try keywords with spaces, such as `all the data`. A successful tool call may return an empty result list. |

`/healthz` checks that the MCP process is reachable. A successful wiki tool
call also exercises MCP authentication and the upstream Wiki.js connection.

### Develop without Docker

Install Python 3.12 or later, then install the repo and run the checks:

```bash
python -m pip install ".[dev]"
python -m ruff check .
python -m ruff format --check .
python -m pytest -q
```

The [fixture evaluation](tests/wiki_evaluation.xml) records 10 search and
navigation tasks. To run the Python service directly, set the required
environment variables in the shell and run `formula-mcp`. It listens on
`127.0.0.1:8000`. Its settings come from the process environment.

### Environment variables

| Variable | Purpose |
| --- | --- |
| WIKIJS_BASE_URL | Wiki.js base URL reachable by the MCP process. |
| WIKIJS_API_TOKEN | Wiki.js API token with read access to all intended pages. |
| FORMULA_MCP_TOKEN | Separate random bearer token of at least 32 characters. Each holder can read the full wiki through the MCP. |
| WIKIJS_ALLOW_HTTP | Defaults to false. Set to true only if the team has approved sending the Wiki.js credential over HTTP on the private network. |
| WIKIJS_REFRESH_SECONDS | Maximum snapshot age in seconds. Default 300. Set to 0 to rebuild on every search, grep, or browse call. |
| FORMULA_MCP_ALLOWED_HOST | Optional exact Host header sent by the reverse proxy if it preserves the external hostname. Include its port if present. |
| FORMULA_MCP_HOST_PORT | Optional Compose host port. Default 8765. |
| FORMULA_MCP_PROXY_BIND | Host IPv4 address for port 8766. Defaults to 127.0.0.1. |

## Deploy on fsaelinux

The dedicated Nginx container forwards only `/mcp` from port 8766 to
`formula-mcp:8000/mcp` on the Compose network. MFHome keeps port 80.
The existing direct listener stays on `127.0.0.1:8765` by default.

**Network approval required.** Keep the default loopback binding until the
network administrator confirms TCP 8766 is restricted to authorized clients,
including Docker forwarding and any IPv6 paths. Set `FORMULA_MCP_PROXY_BIND`
to the approved server interface address only after that check. Binding an
address alone does not enforce VPN access. Anyone with equivalent access
can use the wiki reader's permissions. HTTP provides no end-to-end encryption
or integrity protection.

The proxy checks the external Host and sets the upstream Host to the allowed
loopback value. It preserves Origin and MCP headers and limits bodies to
64 KiB. The bundled Nginx JavaScript module replaces client Authorization
with the bearer from the container environment. Only the backend receives
`WIKIJS_API_TOKEN`. Keep Docker access restricted and avoid printing resolved
Compose settings, environment values or authorization headers.

1. Use the existing protected `.env` or the manual deployment workflow on
   main with the `fsaelinux` environment. Set the bind address in the same
   deployment source, as an environment variable in GitHub Actions or in
   `.env` for manual deployment. Keep both tokens in the existing secret store.
2. For a manual deployment from an updated checkout, run:

   ```sh
   docker compose config --quiet
   docker compose up -d --build --wait
   docker compose exec -T mcp-proxy nginx -t
   docker compose ps
   ```

3. Check `curl -fsS --max-time 5 http://127.0.0.1:8765/healthz`. An anonymous
   POST to `http://127.0.0.1:8765/mcp` must still return 401. On a disposable
   local stack with dummy tokens and the default proxy bind, run
   `TEST_MCP_PROXY=1 python -m pytest -q` to include the proxy smoke test.
4. After enabling the approved address, verify [initialization and tool calls](https://github.com/Mines-Formula/FSAEPlugin/blob/main/docs/maintainers.md)
   from GlobalProtect and confirm denial from an unauthorized network before
   distributing the updated plugin. Verify MFHome still responds normally.

For rollback, run `docker compose stop mcp-proxy` and restore the loopback
bind in the deployment source before the next deployment. The authenticated
backend remains available locally. Recreate both services together when
rotating the bearer.

## Later work

Grafana, InfluxDB, Dozzle, and Altium are deferred. Any write capability belongs in a
separate MCP server with its own least-privilege permissions.
