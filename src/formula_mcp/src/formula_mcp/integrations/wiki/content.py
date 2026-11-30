"""Convert rendered Wiki.js HTML into readable, section-addressable Markdown."""

from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

from bs4 import BeautifulSoup
from bs4.element import CData, NavigableString, TemplateString
from markdownify import MarkdownConverter

from .client import WikiError
from .models import Heading


@dataclass(frozen=True)
class Document:
    markdown: str
    body_text: str
    headings: tuple[Heading, ...]
    sections: tuple[str, ...]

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


class SectionConverter(MarkdownConverter):
    def __init__(self, marker: str):
        super().__init__(heading_style="atx", bullets="-")
        self.marker = marker
        self.headings: list[Heading] = []

    def convert_hN(self, n, el, text, parent_tags):
        markdown = super().convert_hN(n, el, text, parent_tags)
        if not markdown.strip() or "_inline" in parent_tags:
            return markdown
        # Wiki.js renders anchors either on the heading or on a child link.
        child_anchor = el.find("a", id=True) or el.find(
            "a", href=lambda href: href and href.startswith("#")
        )
        anchor = el.get("id") or (child_anchor.get("id") if child_anchor else None)
        if not anchor and child_anchor and child_anchor.get("href", "").startswith("#"):
            anchor = child_anchor["href"][1:]
        title = el.get_text(" ", strip=True)
        self.headings.append(Heading(title=title, anchor=anchor, level=n))
        return f"\n\n{self.marker}{markdown}"


def parse_document(html: str, page_url: str) -> Document:
    soup = BeautifulSoup(html, "html.parser")
    # Wiki.js tabsets use Vue templates for visible labels and panels.
    for tag in soup.find_all("template"):
        if "v-slot:tabs" in tag.attrs or "v-slot:content" in tag.attrs:
            tag.unwrap()
    for anchor in soup.select("a.toc-anchor"):
        heading = anchor.parent
        href = anchor.get("href", "")
        if (
            heading
            and heading.name in {"h1", "h2", "h3", "h4", "h5", "h6"}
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
        body_text=" ".join(
            soup.get_text(" ", strip=True, types=(NavigableString, CData, TemplateString)).split()
        ),
        headings=tuple(converter.headings),
        sections=tuple(parts[1:]),
    )
