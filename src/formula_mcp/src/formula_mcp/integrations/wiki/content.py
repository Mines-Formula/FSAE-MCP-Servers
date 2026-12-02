"""Convert rendered Wiki.js HTML into readable, section-addressable Markdown."""

from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

from bs4 import BeautifulSoup, Tag
from bs4.element import CData, NavigableString, TemplateString
from markdownify import MarkdownConverter

from .client import WikiError
from .models import Heading

TEXT_TYPES = (NavigableString, CData, TemplateString)
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
HEADING_SCOPES = {"article", "aside", "blockquote", "details", "nav", "section"}
BLOCK_TAGS = {
    *HEADING_SCOPES,
    "address",
    "caption",
    "dd",
    "div",
    "dl",
    "dt",
    "figcaption",
    "figure",
    "footer",
    "header",
    "hr",
    "li",
    "main",
    "ol",
    "p",
    "pre",
    "summary",
    "table",
    "tabset",
    "td",
    "th",
    "tr",
    "ul",
}


@dataclass(frozen=True)
class TextBlock:
    text: str
    anchor: str | None


@dataclass(frozen=True)
class Document:
    markdown: str
    body_text: str
    headings: tuple[Heading, ...]
    sections: tuple[str, ...]
    blocks: tuple[TextBlock, ...]

    def select(self, selector: str) -> tuple[Heading, str]:
        # Anchors take precedence over an exact title and disambiguate repeated headings.
        anchor = selector.removeprefix("#")
        positions = [i for i, heading in enumerate(self.headings) if heading.anchor == anchor]
        if not positions and not selector.startswith("#"):
            positions = [
                i
                for i, heading in enumerate(self.headings)
                if heading.title.casefold() == selector.casefold()
            ]
        if len(positions) != 1:
            raise WikiError(
                "Section is missing or ambiguous. Read the page and use a heading anchor."
            )
        start = positions[0]
        level = self.headings[start].level
        end = next(
            (i for i in range(start + 1, len(self.headings)) if self.headings[i].level <= level),
            len(self.headings),
        )
        return self.headings[start], "".join(self.sections[start:end]).strip()


def heading_anchor(tag: Tag) -> str | None:
    # Wiki.js renders anchors either on the heading or on a child link.
    child = tag.find("a", id=True) or tag.find("a", href=lambda href: href and href.startswith("#"))
    anchor = tag.get("id") or (child.get("id") if child else None)
    if not anchor and child and child.get("href", "").startswith("#"):
        anchor = child["href"][1:]
    return anchor


def article_blocks(soup: BeautifulSoup, tab_boundaries: set[int]) -> tuple[TextBlock, ...]:
    blocks: list[TextBlock] = []
    fragments: list[str] = []
    headings: list[tuple[int, str]] = []

    def flush() -> None:
        text = " ".join("".join(fragments).split())
        if text:
            blocks.append(TextBlock(text, headings[-1][1] if headings else None))
        fragments.clear()

    def visit(tag: Tag) -> None:
        if tag.has_attr("hidden"):
            return
        if tag.name == "br":
            fragments.append(" ")
            return
        boundary = tag.name in BLOCK_TAGS or tag.name in HEADING_TAGS or id(tag) in tab_boundaries
        if boundary:
            flush()
        outer_headings = headings.copy() if tag.name in HEADING_SCOPES else None
        if tag.name in HEADING_TAGS:
            level = int(tag.name[1])
            while headings and headings[-1][0] >= level:
                headings.pop()
            if anchor := heading_anchor(tag):
                headings.append((level, anchor))
        for child in tag.children:
            if isinstance(child, Tag):
                visit(child)
            elif type(child) in TEXT_TYPES:
                split_tab = id(child) in tab_boundaries
                if split_tab:
                    flush()
                fragments.append(str(child))
                if split_tab:
                    flush()
        if boundary:
            flush()
        if outer_headings is not None:
            headings[:] = outer_headings

    # Keep inline fragments together, but avoid finding phrases across unrelated blocks.
    visit(soup)
    flush()
    return tuple(blocks)


class SectionConverter(MarkdownConverter):
    def __init__(self, marker: str):
        super().__init__(heading_style="atx", bullets="-")
        self.marker = marker
        self.headings: list[Heading] = []

    def convert_hN(self, n, el, text, parent_tags):
        markdown = super().convert_hN(n, el, text, parent_tags)
        if not markdown.strip() or "_inline" in parent_tags:
            return markdown
        title = el.get_text(" ", strip=True)
        self.headings.append(Heading(title=title, anchor=heading_anchor(el), level=n))
        return f"\n\n{self.marker}{markdown}"


def parse_document(html: str, page_url: str, *, index_blocks: bool = False) -> Document:
    soup = BeautifulSoup(html, "html.parser")
    tab_boundaries: set[int] = set()
    # Wiki.js tabsets use Vue templates for visible labels and panels.
    for tag in soup.find_all("template"):
        if "v-slot:tabs" in tag.attrs or "v-slot:content" in tag.attrs:
            if index_blocks:
                tab_boundaries.update(id(child) for child in tag.children)
            tag.unwrap()
    for anchor in soup.select("a.toc-anchor"):
        heading = anchor.parent
        href = anchor.get("href", "")
        if (
            heading
            and heading.name in HEADING_TAGS
            and not heading.get("id")
            and href.startswith("#")
        ):
            heading["id"] = href[1:]
        anchor.decompose()
    for tag in soup(["script", "style", "template"]):
        tag.decompose()

    # Resolve wiki navigation against the original page and strip non-web URLs.
    for tag in soup(["a", "img"]):
        attribute = "href" if tag.name == "a" else "src"
        raw = tag.get(attribute)
        if not raw:
            continue
        try:
            resolved = urljoin(page_url, raw)
            if urlsplit(resolved).scheme in ("https", "http"):
                if not raw.startswith("#"):
                    tag[attribute] = resolved
                continue
        except ValueError:
            pass
        del tag[attribute]

    # Boundaries come from HTML headings, so Markdown-like lines inside code stay intact.
    marker = f"FSAEHEADING{uuid4().hex}"
    converter = SectionConverter(marker)
    parts = converter.convert_soup(soup).split(marker)
    return Document(
        markdown="".join(parts).strip(),
        # Unwrapped tab text retains BeautifulSoup's TemplateString type.
        body_text=" ".join(soup.get_text(" ", strip=True, types=TEXT_TYPES).split()),
        headings=tuple(converter.headings),
        sections=tuple(parts[1:]),
        blocks=article_blocks(soup, tab_boundaries) if index_blocks else (),
    )
