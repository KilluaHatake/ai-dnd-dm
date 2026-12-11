"""V3/M3 gate tests — content packs subsystem (plan §7, REVIEW §4bis P2).

Covers: lorebook parser/scanner, module chunker/ingest, Datasworn oracle
loader + seeded roller, Open5e sync (HTTP mocked — no live calls), offline
SRD lookup (+ local-corpus fallback), and the keyword lore retriever.

Fixtures live under ``content_packs/`` (committed): ``modules/`` for the
ingest/lorebook end-to-end fixtures, ``testdata/`` for corpus/oracle
fallback fixtures. DB tests run against throwaway files under ``tmp_path``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.content import lorebook, module_ingest
from app.db import database

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULES_DIR = REPO_ROOT / "content_packs" / "modules"
TESTDATA_DIR = REPO_ROOT / "content_packs" / "testdata"
DUNGEON_MD = MODULES_DIR / "sample_one_page_dungeon.md"
LOREBOOK_JSON = MODULES_DIR / "sample_lorebook.json"
CORPUS_ROOT = TESTDATA_DIR / "srd_corpus"
SAMPLE_DATASWORNS = TESTDATA_DIR / "datasworn" / "sample_classic.json"


async def _content_conn(tmp_path):
    return await database.init_content_db(tmp_path / "content.db")


# ---------------------------------------------------------------------------
# lorebook parser (plan §7: key/keysecondary/content/constant/priority)
# ---------------------------------------------------------------------------


class TestLorebookParser:
    def test_parses_committed_fixture(self):
        data = json.loads(LOREBOOK_JSON.read_text(encoding="utf-8"))
        entries = lorebook.parse_world_info(data)
        assert len(entries) == 5
        by_key = {e.source_key: e for e in entries}

        constant = by_key["0"]
        assert constant.always_active is True
        assert constant.keywords == ()
        assert constant.priority == 100

        guild = by_key["1"]
        assert guild.always_active is False
        # key + keysecondary, order preserved, de-duplicated
        assert guild.keywords == (
            "Blood Guild",
            "Crimson Ledger",
            "guild assassins",
            "the Ledger",
        )
        assert guild.priority == 50
        assert "smuggling" in guild.content

        vess = by_key["3"]
        assert vess.priority == 200  # highest-priority entry in the fixture
        assert "the Pale Baroness" in vess.keywords

    def test_string_and_list_entry_forms(self):
        # Marinara-style bare list + comma-separated string keys
        data = [
            {"key": "Alpha, Beta", "content": "first", "order": 7},
            {"key": ["Gamma"], "keysecondary": "delta", "content": "second"},
        ]
        entries = lorebook.parse_world_info(data)
        assert [e.keywords for e in entries] == [
            ("Alpha", "Beta"),
            ("Gamma", "delta"),
        ]
        assert entries[0].priority == 7
        assert entries[1].priority == lorebook.DEFAULT_PRIORITY

    def test_dict_entries_with_always_active_and_insertion_order(self):
        data = {
            "entries": {
                "a": {"key": ["x"], "content": "c", "always_active": True},
                "b": {"key": ["y"], "content": "c", "insertion_order": 42},
            }
        }
        entries = {e.source_key: e for e in lorebook.parse_world_info(data)}
        assert entries["a"].always_active is True
        assert entries["b"].priority == 42
        assert entries["b"].always_active is False

    def test_title_falls_back_to_first_keyword(self):
        data = {"entries": {"9": {"key": ["Ashrot Corruption"], "content": "c"}}}
        (entry,) = lorebook.parse_world_info(data)
        assert entry.title == "Ashrot Corruption"

    def test_empty_or_malformed_input_is_safe(self):
        assert lorebook.parse_world_info({}) == []
        assert lorebook.parse_world_info({"entries": {}}) == []
        # entries without content are skipped
        assert lorebook.parse_world_info({"entries": {"1": {"key": ["k"]}}}) == []


class TestLorebookScan:
    def _entries(self):
        return lorebook.parse_world_info(
            json.loads(LOREBOOK_JSON.read_text(encoding="utf-8"))
        )

    def test_constant_and_keyword_matches_priority_ordered(self):
        turns = [
            {"speaker": "gm", "text": "The temple guards ignore you."},
            {"speaker": "player", "text": "I ask about the Blood Guild."},
        ]
        matched = lorebook.match_entries(self._entries(), turns, [])
        titles_or_keys = [(e.source_key, e.priority) for e in matched]
        # constant entry always matches; "Blood Guild" matches entry 1;
        # priority DESC ordering puts the constant (100) first, guild (50) second.
        assert titles_or_keys == [("0", 100), ("1", 50)]

    def test_case_insensitive_and_word_boundary(self):
        turns = [{"speaker": "p", "text": "tell me about the BLOOD GUILD treaty"}]
        matched = lorebook.match_entries(self._entries(), turns, [])
        assert "1" in {e.source_key for e in matched}

        # "Vess" must not match inside "vessel" (word-boundary matching)
        turns2 = [{"speaker": "p", "text": "a glass vessel held the water"}]
        matched2 = lorebook.match_entries(self._entries(), turns2, [])
        assert "3" not in {e.source_key for e in matched2}
        # ... but the constant entry still comes through
        assert "0" in {e.source_key for e in matched2}

    def test_depth_limits_history(self):
        old = [{"speaker": "gm", "text": "long ago, the Rookery Down fell."}]
        recent = [
            {"speaker": "gm", "text": "turn one"},
            {"speaker": "player", "text": "turn two"},
            {"speaker": "gm", "text": "turn three"},
        ]
        turns = old + recent
        # depth=3 → only the last 3 turns scanned; "Rookery Down" is older
        assert "2" not in {e.source_key for e in lorebook.match_entries(self._entries(), turns, [], depth=3)}
        # depth=5 → the old mention is in range
        assert "2" in {e.source_key for e in lorebook.match_entries(self._entries(), turns, [], depth=5)}

    def test_player_actions_count_as_context(self):
        matched = lorebook.match_entries(
            self._entries(), [], ["I hand the silverbell dust to the guard"]
        )
        assert "4" in {e.source_key for e in matched}  # "silverbell dust" keyword

    def test_no_match_returns_only_constant(self):
        matched = lorebook.match_entries(
            self._entries(), [{"speaker": "p", "text": "hello there"}], []
        )
        assert [e.source_key for e in matched] == ["0"]

    @pytest.mark.asyncio
    async def test_scan_recent_context_from_db(self, tmp_path):
        conn = await _content_conn(tmp_path)
        try:
            data = json.loads(LOREBOOK_JSON.read_text(encoding="utf-8"))
            n = await lorebook.import_world_info(conn, data, pack_id="pack_lb")
            assert n == 5
            matched = await lorebook.scan_recent_context(
                conn,
                [{"speaker": "gm", "text": "the Blood Guild watches"}],
                [],
            )
            # DB rows carry title (schema is frozen — no source_key column):
            # entry 0 has no keywords -> title "Entry 0"; entry 1 -> first keyword.
            assert {e.title for e in matched} == {"Entry 0", "Blood Guild"}
            # pack filter: another pack id yields nothing
            assert await lorebook.scan_recent_context(
                conn, [{"speaker": "gm", "text": "Blood Guild"}], [], pack_ids=["other"]
            ) == []
        finally:
            await conn.close()

    @pytest.mark.asyncio
    async def test_import_is_idempotent(self, tmp_path):
        conn = await _content_conn(tmp_path)
        try:
            data = json.loads(LOREBOOK_JSON.read_text(encoding="utf-8"))
            await lorebook.import_world_info(conn, data, pack_id="pack_lb")
            await lorebook.import_world_info(conn, data, pack_id="pack_lb")
            cur = await conn.execute(
                "SELECT COUNT(*) AS n FROM lorebook_entries WHERE lore_pack_id='pack_lb'"
            )
            assert (await cur.fetchone())["n"] == 5
            cur = await conn.execute(
                "SELECT pack_type, chunk_count FROM lore_packs WHERE id='pack_lb'"
            )
            row = await cur.fetchone()
            assert row["pack_type"] == "sillytavern_lorebook"
            assert row["chunk_count"] == 0
        finally:
            await conn.close()


# ---------------------------------------------------------------------------
# module chunker + ingest (plan §7: ~450-token chunks, ~60 overlap)
# ---------------------------------------------------------------------------


class TestChunker:
    def test_deterministic_sized_and_indexed(self):
        text = DUNGEON_MD.read_text(encoding="utf-8")
        first = module_ingest.chunk_text(text)
        second = module_ingest.chunk_text(text)
        assert first == second  # frozen-dataclass equality => deterministic
        assert len(first) >= 2  # the dungeon fixture spans several chunks
        assert [c.index for c in first] == list(range(len(first)))
        for chunk in first:
            assert module_ingest.estimate_tokens(chunk.text) <= module_ingest.DEFAULT_TARGET_TOKENS

    def test_overlap_is_tail_of_previous_chunk(self):
        text = DUNGEON_MD.read_text(encoding="utf-8")
        chunks = module_ingest.chunk_text(text)
        for prev, cur in zip(chunks, chunks[1:]):
            tail = module_ingest.tail_of(prev.text, module_ingest.DEFAULT_OVERLAP_TOKENS)
            if tail:  # overlap is best-effort; it is dropped when it cannot fit
                assert cur.text.startswith(tail)

    def test_section_headings_tracked(self):
        chunks = module_ingest.chunk_text(DUNGEON_MD.read_text(encoding="utf-8"))
        headings = {c.section_heading for c in chunks if c.section_heading}
        assert headings, "expected at least one chunk under a markdown heading"
        assert any(h.startswith("Area") for h in headings)

    def test_empty_input(self):
        assert module_ingest.chunk_text("") == []
        assert module_ingest.chunk_text("   \n\n  ") == []

    def test_oversized_paragraph_is_hard_split(self):
        text = "word " * 2000  # ~2500 estimated tokens, one paragraph
        chunks = module_ingest.chunk_text(text)
        assert len(chunks) >= 2
        assert all(module_ingest.estimate_tokens(c.text) <= module_ingest.DEFAULT_TARGET_TOKENS for c in chunks)
        assert "".join(c.text for c in chunks).split()[:5] == text.split()[:5]

    def test_estimate_tokens_heuristic(self):
        assert module_ingest.estimate_tokens("") == 0
        assert module_ingest.estimate_tokens("a") >= 1
        assert module_ingest.estimate_tokens("x" * 400) == 100


class TestModuleIngest:
    @pytest.mark.asyncio
    async def test_ingest_dungeon_fixture_end_to_end(self, tmp_path):
        conn = await _content_conn(tmp_path)
        try:
            report = await module_ingest.ingest_module_file(conn, DUNGEON_MD)
            assert report.chunk_count >= 2

            cur = await conn.execute("SELECT * FROM lore_packs WHERE id = ?", (report.pack_id,))
            pack = await cur.fetchone()
            assert pack["pack_type"] == "adventure_module"
            assert pack["chunk_count"] == report.chunk_count
            assert pack["source_filename"] == "sample_one_page_dungeon.md"
            assert pack["title"]

            cur = await conn.execute(
                "SELECT chunk_index, content, section_heading, embedding "
                "FROM lore_chunks WHERE lore_pack_id = ? ORDER BY chunk_index",
                (report.pack_id,),
            )
            rows = await cur.fetchall()
            assert len(rows) == report.chunk_count
            assert [r["chunk_index"] for r in rows] == list(range(report.chunk_count))
            # v1 has no embeddings (M6 RAG = phase 2): empty-BLOB placeholders.
            assert all(bytes(r["embedding"]) == b"" for r in rows)
            joined = " ".join(r["content"] for r in rows)
            assert "thirteen" in joined.lower()
            assert any(r["section_heading"] for r in rows)
        finally:
            await conn.close()

    @pytest.mark.asyncio
    async def test_reingest_is_idempotent(self, tmp_path):
        conn = await _content_conn(tmp_path)
        try:
            r1 = await module_ingest.ingest_module_file(conn, DUNGEON_MD)
            r2 = await module_ingest.ingest_module_file(conn, DUNGEON_MD)
            assert r1.pack_id == r2.pack_id  # content-hash id => stable
            assert r1.chunk_count == r2.chunk_count
            cur = await conn.execute(
                "SELECT COUNT(*) AS n FROM lore_chunks WHERE lore_pack_id = ?", (r1.pack_id,)
            )
            assert (await cur.fetchone())["n"] == r1.chunk_count
        finally:
            await conn.close()

    @pytest.mark.asyncio
    async def test_txt_ingest(self, tmp_path):
        conn = await _content_conn(tmp_path)
        try:
            src = tmp_path / "notes.txt"
            src.write_text("The lighthouse keeper keeps a ledger of debts. " * 40, encoding="utf-8")
            report = await module_ingest.ingest_module_file(conn, src)
            assert report.chunk_count == 1
            cur = await conn.execute(
                "SELECT content FROM lore_chunks WHERE lore_pack_id = ?", (report.pack_id,)
            )
            assert "ledger of debts" in (await cur.fetchone())["content"]
        finally:
            await conn.close()

    @pytest.mark.asyncio
    async def test_pdf_ingest_with_mocked_pypdf(self, tmp_path, monkeypatch):
        """PDF text extraction is mocked (no live PDF fixture; pypdf API stable)."""

        class _FakePage:
            def __init__(self, text):
                self._text = text

            def extract_text(self):
                return self._text

        class _FakeReader:
            def __init__(self, path):
                self.pages = [
                    _FakePage("Chapter One: The Drowned Choir sings at dusk."),
                    _FakePage("Chapter Two: The bell rope is silver and cold."),
                ]

        monkeypatch.setattr("pypdf.PdfReader", _FakeReader)
        conn = await _content_conn(tmp_path)
        try:
            src = tmp_path / "module.pdf"
            src.write_bytes(b"%PDF-1.4 fake")  # content irrelevant — reader is faked
            report = await module_ingest.ingest_module_file(conn, src)
            assert report.chunk_count >= 1
            cur = await conn.execute(
                "SELECT content FROM lore_chunks WHERE lore_pack_id = ? ORDER BY chunk_index",
                (report.pack_id,),
            )
            rows = await cur.fetchall()
            joined = " ".join(row["content"] for row in rows)
            assert "Drowned Choir" in joined
            assert "silver and cold" in joined
        finally:
            await conn.close()

    def test_chunk_file_dispatches_on_suffix(self, tmp_path):
        md = tmp_path / "a.md"
        md.write_text("# H\n\nBody text here.", encoding="utf-8")
        chunks = module_ingest.chunk_file(md)
        assert chunks and chunks[0].section_heading == "H"
