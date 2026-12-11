import asyncio
import json

import httpx2
import pytest
from formula_mcp.integrations.wiki import server as wiki_server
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
def wiki(request):
    state = {"pages": PAGES.copy(), "denied": set(), "drafts": set(), "revisions": {}, "reads": []}
    base_url = "https://wiki.example"
    upstream_url = getattr(request, "param", "")

    def upstream(request):
        assert request.headers["Authorization"] == "Bearer fixture-token"
        assert str(request.url).startswith(f"{upstream_url or base_url}/")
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
    client = WikiClient(http, base_url, "fixture-token", upstream_url=upstream_url)
    return WikiService(client, refresh_seconds=0), state


@pytest.mark.parametrize("wiki", ["", "https://wiki.internal"], indirect=True)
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


@pytest.mark.parametrize("wiki", ["", "https://wiki.internal"], indirect=True)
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


def test_managed_snapshot_refreshes_without_blocking_grep(wiki, monkeypatch):
    service, state = wiki
    service.refresh_seconds = 1
    clock = [0]
    monkeypatch.setattr(wiki_server, "monotonic", lambda: clock[0])
    catalog = service.client.catalog

    async def check():
        refreshing = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def controlled_catalog():
            nonlocal calls
            calls += 1
            if calls == 2:
                refreshing.set()
                await release.wait()
            return await catalog()

        monkeypatch.setattr(service.client, "catalog", controlled_catalog)

        async def grep():
            return await asyncio.wait_for(service.grep("DAQ", False, False, None, 0, 10, None), 0.5)

        async with service.snapshot_lifespan():
            assert calls == 1
            first = await grep()
            assert first.match_count == 2
            await asyncio.wait_for(refreshing.wait(), 3)
            assert (await grep()).snapshot_revision == first.snapshot_revision
            state["denied"].add(3)
            clock[0] = 1
            with pytest.raises(WikiError, match="index is temporarily unavailable"):
                await grep()
            assert calls == 2
            release.set()
            async with asyncio.timeout(2):
                while True:
                    try:
                        updated = await grep()
                    except WikiError:
                        await asyncio.sleep(0.01)
                    else:
                        break
            assert updated.match_count == 0
            assert updated.snapshot_revision != first.snapshot_revision
            assert calls == 2

    asyncio.run(check())


@pytest.mark.parametrize("failure", [WikiError("upstream unavailable"), RecursionError()])
def test_managed_snapshot_retries_startup_failure_and_cancels_refresh(wiki, monkeypatch, failure):
    service, _ = wiki
    service.refresh_seconds = 1
    catalog = service.client.catalog

    async def check():
        retry_started = asyncio.Event()
        retry_cancelled = asyncio.Event()
        calls = 0

        async def failing_catalog():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise failure
            if calls == 2:
                return await catalog()
            retry_started.set()
            try:
                await asyncio.Future()
            finally:
                retry_cancelled.set()

        monkeypatch.setattr(service.client, "catalog", failing_catalog)
        async with service.snapshot_lifespan():
            assert calls == 1
            with pytest.raises(WikiError, match="index is temporarily unavailable"):
                await asyncio.wait_for(service.search("DAQ", 5), 0.5)
            await asyncio.wait_for(retry_started.wait(), 3)
            assert (await service.search("DAQ", 5)).hits
        assert retry_cancelled.is_set()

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


def test_sdk_grep_matches_literal_article_text_and_returns_compact_evidence(wiki):
    from formula_mcp.integrations.wiki.server import register_tools
    from mcp import Client
    from mcp.server import MCPServer

    service, state = wiki
    state["pages"] = {
        1: (
            "electrical",
            "DAQ in the page title",
            (
                '<h2 id="wiring">Wiring</h2><p>DAQ, daq and DAQ2 are examples.</p>'
                '<p>data <em>acquisition</em> uses <a href="/DAQ">the logger</a>.</p>'
                "<p>data</p><p>acquisition</p><p>Check C++.</p>"
                "<p>Line<br>break</p><p hidden>DAQ</p>"
                "<tabset><template v-slot:tabs><span>Bench</span><span>Vehicle</span></template>"
                "<template v-slot:content><div>First panel</div><div>Second panel</div>"
                "</template></tabset>"
                "<h3>Connectors</h3><p>Main signal</p>"
                '<aside><h2 id="extra">Note</h2><p>Extra signal</p></aside>'
                "<p>Back to main</p>"
            ),
        ),
        2: ("restricted", "Restricted", "<p>DAQ</p>"),
    }
    state["denied"].add(2)
    service.refresh_seconds = 300

    async def check():
        await service._refresh_index()
        server = MCPServer("Fixture Wiki")
        register_tools(server, service)
        async with Client(server) as agent:

            async def grep(**arguments):
                result = await agent.call_tool("wiki_grep", arguments)
                assert not result.is_error, result.content
                return result.structured_content

            matches = await grep(phrase="DAQ")
            assert matches["match_count"] == 3
            assert matches["page_count"] == 1
            hit = matches["hits"][0]
            assert hit["page"]["id"] == 1 and hit["match_count"] == 3
            assert [item["text"] for item in hit["matches"]] == ["DAQ", "daq", "DAQ"]
            assert all(item["anchor"] == "wiring" for item in hit["matches"])

            assert (await grep(phrase="DAQ", whole_word=True))["match_count"] == 2
            assert (await grep(phrase="DAQ", case_sensitive=True))["match_count"] == 2
            assert (await grep(phrase="DAQ", locale="fr"))["match_count"] == 0
            phrase = await grep(phrase="data acquisition")
            assert phrase["match_count"] == 1
            assert "uses the logger" in phrase["hits"][0]["matches"][0]["excerpt"]
            assert (await grep(phrase="C++"))["match_count"] == 1
            assert (await grep(phrase="Line break"))["match_count"] == 1
            assert (await grep(phrase="BenchVehicle"))["match_count"] == 0
            assert (await grep(phrase="Bench", whole_word=True))["match_count"] == 1
            for phrase in ("Main signal", "Back to main"):
                assert (await grep(phrase=phrase))["hits"][0]["matches"][0]["anchor"] == "wiring"
            assert (await grep(phrase="missing"))["hits"] == []
            assert state["reads"] == [1, 2]

    asyncio.run(check())


def test_sdk_grep_pages_matches_without_duplicates_and_rejects_stale_snapshot(wiki, monkeypatch):
    from mcp import Client
    from mcp.server import MCPServer

    service, state = wiki
    state["pages"] = {
        1: ("a", "First", "<p>DAQ alpha. DAQ beta.</p>"),
        2: ("b", "Second", '<h2 id="daq">DAQ heading</h2><p>DAQ gamma.</p>'),
    }
    service.refresh_seconds = 300
    clock = [0]
    monkeypatch.setattr(wiki_server, "monotonic", lambda: clock[0])

    async def check():
        await service._refresh_index()
        server = MCPServer("Fixture Wiki")
        wiki_server.register_tools(server, service)
        async with Client(server) as agent:
            first = await agent.call_tool("wiki_grep", {"phrase": "DAQ", "limit": 3})
            assert not first.is_error, first.content
            batch = first.structured_content
            assert (batch["match_count"], batch["page_count"], batch["next_offset"]) == (4, 2, 3)
            assert [hit["match_count"] for hit in batch["hits"]] == [2, 2]
            assert [len(hit["matches"]) for hit in batch["hits"]] == [2, 1]

            args = {"phrase": "DAQ", "offset": 3, "snapshot_revision": batch["snapshot_revision"]}
            second = await agent.call_tool("wiki_grep", args)
            assert not second.is_error, second.content
            result = second.structured_content
            assert result["next_offset"] is None
            assert result["hits"][0]["matches"][0]["excerpt"] == "DAQ gamma."

            count = await agent.call_tool("wiki_grep", {"phrase": "DAQ", "limit": 0})
            assert not count.is_error, count.content
            assert count.structured_content["match_count"] == 4
            assert count.structured_content["hits"] == []
            assert count.structured_content["next_offset"] is None

            clock[0] = 301
            await service._refresh_index()
            refreshed = await agent.call_tool("wiki_grep", args)
            assert not refreshed.is_error, refreshed.content
            assert refreshed.structured_content == result

            clock[0] = 602
            state["denied"].add(1)
            await service._refresh_index()
            stale = await agent.call_tool("wiki_grep", args)
            assert stale.is_error
            assert "start" in stale.content[0].text.lower()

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
