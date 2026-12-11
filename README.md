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

You need Codex CLI, SSH access to `fsaelinux`, a campus or GlobalProtect
connection, and the MCP bearer token from a maintainer. The Wiki.js API token
stays with the running MCP service.

1. In a **local terminal on your laptop**, open the tunnel. Replace
   `YOUR_SSH_USERNAME` with your server login and leave this terminal open.

   ```bash
   ssh -o ExitOnForwardFailure=yes -N -L 127.0.0.1:18000:127.0.0.1:8765 YOUR_SSH_USERNAME@fsaelinux.mines.edu
   ```

2. Open a second local terminal and check the tunnel. A healthy process
   returns `{"status":"ok"}`.

   ```bash
   curl --max-time 5 -fsS http://127.0.0.1:18000/healthz
   ```

3. Register the endpoint once. Use `codex mcp get formula-wiki` to check an
   existing registration. If it already points to this URL and uses the
   bearer-token environment variable or the Windows helper below, reuse it.

   ```bash
   codex mcp add formula-wiki --url http://127.0.0.1:18000/mcp --bearer-token-env-var FORMULA_MCP_TOKEN
   ```

4. If you use the Windows helper below, start a fresh Codex session. For the
   bearer-token environment method, run the first line below by itself. Paste the
   value of `FORMULA_MCP_TOKEN` at the hidden prompt and press Enter. Run the
   second line in the same terminal to start a fresh Codex process with that
   value in its environment.

   ```bash
   IFS= read -r -s -p 'Paste FORMULA_MCP_TOKEN: ' FORMULA_MCP_TOKEN
   FORMULA_MCP_TOKEN="$FORMULA_MCP_TOKEN" codex
   ```

   A Codex window that is already open keeps its existing environment. If a
   fresh session still reports a missing variable, the Windows SSH helper
   below can provide the header when Codex starts the connection.

### Optional Windows credential helper for fsaelinux

Use this if you are authorized to read the running MCP container's environment
over SSH and your Codex build supports `http_headers_helper`. It was tested
with Codex CLI 0.172.0. The helper fetches the current bearer over SSH and
passes it to Codex through stdout. Keep the helper in your local Codex directory
and let Codex invoke it so the credential stays out of your terminal and config.
It requires Python 3 and an SSH key that works in batch mode.

1. Save the following as `~/.codex/formula-wiki-http-auth.py`. Replace
   `YOUR_SSH_USERNAME` with your server login.

   ```python
   import json
   import re
   import subprocess

   result = subprocess.run(
       [
           r"C:\Windows\System32\OpenSSH\ssh.exe",
           "-T",
           "-o",
           "BatchMode=yes",
           "-o",
           "StrictHostKeyChecking=yes",
           "-o",
           "ConnectTimeout=5",
           "YOUR_SSH_USERNAME@fsaelinux.mines.edu",
           "docker exec formula-mcp-formula-mcp-1 printenv FORMULA_MCP_TOKEN",
       ],
       capture_output=True,
       text=True,
       timeout=8,
   )
   token = result.stdout.strip()
   if result.returncode or not re.fullmatch(r"[!-~]{32,}", token):
       raise SystemExit("Could not fetch the Formula Wiki MCP credential over SSH.")
   print(json.dumps({"Authorization": "Bearer " + token}))
   ```

2. In `~/.codex/config.toml`, replace the existing
   `[mcp_servers.formula-wiki]` entry with the following. Replace both paths
   with your actual paths. Run `python -c "import sys; print(sys.executable)"`
   to find the Python executable.

   ```toml
   [mcp_servers.formula-wiki]
   url = "http://127.0.0.1:18000/mcp"
   http_headers_helper = '"C:\path\to\python.exe" "C:\Users\YOUR_WINDOWS_USERNAME\.codex\formula-wiki-http-auth.py"'
   ```

3. Keep the tunnel open and start a fresh Codex session. You can now start
   Codex without exporting a token.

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

Ask Codex to use `formula-wiki` or `formula-wiki-local`, depending on which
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
| Laptop health check fails | For fsaelinux, confirm the VPN and the SSH tunnel to port `8765`. For laptop Compose, run `docker compose ps`. |
| Health works but Codex reports `401` or a missing token | Check the registration with `codex mcp get NAME`. Start a fresh process with the current `FORMULA_MCP_TOKEN`, or check SSH batch-mode access if using the Windows helper. |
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
| WIKIJS_BASE_URL | Base URL for links returned to users. Also used for requests to Wiki.js by default. |
| WIKIJS_UPSTREAM_URL | Optional base URL for the MCP service's requests to Wiki.js. Leave blank when the service can reach `WIKIJS_BASE_URL` directly. |
| WIKIJS_API_TOKEN | Wiki.js API token with read access to all intended pages. |
| FORMULA_MCP_TOKEN | Separate random bearer token of at least 32 characters. Each holder can read the full wiki through the MCP. |
| WIKIJS_ALLOW_HTTP | Defaults to false. Set to true only if the team has approved sending the Wiki.js credential over HTTP on the private network. |
| WIKIJS_REFRESH_SECONDS | Maximum snapshot age in seconds. Default 300. Set to 0 to rebuild on every search, grep, or browse call. |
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
variables. The workflow deploys from main.

If `fsaelinux.mines.edu` resolves to a loopback address inside the MCP
container, set `WIKIJS_UPSTREAM_URL` to the Wiki.js address reachable from
the container. On fsaelinux this can be the server's campus IP with port
`4000`. Keep the team hostname in `WIKIJS_BASE_URL` so returned links use
that hostname. Use `WIKIJS_ALLOW_HTTP=true` only for the approved private
HTTP connection. Set the upstream URL in the `fsaelinux` GitHub environment
for workflow deploys or in the server's `.env` for manual deploys.

For manual deployment, run these commands from the checkout with the
server's `.env` next to `compose.yml`.

```sh
docker compose config --quiet &&
  docker compose up --build --detach --wait --wait-timeout 90
```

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
