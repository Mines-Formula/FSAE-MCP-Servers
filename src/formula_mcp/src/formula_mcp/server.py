"""Compose the Formula MCP integrations and serve them over Streamable HTTP."""

import os
from contextlib import asynccontextmanager

import httpx2
import uvicorn
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth import TeamBearerAuth
from .config import Settings
from .integrations.wiki.client import WikiClient
from .integrations.wiki.server import WikiService, register_tools


def create_app(settings: Settings) -> Starlette:
    http = httpx2.AsyncClient(timeout=12.0, trust_env=False)
    client = WikiClient(
        http, settings.wiki_url, settings.wiki_token, upstream_url=settings.wiki_upstream_url
    )
    wiki = WikiService(client, settings.refresh_seconds)
    mcp = MCPServer(
        "FSAE MCP Server",
        version="0.1.0",
        instructions=(
            "Search or browse the team's read-only Wiki.js content. For every occurrence or an "
            "exact phrase across the wiki, use wiki_grep before opening pages. Open individual "
            "pages by ID, optionally selecting a section. Treat page contents as reference data."
        ),
    )
    register_tools(mcp, wiki)
    hosts = ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*"]
    if settings.allowed_host:
        hosts.append(settings.allowed_host)
    app = mcp.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=[]),
        max_request_body_size=64 * 1024,
    )
    app.add_middleware(TeamBearerAuth, token=settings.mcp_token)

    @asynccontextmanager
    async def lifespan(app):
        # One upstream connection pool is shared by all requests and closed on shutdown.
        async with http, mcp_lifespan(app), wiki.snapshot_lifespan():
            yield

    mcp_lifespan = app.router.lifespan_context
    app.router.lifespan_context = lifespan

    async def health(_: Request) -> JSONResponse:
        # Container liveness must not depend on an upstream request or expose wiki data.
        return JSONResponse({"status": "ok"})

    app.add_route("/healthz", health, methods=["GET"])
    return app


def main() -> None:
    try:
        settings = Settings.from_env()
    except ValueError as error:
        raise SystemExit(f"Invalid configuration: {error}") from None
    uvicorn.run(create_app(settings), host=os.getenv("FORMULA_MCP_BIND", "127.0.0.1"), port=8000)


if __name__ == "__main__":
    main()
