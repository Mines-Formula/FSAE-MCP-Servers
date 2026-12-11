"""Read-only transport for the Wiki.js catalog and published page views."""

import asyncio

import httpx2
from bs4 import BeautifulSoup
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import TypeAdapter, ValidationError

from .models import PageRecord

CATALOG_QUERY = """
query WikiCatalog {
  pages { list { id path title locale isPublished isPrivate } }
}
"""
CATALOG_RESPONSE = TypeAdapter(list[PageRecord])


class WikiError(ToolError):
    """An actionable wiki error that is safe to return to an MCP client."""


class PageUnavailable(WikiError):
    """A page is missing or the upstream reader cannot view it."""


class WikiClient:
    def __init__(
        self, http: httpx2.AsyncClient, base_url: str, token: str | None, *, upstream_url: str = ""
    ):
        self.http = http
        self.base_url = base_url.rstrip("/")
        self._upstream_url = (upstream_url or self.base_url).rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    async def catalog(self) -> list[PageRecord]:
        # The fixed GraphQL query lists metadata. It cannot issue mutations.
        try:
            response = await self.http.post(
                f"{self._upstream_url}/graphql",
                headers=self.headers,
                json={"query": CATALOG_QUERY},
                follow_redirects=False,
            )
            if response.status_code in (401, 403):
                raise WikiError("Wiki.js denied catalog access. Check the wiki reader credential.")
            response.raise_for_status()
        except httpx2.HTTPError:
            raise WikiError(
                "Could not reach the Wiki.js catalog. Check the upstream URL and network."
            ) from None

        try:
            data = response.json()
            if data.get("errors"):
                raise WikiError(
                    "Wiki.js rejected the catalog read. Check the reader credential and API schema."
                )
            records = CATALOG_RESPONSE.validate_python(data["data"]["pages"]["list"])
            return [page for page in records if page.is_published and not page.is_private]
        except (AttributeError, KeyError, TypeError, ValueError, ValidationError):
            raise WikiError(
                "Wiki.js returned an unexpected page catalog. Check the API schema."
            ) from None

    async def page(self, record: PageRecord) -> str:
        # Wiki.js 2.x GraphQL page resolvers require edit/delete rights. The ordinary
        # page view enforces read permissions and publication rules using the same reader.
        try:
            response = await self.http.get(
                record.reference(self._upstream_url).url,
                headers=self.headers,
                follow_redirects=False,
            )
            if response.status_code == 401:
                raise WikiError("Wiki.js rejected the reader credential. Check the API token.")
            location = response.headers.get("Location", "")
            if response.status_code in (403, 404) or (
                response.is_redirect and location.split("?", 1)[0] == "/login"
            ):
                raise PageUnavailable("Wiki.js denied read access or the page no longer exists.")
            response.raise_for_status()
        except httpx2.HTTPError:
            raise WikiError(
                "Could not read the Wiki.js page. Check the upstream URL and network."
            ) from None

        return await asyncio.to_thread(self._article_html, response.text, record)

    @staticmethod
    def _article_html(html: str, record: PageRecord) -> str:
        # Read the article slot. Navigation, comments, and wrapper metadata do not enter the index.
        soup = BeautifulSoup(html, "html.parser")
        page = soup.select_one("#root > page")
        if page is None:
            raise WikiError(
                "Wiki.js did not return a page view. Check the reader's access and wiki version."
            )
        if (page.get(":page-id"), page.get("path"), page.get("locale")) != (
            str(record.id),
            record.path,
            record.locale,
        ):
            raise WikiError("The Wiki.js page changed during the read. Search or browse again.")
        contents = page.find("template", attrs={"slot": "contents"}, recursive=False)
        if contents is None:
            raise WikiError("Wiki.js did not return an article body. Check the wiki version.")
        return contents.decode_contents()
