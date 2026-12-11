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

from app.content import lorebook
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
