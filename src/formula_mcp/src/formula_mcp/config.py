"""Runtime settings for the Wiki.js upstream and the MCP HTTP endpoint."""

import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    wiki_url: str
    wiki_token: str = field(repr=False)
    mcp_token: str = field(repr=False)
    allow_http: bool = False
    allowed_host: str = ""
    refresh_seconds: int = 300

    def __post_init__(self) -> None:
        url = urlsplit(self.wiki_url)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
        ):
            raise ValueError(
                "WIKIJS_BASE_URL must be an HTTP(S) URL without credentials, query, or fragment."
            )
        if url.scheme == "http" and not self.allow_http:
            raise ValueError(
                "Use HTTPS for Wiki.js or set WIKIJS_ALLOW_HTTP=true for the private network."
            )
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
        )
