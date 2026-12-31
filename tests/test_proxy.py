"""Opt-in smoke test against the local Compose stack with disposable credentials."""

import os

import httpx2
import pytest
from test_server import ACCEPT, INIT


@pytest.mark.skipif(os.getenv("TEST_MCP_PROXY") != "1", reason="requires local Compose stack")
def test_proxy_guards_and_discovery():
    headers = {"Host": "fsaelinux.mines.edu:8766", "Accept": ACCEPT}
    with httpx2.Client(base_url="http://127.0.0.1:8766", headers=headers, trust_env=False) as http:
        assert http.get("/healthz").status_code == 404
        assert http.post("/mcp/", json=INIT).status_code == 404
        assert http.post("/mcp", json=INIT, headers={"Host": "other.test"}).status_code == 421
        assert (
            http.post("/mcp", json=INIT, headers={"Host": "fsaelinux.mines.edu"}).status_code == 421
        )
        origin = {"Origin": "https://other.test"}
        assert http.post("/mcp", json=INIT, headers=origin).status_code == 403
        assert http.post("/mcp", content=b"x" * 65537).status_code == 413
        assert (
            http.post(
                "/mcp", content=b"{", headers={"Content-Type": "application/json"}
            ).status_code
            == 400
        )
        assert (
            http.post("/mcp", json=INIT, headers={"MCP-Protocol-Version": "bad"}).status_code == 400
        )
        duplicate = [("Authorization", "Bearer a"), ("Authorization", "Bearer b")]
        assert http.post("/mcp", json=INIT, headers=duplicate).status_code == 400
        for extra in ({}, {"Authorization": "Bearer invalid"}):
            response = http.post("/mcp", json=INIT, headers=extra)
            assert response.status_code == 200
            assert response.json()["result"]["protocolVersion"] == INIT["params"]["protocolVersion"]
        listing = http.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert {tool["name"] for tool in listing.json()["result"]["tools"]} == {
            "wiki_search_pages",
            "wiki_grep",
            "wiki_browse_hierarchy",
            "wiki_read_page",
        }
