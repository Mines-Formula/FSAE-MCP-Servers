import asyncio

import httpx2
import pytest
from formula_mcp.config import Settings
from formula_mcp.integrations.wiki.client import WikiClient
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


@pytest.mark.parametrize("refresh_seconds", [300, 0])
def test_http_guards_mcp_and_returns_read_only_tools(monkeypatch, refresh_seconds):
    catalog_calls = []

    async def catalog(client):
        catalog_calls.append(client)
        return []

    monkeypatch.setattr(WikiClient, "catalog", catalog)

    async def check():
        app = create_app(
            Settings(
                "https://wiki.example", "wiki-test-token", TOKEN, refresh_seconds=refresh_seconds
            )
        )
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://localhost"
            ) as browser,
        ):
            assert len(catalog_calls) == (1 if refresh_seconds else 0)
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
            for request_id in (3, 4):
                response = await browser.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "tools/call",
                        "params": {"name": "wiki_grep", "arguments": {"phrase": "DAQ"}},
                    },
                    headers=headers,
                )
                result = response.json()["result"]
                assert not result.get("isError")
                assert result["structuredContent"]["match_count"] == 0
            assert len(catalog_calls) == (1 if refresh_seconds else 2)
            assert (await browser.get("/healthz")).json() == {"status": "ok"}

    asyncio.run(check())


def test_http_upstream_with_credentials_requires_explicit_opt_in():
    with pytest.raises(ValueError, match="WIKIJS_ALLOW_HTTP"):
        Settings("http://wiki.example", "wiki-token", TOKEN)


def test_upstream_url_is_loaded_from_environment(monkeypatch):
    monkeypatch.setenv("WIKIJS_BASE_URL", "https://wiki.example")
    monkeypatch.setenv("WIKIJS_UPSTREAM_URL", "http://wiki.internal:4000")
    monkeypatch.setenv("WIKIJS_API_TOKEN", "wiki-token")
    monkeypatch.setenv("FORMULA_MCP_TOKEN", TOKEN)
    monkeypatch.setenv("WIKIJS_ALLOW_HTTP", "true")
    assert Settings.from_env().wiki_upstream_url == "http://wiki.internal:4000"


@pytest.mark.parametrize(
    ("upstream_url", "message"),
    [
        ("http://wiki.internal:4000", "WIKIJS_ALLOW_HTTP"),
        ("https://user:pass@wiki.internal", "WIKIJS_UPSTREAM_URL"),
        ("https://wiki.internal?query=value", "WIKIJS_UPSTREAM_URL"),
        ("https://wiki.internal#section", "WIKIJS_UPSTREAM_URL"),
    ],
)
def test_upstream_url_applies_wiki_url_safety_checks(upstream_url, message):
    with pytest.raises(ValueError, match=message):
        Settings("https://wiki.example", "wiki-token", TOKEN, wiki_upstream_url=upstream_url)
