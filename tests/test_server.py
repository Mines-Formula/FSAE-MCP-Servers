import asyncio

import httpx2
import pytest
from formula_mcp.config import Settings
from formula_mcp.server import create_app

TOKEN = "fixture-token-with-more-than-32-characters"
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "tests", "version": "1"},
    },
}
ACCEPT = "application/json, text/event-stream"


def test_http_guards_mcp_and_returns_read_only_tools():
    async def check():
        app = create_app(Settings("https://wiki.example", "wiki-test-token", TOKEN))
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://localhost"
            ) as browser,
        ):
            anonymous = await browser.post("/mcp", json=INIT, headers={"Accept": ACCEPT})
            assert anonymous.status_code == 401

            headers = {"Accept": ACCEPT, "Authorization": f"Bearer {TOKEN}"}
            blocked = await browser.post(
                "/mcp", json=INIT, headers={**headers, "Origin": "https://other.example"}
            )
            assert blocked.status_code == 403

            response = await browser.post("/mcp", json=INIT, headers=headers)
            assert response.status_code == 200
            assert response.json()["result"]["serverInfo"]["name"] == "FSAE MCP Server"

            response = await browser.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                headers=headers,
            )
            tools = response.json()["result"]["tools"]
            assert {tool["name"] for tool in tools} == {
                "wiki_search_pages",
                "wiki_grep",
                "wiki_browse_hierarchy",
                "wiki_read_page",
            }
            assert all(
                tool["annotations"]["readOnlyHint"] and tool["outputSchema"] for tool in tools
            )
            assert (await browser.get("/healthz")).json() == {"status": "ok"}

    asyncio.run(check())


def test_http_upstream_with_credentials_requires_explicit_opt_in():
    with pytest.raises(ValueError, match="WIKIJS_ALLOW_HTTP"):
        Settings("http://wiki.example", "wiki-token", TOKEN)
