"""Search across the library, and Discuss across everything saved."""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from readcast.library import LibraryTools, backfill_index, fts_query
from tests.test_api import drain, parse_sse
from tests.test_units import _Block, _FakeStreamingClient, _usage

NOTES = {
    "Battery race": "Solid state batteries could charge an electric car in ten minutes, researchers say.",
    "Garden notes": "Tomatoes want six hours of sun. Basil grows well beside them in raised beds.",
    "Fed watch": "The central bank held interest rates steady and hinted at cuts next year.",
}


def save_notes(client, app) -> dict[str, str]:
    ids = {}
    for title, text in NOTES.items():
        ids[title] = client.post("/api/articles", json={"title": title, "text": text}).json()["id"]
    drain(app)
    return ids


def test_fts_query_quotes_words_and_matches_prefixes():
    assert fts_query("Solid-state batteries") == '"solid"* "state"* "batteries"*'
    assert fts_query("AI and EV", any_word=True) == '"ai" OR "ev"'  # FTS operators are dropped
    assert fts_query('"; DROP TABLE x --') == '"drop"* "table"* "x"'
    assert fts_query("  ?! ") is None


def test_search_finds_saved_text_with_snippets(client, app):
    ids = save_notes(client, app)
    r = client.get("/api/search", params={"q": "battery charging"})
    assert r.status_code == 200
    items = r.json()["items"]
    assert [i["article"]["id"] for i in items] == [ids["Battery race"]]  # stemming: charge ~ charging
    assert "**" in items[0]["snippet"]

    # No item has every word: fall back to any word, best first.
    items = client.get("/api/search", params={"q": "basil interest"}).json()["items"]
    assert {i["article"]["title"] for i in items} == {"Garden notes", "Fed watch"}

    assert client.get("/api/search", params={"q": "zeppelin"}).json()["items"] == []
    assert client.get("/api/search", params={"q": ""}).status_code == 422

    # A deleted article leaves the index too.
    client.delete(f"/api/articles/{ids['Battery race']}")
    assert client.get("/api/search", params={"q": "battery"}).json()["items"] == []


def test_backfill_indexes_articles_saved_before_search(client, app, deps):
    ids = save_notes(client, app)
    with deps.db.conn() as c:
        c.execute("DELETE FROM articles_fts")
    assert client.get("/api/search", params={"q": "tomatoes"}).json()["items"] == []
    assert backfill_index(deps.db, deps.articles_dir) == 3
    assert backfill_index(deps.db, deps.articles_dir) == 0
    hit = client.get("/api/search", params={"q": "tomatoes"}).json()["items"][0]
    assert hit["article"]["id"] == ids["Garden notes"]


def test_old_database_gets_library_conversations_without_losing_messages(tmp_path):
    from readcast.db import Database

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE articles (id TEXT PRIMARY KEY, source_type TEXT NOT NULL DEFAULT 'url', url TEXT,
            url_key TEXT, title TEXT, site_name TEXT, author TEXT, published_at TEXT, word_count INTEGER,
            status TEXT NOT NULL DEFAULT 'queued', error TEXT, summary TEXT, summary_error TEXT,
            audio_full_seconds REAL, audio_full_bytes INTEGER, audio_summary_seconds REAL,
            audio_summary_bytes INTEGER, is_read INTEGER NOT NULL DEFAULT 0,
            progress_seconds REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE conversations (id TEXT PRIMARY KEY,
            article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
            title TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            role TEXT NOT NULL, content_json TEXT NOT NULL, text TEXT NOT NULL DEFAULT '',
            sources_json TEXT NOT NULL DEFAULT '[]', voice INTEGER NOT NULL DEFAULT 0, usage_json TEXT,
            created_at TEXT NOT NULL);
        INSERT INTO articles (id, title, status, created_at, updated_at) VALUES ('a1', 'T', 'ready', 'x', 'x');
        INSERT INTO conversations VALUES ('c1', 'a1', 'Q', 'x', 'x');
        INSERT INTO messages (conversation_id, role, content_json, text, created_at)
            VALUES ('c1', 'user', '"Q"', 'Q', 'x');
    """)
    conn.commit()
    conn.close()

    db = Database(path)
    assert [m["text"] for m in db.messages("c1")] == ["Q"]
    assert db.list_conversations("a1")[0]["message_count"] == 1
    lib = db.create_conversation(None, "Across everything")
    assert [c["id"] for c in db.list_conversations(None)] == [lib["id"]]
    Database(path)  # opening again changes nothing
    assert db.delete("a1") and db.messages("c1") == []  # cascade still works


def test_library_chat_streams_stores_tool_steps_and_hides_them(client, app, deps):
    ids = save_notes(client, app)
    r = client.post("/api/library/chat", json={"message": "solid state batteries"})
    events = parse_sse(r.text)
    assert events[0][0] == "conversation" and events[-1][0] == "done"
    assert ("status", {"text": "Searching your library…"}) in events
    cid = events[0][1]["id"]
    done = events[-1][1]["message"]
    assert done["sources"] == [{"url": "", "title": "Battery race", "article_id": ids["Battery race"]}]

    # A follow-up replays every stored step, tool round included.
    r = client.post("/api/library/chat", json={"message": "And the garden?", "conversation_id": cid})
    assert parse_sse(r.text)[-1][0] == "done"
    hist = deps.chatter.calls[1]["history"]
    assert [m["role"] for m in hist] == ["user", "assistant", "user", "assistant"]
    assert hist[2]["content"][0]["type"] == "tool_result"

    convs = client.get("/api/library/conversations").json()
    assert len(convs) == 1 and convs[0]["article_id"] is None and convs[0]["message_count"] == 4
    detail = client.get(f"/api/conversations/{cid}").json()
    assert [(m["role"], m["text"][:5]) for m in detail["messages"]] == [
        ("user", "solid"), ("assistant", "The a"), ("user", "And t"), ("assistant", "The a")]

    # Library conversations stay apart from articles' own.
    aid = ids["Garden notes"]
    assert client.get(f"/api/articles/{aid}/conversations").json() == []
    r = client.post(f"/api/articles/{aid}/chat", json={"message": "hi", "conversation_id": cid})
    assert r.status_code == 404


def test_library_chat_error_leaves_no_conversation(client, app, deps):
    from tests.conftest import FakeChatter

    deps.chatter = FakeChatter(error="Claude is rate-limiting this server; try again in a minute.")
    events = parse_sse(client.post("/api/library/chat", json={"message": "anything"}).text)
    assert events[-1] == ("error", {"message": "Claude is rate-limiting this server; try again in a minute."})
    assert client.get("/api/library/conversations").json() == []


def test_library_tools_search_recent_and_read_in_pages(client, app, deps):
    ids = save_notes(client, app)
    tools = LibraryTools(deps.db, deps.articles_dir)
    assert "3 saved items" in tools.overview()

    out, err = tools.run("search_library", {"query": "interest rates", "limit": 5})
    assert not err and json.loads(out)["results"][0]["id"] == ids["Fed watch"]
    out, err = tools.run("recent_saves", {"days": 1})
    assert not err and len(json.loads(out)["results"]) == 3

    long = "word " * 5000
    big = client.post("/api/articles", json={"title": "Long one", "text": long}).json()["id"]
    drain(app)
    page = json.loads(tools.run("read_article", {"id": big})[0])
    assert len(page["text"]) == 20_000 and "offset 20000" in page["more"] and "summary" in page
    rest = json.loads(tools.run("read_article", {"id": big, "offset": 20_000})[0])
    assert rest["more"] == "end of text" and "summary" not in rest
    assert tools.sources()[0] == {"url": "", "title": "Long one", "article_id": big}

    # Bad input comes back as an error result for Claude to fix, never an exception.
    assert tools.run("search_library", {"query": "  "})[1] is True
    assert tools.run("search_library", {"query": "x", "limit": "five"})[1] is True
    assert tools.run("read_article", "not json")[1] is True
    assert "No readable item" in tools.run("read_article", {"id": "nope"})[0]
    assert tools.run("delete_everything", {})[1] is True


def test_claude_chatter_runs_the_library_tool_loop(client, app, deps):
    from readcast.chat import ClaudeChatter

    ids = save_notes(client, app)
    call = _Block(type="tool_use", id="tu1", name="search_library", input={"query": "basil"})
    first = SimpleNamespace(stop_reason="tool_use", model="claude-opus-5-5", usage=_usage(),
                            content=[_Block(type="text", text="Let me look.", citations=None), call])
    second = SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5", usage=_usage(),
                             content=[_Block(type="text", text="Your Garden notes say basil.", citations=None)])
    client_ = _FakeStreamingClient([
        ([SimpleNamespace(type="text", text="Let me look."),
          SimpleNamespace(type="content_block_start", content_block=call)], first),
        ([SimpleNamespace(type="text", text="Your Garden notes say basil.")], second),
    ])
    chatter = ClaudeChatter("claude-opus-5-5", client=client_)
    tools = LibraryTools(deps.db, deps.articles_dir)
    events = list(chatter.stream_library(tools=tools, history=[], question="What grows with tomatoes?",
                                         voice=True))

    assert [e["type"] for e in events] == ["delta", "status", "delta", "delta", "done"]
    assert events[1]["text"] == "Searching your library…" and events[2]["text"] == "\n\n"
    req1, req2 = client_.calls
    lib_tools = [t for t in req1["tools"] if "input_schema" in t]
    assert {t["name"] for t in lib_tools} == {"search_library", "recent_saves", "read_article"}
    assert all(t["eager_input_streaming"] for t in lib_tools)
    assert "3 saved items" in req1["system"][1]["text"]
    assert [m["role"] for m in req1["messages"]] == ["user", "system"]
    result = req2["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "tu1"
    assert json.loads(result["content"])["results"][0]["id"] == ids["Garden notes"]

    turn = events[-1]["turn"]
    assert turn.text == "Let me look.\n\nYour Garden notes say basil."
    assert [r["role"] for r in turn.rows] == ["user", "system", "assistant", "user", "assistant"]
    assert turn.sources == [{"url": "", "title": "Garden notes", "article_id": ids["Garden notes"]}]


def test_claude_chatter_refuses_to_run_a_cut_off_tool_call(deps):
    from readcast.chat import ChatError, ClaudeChatter

    call = _Block(type="tool_use", id="tu1", name="search_library", input={"query": "ba"})
    cut = SimpleNamespace(stop_reason="max_tokens", model="claude-opus-5-5", usage=_usage(), content=[call])
    chatter = ClaudeChatter("claude-opus-5-5", client=_FakeStreamingClient([([], cut)]))
    with pytest.raises(ChatError, match="too long"):
        list(chatter.stream_library(tools=LibraryTools(deps.db, deps.articles_dir), history=[],
                                    question="q", voice=False))
