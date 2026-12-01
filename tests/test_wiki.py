import asyncio
import json

import httpx2
import pytest
from formula_mcp.integrations.wiki.client import WikiClient, WikiError
from formula_mcp.integrations.wiki.server import WikiService

PAGES = {
    1: ("electrical", "Electrical", "<p>Electrical landing page.</p>"),
    2: (
        "electrical/daq/checkout",
        "DAQ Checkout",
        (
            '<h2 id="setup"><a class="toc-anchor" href="#setup">&#182;</a>Setup</h2><p>Use the <a href="/en/electrical">guide</a>.</p>'
            '<h3 id="wiring">Wiring</h3><pre><code>CAN_H=1</code></pre>'
            '<h2 id="shutdown">Shutdown</h2><p>Turn off the logger.</p>'
        ),
    ),
    3: ("notes", "Test Notes", "<h2>DAQ Checkout notes</h2><p>DAQ checkout repeated.</p>"),
}


@pytest.fixture
def wiki():
    state = {"pages": PAGES.copy(), "denied": set(), "drafts": set(), "revisions": {}, "reads": []}

    def upstream(request):
        assert request.headers["Authorization"] == "Bearer fixture-token"
        if request.method == "POST":
            assert request.url.path == "/graphql"
            query = json.loads(request.content)
            assert "query WikiCatalog" in query["query"]
            rows = [
                {
                    "id": page_id,
                    "path": path,
                    "title": title,
                    "locale": "en",
                    "updatedAt": state["revisions"].get(page_id, "v1"),
                    "isPublished": page_id not in state["drafts"],
                    "isPrivate": False,
                }
                for page_id, (path, title, _) in state["pages"].items()
            ]
            return httpx2.Response(200, json={"data": {"pages": {"list": rows}}})
        path = request.url.path.removeprefix("/en/")
        page_id, (page_path, _, html) = next(
            (key, row) for key, row in state["pages"].items() if row[0] == path
        )
        state["reads"].append(page_id)
        if page_id == state.get("unavailable"):
            return httpx2.Response(503)
        if page_id in state["denied"]:
            return httpx2.Response(403, text="Private content")
        return httpx2.Response(
            200,
            html=(
                f'<div id="root"><page :page-id="{page_id}" path="{page_path}" locale="en">'
                f'<template slot="contents"><div>{html}</div></template>'
                '<template slot="comments"><div>Excluded comments</div></template>'
                "</page></div>"
            ),
        )

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(upstream))
    client = WikiClient(http, "https://wiki.example", "fixture-token")
    return WikiService(client, refresh_seconds=0), state


def test_search_ranks_exact_title_with_link_and_excerpt(wiki):
    service, _ = wiki
    result = asyncio.run(service.search("DAQ checkout", 5))
    assert [hit.page.id for hit in result.hits] == [2, 3]
    assert result.hits[0].page.url == "https://wiki.example/en/electrical/daq/checkout"
    assert result.hits[1].excerpt == "DAQ Checkout notes DAQ checkout repeated."


def test_browse_keeps_real_page_and_synthetic_branch(wiki):
    service, _ = wiki

    async def check():
        root = await service.browse("", "en", 0, 10)
        assert root.entries[0].path == "electrical"
        assert root.entries[0].page.id == 1
        assert root.entries[0].has_children
        nested = await service.browse("/electrical/", "en", 0, 10)
        assert [(entry.path, entry.page, entry.has_children) for entry in nested.entries] == [
            ("electrical/daq", None, True)
        ]

    asyncio.run(check())


def test_section_keeps_subheadings_code_and_absolute_links(wiki):
    service, _ = wiki
    result = asyncio.run(service.read(2, "setup", 0, 2000))
    assert "### Wiring" in result.content
    assert "CAN_H=1" in result.content
    assert "[guide](https://wiki.example/en/electrical)" in result.content
    assert "Shutdown" not in result.content
    assert [heading.anchor for heading in result.headings] == ["setup", "wiring", "shutdown"]


def test_read_continuation_reconstructs_full_page(wiki):
    service, _ = wiki

    async def check():
        full = await service.read(2, None, 0, 2000)
        first = await service.read(2, None, 0, 34)
        rest = await service.read(2, None, first.next_offset, 2000, first.revision)
        assert first.content + rest.content == full.content
        assert rest.next_offset is None

    asyncio.run(check())


def test_refresh_rechecks_visibility_and_removes_deleted_pages(wiki):
    service, state = wiki

    async def check():
        await service.search("logger", 5)
        assert set(state["reads"]) == {1, 2, 3}
        state["reads"].clear()
        del state["pages"][3]
        state["pages"][2] = ("electrical/daq/checkout", "DAQ Checkout", "<p>New log.</p>")
        state["revisions"][2] = "v2"
        result = await service.search("DAQ checkout", 5)
        assert [hit.page.id for hit in result.hits] == [2]
        assert set(state["reads"]) == {1, 2}

    asyncio.run(check())


def test_failed_refresh_does_not_serve_stale_search_content(wiki):
    service, state = wiki

    async def check():
        await service.search("checkout", 5)
        state["unavailable"] = 2
        with pytest.raises(WikiError, match="Wiki.js"):
            await service.search("checkout", 5)

    asyncio.run(check())


def test_scope_error_omits_upstream_detail(wiki):
    service, state = wiki
    state["denied"].add(2)
    with pytest.raises(WikiError, match="read access") as error:
        asyncio.run(service.read(2, None, 0, 2000))
    assert "private" not in str(error.value)


def test_sdk_client_composes_search_browse_and_section(wiki):
    async def check():
        from formula_mcp.integrations.wiki.server import register_tools
        from mcp import Client
        from mcp.server import MCPServer

        service, state = wiki
        server = MCPServer("Fixture Wiki")
        register_tools(server, service)
        async with Client(server) as agent:
            browse = await agent.call_tool("wiki_browse_hierarchy", {"path": "electrical"})
            assert browse.structured_content["entries"][0]["path"] == "electrical/daq"
            search = await agent.call_tool("wiki_search_pages", {"query": "DAQ checkout"})
            page_id = search.structured_content["hits"][0]["page"]["id"]
            page = await agent.call_tool(
                "wiki_read_page", {"page_id": page_id, "section": "#wiring"}
            )
            assert page.structured_content["section"]["title"] == "Wiring"
            assert "CAN_H=1" in page.structured_content["content"]
            state["denied"].add(page_id)
            denied = await agent.call_tool("wiki_read_page", {"page_id": page_id})
            assert denied.is_error
            assert "denied read access" in denied.content[0].text
            assert "private" not in denied.content[0].text

    asyncio.run(check())


def test_sdk_page_reads_cap_oversized_requests_and_allow_continuation(wiki):
    from formula_mcp.integrations.wiki.server import register_tools
    from mcp import Client
    from mcp.server import MCPServer

    service, state = wiki
    content = "0123456789" * 2100
    state["pages"][2] = ("electrical/daq/checkout", "DAQ Checkout", f"<p>{content}</p>")

    async def check():
        server = MCPServer("Fixture Wiki")
        register_tools(server, service)
        async with Client(server) as agent:
            first = await agent.call_tool("wiki_read_page", {"page_id": 2, "limit": 20_000})
            assert not first.is_error, first.content
            chunk = first.structured_content
            assert chunk["next_offset"] == 16_000
            assert len(chunk["content"]) == 16_000

            second = await agent.call_tool(
                "wiki_read_page",
                {
                    "page_id": 2,
                    "offset": chunk["next_offset"],
                    "revision": chunk["revision"],
                    "limit": 20_000,
                },
            )
            assert not second.is_error, second.content
            assert second.structured_content["next_offset"] is None
            assert chunk["content"] + second.structured_content["content"] == content

    asyncio.run(check())


def test_continue_requires_same_revision_when_supplied(wiki):
    service, state = wiki
    state["pages"][2] = ("electrical/daq/checkout", "DAQ Checkout", "<p>Different.</p>")
    with pytest.raises(WikiError, match="page changed"):
        asyncio.run(service.read(2, None, 20, 2000, "older"))


def test_search_finds_body_only_terms_case_insensitively(wiki):
    service, _ = wiki
    result = asyncio.run(service.search("TURN OFF LOGGER", 10, "en"))
    assert [hit.page.id for hit in result.hits] == [2]


def test_page_selector_accepts_exact_title(wiki):
    service, _ = wiki
    result = asyncio.run(service.read(2, "shutdown", 0, 2000))
    assert result.section.title == "Shutdown"
    assert result.content.endswith("Turn off the logger.")


def test_draft_and_denied_pages_are_absent_from_search_and_hierarchy(wiki):
    service, state = wiki
    state["drafts"].add(1)
    state["denied"].add(2)

    async def check():
        matches = await service.search("DAQ checkout", 10)
        assert [hit.page.id for hit in matches.hits] == [3]
        browse = await service.browse("", "en", 0, 10)
        assert [entry.path for entry in browse.entries] == ["notes"]
        assert 1 not in state["reads"]

    asyncio.run(check())


def test_wikijs_tab_content_remains_readable_and_searchable(wiki):
    service, state = wiki
    state["pages"][1] = (
        "electrical",
        "Electrical",
        (
            "<tabset><template v-slot:tabs><span>Bench</span></template>"
            "<template v-slot:content><p>Connect the sensor.</p></template></tabset>"
        ),
    )

    async def check():
        document = await service.read(1, None, 0, 8000)
        assert "Bench" in document.content and "Connect the sensor." in document.content
        assert "Excluded comments" not in document.content
        result = await service.search("connect sensor", 5)
        assert [hit.page.id for hit in result.hits] == [1]

    asyncio.run(check())


def test_fixture_evaluation_answers_follow_tool_results(wiki):
    from pathlib import Path
    from xml.etree import ElementTree

    from formula_mcp.integrations.wiki.server import register_tools
    from mcp import Client
    from mcp.server import MCPServer

    pairs = ElementTree.parse(Path(__file__).with_name("wiki_evaluation.xml")).findall("qa_pair")
    expected = [pair.findtext("answer") for pair in pairs]

    async def evaluate():
        service, _ = wiki
        server = MCPServer("Fixture evaluation")
        register_tools(server, service)
        async with Client(server) as agent:

            async def call(name, **kwargs):
                result = await agent.call_tool("wiki_" + name, kwargs)
                assert not result.is_error
                return result.structured_content

            ranked = (await call("search_pages", query="DAQ checkout"))["hits"]
            procedure_id = ranked[0]["page"]["id"]
            wiring = await call("read_page", page_id=procedure_id, section="Wiring")
            electrical = (await call("search_pages", query="Electrical"))["hits"][0]["page"]
            electrical_tree = await call("browse_hierarchy", path=electrical["path"])
            daq_path = electrical_tree["entries"][0]["path"]
            daq_tree = await call("browse_hierarchy", path=daq_path)
            daq_page = daq_tree["entries"][0]["page"]
            setup = await call("read_page", page_id=procedure_id, section="Setup")
            shutdown = await call("read_page", page_id=procedure_id, section="Shutdown")
            logger = (await call("search_pages", query="turn off logger"))["hits"][0]["page"]
            logger_page = await call("read_page", page_id=logger["id"])
            notes = (await call("search_pages", query="DAQ checkout notes"))["hits"][0]["page"]
            notes_page = await call("read_page", page_id=notes["id"])
            full = await call("read_page", page_id=daq_page["id"])
            comparison = await call("read_page", page_id=ranked[1]["page"]["id"])
            assert comparison["page"]["title"] == "Test Notes"
            root = await call("browse_hierarchy")
            landing = await call("read_page", page_id=root["entries"][0]["page"]["id"])

            return [
                wiring["content"].splitlines()[-2],
                daq_path,
                daq_page["title"],
                setup["content"].partition("](")[2].partition(")")[0],
                shutdown["content"].splitlines()[-1],
                next(
                    heading["title"] for heading in logger_page["headings"] if heading["level"] == 3
                ),
                notes_page["headings"][0]["title"],
                full["headings"][2]["title"],
                ranked[0]["page"]["title"],
                landing["content"].splitlines()[0],
            ]

    assert len(expected) == 10
    assert asyncio.run(evaluate()) == expected
