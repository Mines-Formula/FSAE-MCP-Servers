"""Wiki workflows and their read-only MCP tool registrations."""

import asyncio
import re
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic
from typing import Annotated

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from .client import PageUnavailable, WikiClient, WikiError
from .content import parse_document
from .models import PageRecord, ReadResult, SearchHit, SearchResult, TreeEntry, TreeResult

WORDS = re.compile(r"[^\W_]+")
MAX_READ_CHARS = 16_000
READ_ONLY = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True
)


def tokens(value: str) -> tuple[str, ...]:
    return tuple(WORDS.findall(value.casefold()))


@dataclass(frozen=True)
class IndexedPage:
    record: PageRecord
    title: str
    headings: tuple[str, ...]
    text: str
    terms: frozenset[str]

    @staticmethod
    async def build(client: WikiClient, record: PageRecord) -> "IndexedPage":
        html = await client.page(record)
        document = parse_document(html, record.reference(client.base_url).url)
        return IndexedPage(
            record,
            " ".join(tokens(record.title)),
            tuple(" ".join(tokens(heading.title)) for heading in document.headings),
            document.body_text,
            frozenset(tokens(f"{record.title} {document.body_text}")),
        )

    def rank(self, query: tuple[str, ...]) -> tuple[int, ...]:
        phrase = " ".join(query)
        title_terms = set(self.title.split())
        heading_terms = {term for heading in self.headings for term in heading.split()}
        return (
            int(phrase == self.title),
            int(f" {phrase} " in f" {self.title} "),
            int(any(f" {phrase} " in f" {heading} " for heading in self.headings)),
            len(title_terms.intersection(query)),
            len(heading_terms.intersection(query)),
            int(f" {phrase} " in f" {' '.join(tokens(self.text))} "),
        )

    def excerpt(self, query: tuple[str, ...]) -> str:
        # Begin near the first matching word, using source spans to preserve original text.
        start = next(
            (match.start() for match in WORDS.finditer(self.text) if match[0].casefold() in query),
            0,
        )
        left = max(0, start - 65)
        right = left + 220
        return (
            ("..." if left else "")
            + self.text[left:right]
            + ("..." if right < len(self.text) else "")
        )


class WikiService:
    def __init__(self, client: WikiClient, refresh_seconds: int):
        self.client = client
        self.refresh_seconds = refresh_seconds
        self._index: dict[int, IndexedPage] = {}
        self._expires = float("-inf")
        self._refresh_lock = asyncio.Lock()

    async def _search_index(self) -> dict[int, IndexedPage]:
        async with self._refresh_lock:
            if monotonic() < self._expires:
                return self._index

            records = await self.client.catalog()
            slots = asyncio.Semaphore(8)

            async def resolve(record: PageRecord) -> IndexedPage | None:
                async with slots:
                    try:
                        return await IndexedPage.build(self.client, record)
                    except PageUnavailable:
                        # The catalog does not enforce all tag and publication rules.
                        # Only pages the normal browser route serves enter the snapshot.
                        return None

            # Recheck visibility even when metadata is unchanged, so permission and
            # publication-window changes take effect when the snapshot is refreshed.
            results = await asyncio.gather(
                *(resolve(record) for record in records), return_exceptions=True
            )
            updated: dict[int, IndexedPage] = {}
            for result in results:
                if isinstance(result, BaseException):
                    raise result
                if result is not None:
                    updated[result.record.id] = result
            if records and not updated:
                raise WikiError(
                    "Wiki.js denied read access to all catalog pages. Check the reader credential."
                )
            self._index = updated
            self._expires = monotonic() + self.refresh_seconds
            return updated

    async def search(self, query: str, limit: int, locale: str | None = None) -> SearchResult:
        terms = tokens(query)
        if not terms:
            raise WikiError("Enter search text with at least one letter or number.")
        index = await self._search_index()
        matching = [
            page
            for page in index.values()
            if (locale is None or page.record.locale == locale) and page.terms.issuperset(terms)
        ]
        matching.sort(key=lambda page: (page.record.locale, page.record.path))
        matching.sort(key=lambda page: page.rank(terms), reverse=True)
        return SearchResult(
            hits=[
                SearchHit(
                    page=page.record.reference(self.client.base_url), excerpt=page.excerpt(terms)
                )
                for page in matching[:limit]
            ]
        )

    async def browse(self, path: str, locale: str, offset: int, limit: int) -> TreeResult:
        catalog = [page.record for page in (await self._search_index()).values()]
        parent = path.strip("/")
        prefix = f"{parent}/" if parent else ""
        entries: dict[str, TreeEntry] = {}
        for record in catalog:
            if (
                record.locale != locale
                or not record.path.startswith(prefix)
                or record.path == parent
            ):
                continue
            child, sep, _ = record.path.removeprefix(prefix).partition("/")
            child_path = prefix + child
            entry = entries.setdefault(
                child_path, TreeEntry(path=child_path, page=None, has_children=False)
            )
            if sep:
                entry.has_children = True
            else:
                entry.page = record.reference(self.client.base_url)
        paths = sorted(entries, key=lambda value: (value.casefold(), value))
        end = offset + limit
        return TreeResult(
            path=parent,
            locale=locale,
            entries=[entries[key] for key in paths[offset:end]],
            next_offset=end if end < len(paths) else None,
            locales=sorted({record.locale for record in catalog}),
        )

    async def read(
        self,
        page_id: int,
        section: str | None,
        offset: int,
        limit: int,
        revision: str | None = None,
    ) -> ReadResult:
        catalog = await self.client.catalog()
        page = next((record for record in catalog if record.id == page_id), None)
        if page is None:
            raise PageUnavailable("Wiki page was not found. Search or browse for its current ID.")
        reference = page.reference(self.client.base_url)
        document = parse_document(await self.client.page(page), reference.url)
        # Hash rendered content because Wiki.js may serve a cached page with an
        # updated-at value different from its GraphQL catalog.
        current_revision = sha256(document.markdown.encode()).hexdigest()
        if revision is not None and current_revision != revision:
            raise WikiError("This page changed. Read it again from offset 0 without a revision.")
        heading, content = document.select(section) if section else (None, document.markdown)

        # Prefer a line break near the limit. Offsets still reconstruct the original exactly.
        end = min(offset + limit, len(content))
        if end < len(content):
            boundary = content.rfind("\n", offset + limit // 2, end)
            if boundary != -1:
                end = boundary + 1
        return ReadResult(
            page=reference,
            headings=list(document.headings),
            section=heading,
            content=content[offset:end],
            next_offset=end if end < len(content) else None,
            revision=current_revision,
        )


def register_tools(mcp: MCPServer, wiki: WikiService) -> None:
    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def wiki_search_pages(
        query: Annotated[
            str, Field(min_length=1, max_length=200, description="Keywords, e.g. DAQ checkout")
        ],
        limit: Annotated[int, Field(ge=1, le=25)] = 10,
        locale: Annotated[
            str, Field(min_length=1, max_length=32, description="Optional locale, e.g. en")
        ]
        | None = None,
    ) -> SearchResult:
        """Find pages by title, heading and text. Results contain page IDs, links and excerpts."""
        return await wiki.search(query, limit, locale)

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def wiki_browse_hierarchy(
        path: Annotated[
            str,
            Field(max_length=1024, description="Parent path, e.g. electrical/daq; empty for root"),
        ] = "",
        locale: Annotated[str, Field(min_length=1, max_length=32)] = "en",
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 30,
    ) -> TreeResult:
        """List one level of the wiki tree. Follow a child branch or read a page by ID."""
        return await wiki.browse(path, locale, offset, limit)

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def wiki_read_page(
        page_id: Annotated[
            int, Field(ge=1, le=2_147_483_647, description="ID from search or hierarchy")
        ],
        section: Annotated[
            str, Field(min_length=1, max_length=250, description="Exact heading title or #anchor")
        ]
        | None = None,
        offset: Annotated[
            int, Field(ge=0, description="Start at 0 or use the preceding next_offset")
        ] = 0,
        limit: Annotated[
            int,
            Field(
                ge=256,
                description=f"Requested Markdown characters per response, capped at {MAX_READ_CHARS}.",
            ),
        ] = 8_000,
        revision: Annotated[
            str, Field(max_length=100, description="Revision from the preceding chunk")
        ]
        | None = None,
    ) -> ReadResult:
        """Read current Markdown, or one section including its subsections. Continue with next_offset."""
        return await wiki.read(page_id, section, offset, min(limit, MAX_READ_CHARS), revision)
