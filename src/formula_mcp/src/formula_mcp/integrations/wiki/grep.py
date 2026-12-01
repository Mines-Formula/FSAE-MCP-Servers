"""Find literal occurrences in an already-authorized snapshot of wiki articles."""

import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from .models import GrepMatch, GrepPage, GrepResult

if TYPE_CHECKING:
    from .server import IndexedPage

SNIPPET_CONTEXT = 45


def scan_pages(
    pages: Iterable["IndexedPage"],
    base_url: str,
    pattern: re.Pattern[str],
    offset: int,
    limit: int,
    snapshot_revision: str,
) -> GrepResult:
    hits: list[GrepPage] = []
    total = 0
    page_count = 0
    end = offset + limit
    # Count across the whole wiki, but only allocate snippets in the requested window.
    for page in sorted(
        pages, key=lambda item: (item.record.locale, item.record.path, item.record.id)
    ):
        page_start = total
        matches: list[GrepMatch] = []
        for block in page.blocks:
            for match in pattern.finditer(block.text):
                if offset <= total < end:
                    left = max(0, match.start() - SNIPPET_CONTEXT)
                    right = min(len(block.text), match.end() + SNIPPET_CONTEXT)
                    excerpt = (
                        ("..." if left else "")
                        + block.text[left:right]
                        + ("..." if right < len(block.text) else "")
                    )
                    matches.append(GrepMatch(text=match[0], excerpt=excerpt, anchor=block.anchor))
                total += 1
        if page_start < total:
            page_count += 1
        if matches:
            hits.append(
                GrepPage(
                    page=page.record.reference(base_url),
                    match_count=total - page_start,
                    matches=matches,
                )
            )
    return GrepResult(
        match_count=total,
        page_count=page_count,
        hits=hits,
        next_offset=end if limit and end < total else None,
        snapshot_revision=snapshot_revision,
    )
