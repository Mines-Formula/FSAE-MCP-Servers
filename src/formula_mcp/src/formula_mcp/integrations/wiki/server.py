"""Wiki workflows and their read-only MCP tool registrations."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic
from typing import Annotated

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from .client import PageUnavailable, WikiClient, WikiError
from .content import TextBlock, parse_document
from .grep import scan_pages
from .models import (
    GrepResult,
    PageRecord,
    ReadResult,
    SearchHit,
    SearchResult,
    TreeEntry,
    TreeResult,
)

WORDS = re.compile(r"[^\W_]+")
logger = logging.getLogger(__name__)
MAX_READ_CHARS = 16_000
MAX_GREP_MATCHES = 100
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
    blocks: tuple[TextBlock, ...]

    @staticmethod
    async def build(client: WikiClient, record: PageRecord) -> "IndexedPage":
        html = await client.page(record)
        return await asyncio.to_thread(
            IndexedPage.from_html, record, html, record.reference(client.base_url).url
        )

    @staticmethod
    def from_html(record: PageRecord, html: str, url: str) -> "IndexedPage":
        document = parse_document(html, url, index_blocks=True)
        return IndexedPage(
            record,
            " ".join(tokens(record.title)),
            tuple(" ".join(tokens(heading.title)) for heading in document.headings),
            document.body_text,
            frozenset(tokens(f"{record.title} {document.body_text}")),
            document.blocks,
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


@dataclass(frozen=True)
class WikiSnapshot:
    pages: dict[int, IndexedPage]
    revision: str

    @classmethod
    def from_pages(cls, pages: dict[int, IndexedPage]) -> "WikiSnapshot":
        # A refresh with the same visible content preserves grep continuations.
        revision = sha256()
        for page_id in sorted(pages):
            page = pages[page_id]
            revision.update(page.record.model_dump_json().encode())
            for block in page.blocks:
                revision.update(json.dumps((block.text, block.anchor), ensure_ascii=False).encode())
        return cls(pages, revision.hexdigest())


class WikiService:
    def __init__(self, client: WikiClient, refresh_seconds: int):
        self.client = client
        self.refresh_seconds = refresh_seconds
        self._snapshot = WikiSnapshot({}, "")
        self._expires = float("-inf")
        self._refresh_lock = asyncio.Lock()

    async def _search_index(self) -> WikiSnapshot:
        if self.refresh_seconds == 0:
            return await self._refresh_index()
        if monotonic() >= self._expires:
            raise WikiError("The wiki index is temporarily unavailable. Try again shortly.")
        return self._snapshot

    @asynccontextmanager
    async def snapshot_lifespan(self) -> AsyncIterator[None]:
        if self.refresh_seconds == 0:
            yield
            return

        initial_delay = await self._refresh_and_get_delay()
        worker = asyncio.create_task(self._maintain_snapshot(initial_delay))
        try:
            yield
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker

    async def _maintain_snapshot(self, delay: float) -> None:
        while True:
            await asyncio.sleep(delay)
            delay = await self._refresh_and_get_delay()

    async def _refresh_and_get_delay(self) -> float:
        try:
            await self._refresh_index()
        except WikiError as exc:
            logger.warning("Wiki snapshot refresh failed; will retry: %s", exc)
        except Exception as exc:  # noqa: BLE001 - keep the refresh worker alive after parser failures
            logger.error("Wiki snapshot refresh failed with %s; will retry", type(exc).__name__)
        else:
            return self.refresh_seconds * 0.8
        return min(5, self.refresh_seconds * 0.2)

    async def _refresh_index(self) -> WikiSnapshot:
        async with self._refresh_lock:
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
            self._snapshot = await asyncio.to_thread(WikiSnapshot.from_pages, updated)
            self._expires = monotonic() + self.refresh_seconds
            return self._snapshot

    async def search(self, query: str, limit: int, locale: str | None = None) -> SearchResult:
        terms = tokens(query)
        if not terms:
            raise WikiError("Enter search text with at least one letter or number.")
        snapshot = await self._search_index()
        matching = [
            page
            for page in snapshot.pages.values()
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

    async def grep(
        self,
        phrase: str,
        case_sensitive: bool,
        whole_word: bool,
        locale: str | None,
        offset: int,
        limit: int,
        snapshot_revision: str | None,
    ) -> GrepResult:
        literal = " ".join(phrase.split())
        if not literal:
            raise WikiError("Enter a nonempty literal phrase.")
        if offset and snapshot_revision is None:
            raise WikiError("Continue with next_offset and snapshot_revision from wiki_grep.")
        snapshot = await self._search_index()
        # Continuations are valid only for the same snapshot and the same search filters.
        identity = repr((snapshot.revision, literal, case_sensitive, whole_word, locale))
        current_revision = sha256(identity.encode()).hexdigest()
        if snapshot_revision is not None and snapshot_revision != current_revision:
            raise WikiError("The wiki snapshot or search changed. Start again from offset 0.")
        pattern = re.escape(literal)
        if whole_word:
            pattern = rf"(?<!\w){pattern}(?!\w)"
        pages = (
            page
            for page in snapshot.pages.values()
            if locale is None or page.record.locale == locale
        )
        return await asyncio.to_thread(
            scan_pages,
            pages,
            self.client.base_url,
            re.compile(pattern, 0 if case_sensitive else re.IGNORECASE),
            offset,
            limit,
            current_revision,
        )

    async def browse(self, path: str, locale: str, offset: int, limit: int) -> TreeResult:
        catalog = [page.record for page in (await self._search_index()).pages.values()]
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
        """Rank pages by keywords. For all occurrences of literal text, use wiki_grep."""
        return await wiki.search(query, limit, locale)

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def wiki_grep(
        phrase: Annotated[
            str,
            Field(min_length=1, max_length=200, description="Literal text to find, such as DAQ"),
        ],
        case_sensitive: bool = False,
        whole_word: bool = False,
        locale: Annotated[str, Field(min_length=1, max_length=32)] | None = None,
        offset: Annotated[int, Field(ge=0, description="Use the previous next_offset")] = 0,
        limit: Annotated[
            int,
            Field(
                ge=0,
                description=f"Maximum matching snippets, up to {MAX_GREP_MATCHES}. 0 counts only.",
            ),
        ] = 50,
        snapshot_revision: Annotated[
            str, Field(max_length=64, description="Use the previous wiki_grep snapshot_revision")
        ]
        | None = None,
    ) -> GrepResult:
        """Find, count, and cite every occurrence of a word or literal phrase across published articles.

        Use this for wiki-wide grep, exact phrase matching, and occurrence counts. Results
        include page links and short snippets. If next_offset is null, the match list is complete.
        Continue with next_offset and snapshot_revision. Read full pages only for extra context.
        """
        return await wiki.grep(
            phrase,
            case_sensitive,
            whole_word,
            locale,
            offset,
            min(limit, MAX_GREP_MATCHES),
            snapshot_revision,
        )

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
            str, Field(max_length=100, description="Revision from a previous wiki_read_page chunk")
        ]
        | None = None,
    ) -> ReadResult:
        """Read current Markdown, or one section including its subsections. Continue with next_offset."""
        return await wiki.read(page_id, section, offset, min(limit, MAX_READ_CHARS), revision)
