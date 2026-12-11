"""Runtime settings for the Wiki.js upstream and the MCP HTTP endpoint."""

import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit


def _validate_wiki_url(value: str, name: str, allow_http: bool) -> None:
    url = urlsplit(value)
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
    ):
        raise ValueError(f"{name} must be an HTTP(S) URL without credentials, query, or fragment.")
    if url.scheme == "http" and not allow_http:
        raise ValueError(
            "Use HTTPS for Wiki.js or set WIKIJS_ALLOW_HTTP=true for the private network."
        )


@dataclass(frozen=True)
class Settings:
    wiki_url: str
    wiki_token: str = field(repr=False)
    mcp_token: str = field(repr=False)
    allow_http: bool = False
    allowed_host: str = ""
    refresh_seconds: int = 300
    wiki_upstream_url: str = ""

    def __post_init__(self) -> None:
        _validate_wiki_url(self.wiki_url, "WIKIJS_BASE_URL", self.allow_http)
        if self.wiki_upstream_url:
            _validate_wiki_url(self.wiki_upstream_url, "WIKIJS_UPSTREAM_URL", self.allow_http)
        if not self.wiki_token or any(not 33 <= ord(char) <= 126 for char in self.wiki_token):
            raise ValueError("WIKIJS_API_TOKEN must be a nonempty, printable bearer token.")
        if len(self.mcp_token) < 32 or any(not 33 <= ord(char) <= 126 for char in self.mcp_token):
            raise ValueError(
                "FORMULA_MCP_TOKEN must be a printable bearer token at least 32 characters long."
            )
        if self.wiki_token == self.mcp_token:
            raise ValueError("Use different Wiki.js and MCP bearer tokens.")
        if "*" in self.allowed_host or any(char.isspace() for char in self.allowed_host):
            raise ValueError(
                "FORMULA_MCP_ALLOWED_HOST must be one explicit host, with an optional port."
            )
        if not 0 <= self.refresh_seconds <= 3600:
            raise ValueError("WIKIJS_REFRESH_SECONDS must be between 0 and 3600.")

    @classmethod
    def from_env(cls) -> "Settings":
        try:
            refresh = int(os.getenv("WIKIJS_REFRESH_SECONDS", "300"))
        except ValueError:
            raise ValueError("WIKIJS_REFRESH_SECONDS must be a whole number.") from None
        return cls(
            wiki_url=os.getenv("WIKIJS_BASE_URL", ""),
            wiki_token=os.getenv("WIKIJS_API_TOKEN", ""),
            mcp_token=os.getenv("FORMULA_MCP_TOKEN", ""),
            allow_http=os.getenv("WIKIJS_ALLOW_HTTP", "").lower() == "true",
            allowed_host=os.getenv("FORMULA_MCP_ALLOWED_HOST", ""),
            refresh_seconds=refresh,
            wiki_upstream_url=os.getenv("WIKIJS_UPSTREAM_URL", ""),
        )
