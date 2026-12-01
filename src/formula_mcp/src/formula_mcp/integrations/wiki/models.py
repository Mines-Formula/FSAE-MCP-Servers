"""Wiki.js response models and the public MCP output contract."""

from urllib.parse import quote

from pydantic import BaseModel, Field


class PageRecord(BaseModel):
    id: int
    path: str
    title: str
    locale: str
    is_published: bool = Field(alias="isPublished")
    is_private: bool = Field(alias="isPrivate")

    def reference(self, base_url: str) -> "PageRef":
        path = quote(self.path.strip("/"), safe="/")
        url = f"{base_url}/{quote(self.locale, safe='')}/{path}"
        return PageRef(id=self.id, path=self.path, title=self.title, locale=self.locale, url=url)


class PageRef(BaseModel):
    id: int
    path: str
    title: str
    locale: str
    url: str


class SearchHit(BaseModel):
    page: PageRef
    excerpt: str


class SearchResult(BaseModel):
    hits: list[SearchHit]


class GrepMatch(BaseModel):
    text: str
    excerpt: str
    anchor: str | None


class GrepPage(BaseModel):
    page: PageRef
    match_count: int
    matches: list[GrepMatch]


class GrepResult(BaseModel):
    match_count: int
    page_count: int
    hits: list[GrepPage]
    next_offset: int | None
    snapshot_revision: str


class TreeEntry(BaseModel):
    path: str
    page: PageRef | None
    has_children: bool


class TreeResult(BaseModel):
    locale: str
    path: str
    entries: list[TreeEntry]
    next_offset: int | None
    locales: list[str]


class Heading(BaseModel):
    title: str
    anchor: str | None
    level: int


class ReadResult(BaseModel):
    page: PageRef
    headings: list[Heading]
    section: Heading | None
    content: str
    next_offset: int | None
    revision: str
