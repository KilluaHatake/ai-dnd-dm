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
import logging
import random
from collections import Counter
from pathlib import Path

import httpx
import pytest

from app.content import lorebook, module_ingest, oracles, srd_lookup, srd_sync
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


# ---------------------------------------------------------------------------
# Datasworn oracle loader + weighted roller (plan §7)
# ---------------------------------------------------------------------------


class TestOracleLoader:
    def _tables(self):
        doc = json.loads(SAMPLE_DATASWORNS.read_text(encoding="utf-8"))
        return oracles.parse_datasworn_collection(doc)

    def test_parses_rows_into_weighted_entries(self):
        tables = {t.id: t for t in self._tables()}
        cat = tables["test/oracles/twist/catastrophe"]
        assert cat.name == "Catastrophe"
        assert cat.category == "Twist Oracles"
        # weights derive from row min/max ranges
        assert [(e.min_roll, e.max_roll, e.weight) for e in cat.entries] == [
            (1, 50, 50),
            (51, 80, 30),
            (81, 100, 20),
        ]
        assert cat.total_weight == 100

    def test_empty_table_is_dropped(self):
        ids = {t.id for t in self._tables()}
        assert "test/oracles/twist/hollow" not in ids

    def test_parses_nested_collections(self):
        """Real classic.json bundles oracle_collections under a group's
        ``collections`` key (e.g. Ask-the-Oracle columns); those rollables
        must be parsed too, sharing the group's category."""
        doc = {
            "oracles": {
                "moves": {
                    "name": "Moves",
                    "contents": {
                        "endure_harm": {
                            "_id": "t/moves/endure_harm",
                            "type": "oracle_rollable",
                            "name": "Endure Harm",
                            "rows": [{"min": 1, "max": 100, "text": "face it"}],
                        }
                    },
                    "collections": {
                        "ask_the_oracle": {
                            "type": "oracle_collection",
                            "name": "Ask the Oracle",
                            "contents": {
                                "almost_certain": {
                                    "_id": "t/moves/ask_the_oracle/almost_certain",
                                    "type": "oracle_rollable",
                                    "name": "Almost Certain",
                                    "rows": [
                                        {"min": 1, "max": 10, "text": "No"},
                                        {"min": 11, "max": 100, "text": "Yes"},
                                    ],
                                }
                            },
                        }
                    },
                }
            }
        }
        tables = {t.id: t for t in oracles.parse_datasworn_collection(doc)}
        assert "t/moves/endure_harm" in tables
        nested = tables["t/moves/ask_the_oracle/almost_certain"]
        assert nested.category == "Moves"
        assert [(e.min_roll, e.max_roll, e.weight) for e in nested.entries] == [(1, 10, 10), (11, 100, 90)]

    def test_load_from_dir_finds_all_collections(self, tmp_path):
        # copy the sample into a dir alongside a second (delve-like) file
        (tmp_path / "classic.json").write_text(SAMPLE_DATASWORNS.read_text(encoding="utf-8"), encoding="utf-8")
        delve = json.loads(SAMPLE_DATASWORNS.read_text(encoding="utf-8"))
        delve["_id"] = "test/delve"
        (tmp_path / "delve.json").write_text(json.dumps(delve), encoding="utf-8")
        tables = oracles.load_oracle_tables_from_dir(tmp_path)
        assert len(tables) == 6  # 3 per file (hollow dropped)

    @pytest.mark.asyncio
    async def test_store_and_reload_roundtrip(self, tmp_path):
        conn = await _content_conn(tmp_path)
        try:
            tables = self._tables()
            n = await oracles.store_oracle_tables(conn, tables)
            assert n == 3
            cur = await conn.execute("SELECT COUNT(*) AS n FROM oracle_tables")
            assert (await cur.fetchone())["n"] == 3
            # idempotent re-store (upsert by id)
            await oracles.store_oracle_tables(conn, tables)
            cur = await conn.execute("SELECT COUNT(*) AS n FROM oracle_tables")
            assert (await cur.fetchone())["n"] == 3
        finally:
            await conn.close()


class TestOracleRoller:
    def _roller(self, seed=1234):
        doc = json.loads(SAMPLE_DATASWORNS.read_text(encoding="utf-8"))
        tables = oracles.parse_datasworn_collection(doc)
        return oracles.OracleRoller(tables, seed=seed)

    def test_seeded_rolls_are_deterministic(self):
        a = [self._roller(seed=77).roll("test/oracles/twist/catastrophe").label for _ in range(25)]
        b = [self._roller(seed=77).roll("test/oracles/twist/catastrophe").label for _ in range(25)]
        assert a == b

    def test_injected_rng_is_honored(self):
        doc = json.loads(SAMPLE_DATASWORNS.read_text(encoding="utf-8"))
        tables = oracles.parse_datasworn_collection(doc)
        r1 = oracles.OracleRoller(tables, rng=random.Random(5))
        r2 = oracles.OracleRoller(tables, rng=random.Random(5))
        seq1 = [r1.roll("test/oracles/twist/omen").label for _ in range(10)]
        seq2 = [r2.roll("test/oracles/twist/omen").label for _ in range(10)]
        assert seq1 == seq2

    def test_weighted_distribution_roughly_matches(self):
        roller = self._roller(seed=2024)
        counts = Counter(
            roller.roll("test/oracles/twist/catastrophe").label for _ in range(4000)
        )
        by_label = {
            e.label: e.weight
            for t in oracles.parse_datasworn_collection(
                json.loads(SAMPLE_DATASWORNS.read_text(encoding="utf-8"))
            )
            if t.id == "test/oracles/twist/catastrophe"
            for e in t.entries
        }
        total = sum(counts.values())
        for label, count in counts.items():
            expected = by_label[label] / 100
            # generous bounds — the point is gross weighting, not exactness
            assert abs(count / total - expected) < 0.08, (label, count / total, expected)

    def test_zero_weight_entry_never_selected(self):
        table = oracles.OracleTable(
            id="t0", category="c", name="zero",
            entries=(
                oracles.OracleEntry(label="dead", weight=0, min_roll=1, max_roll=50),
                oracles.OracleEntry(label="alive", weight=1, min_roll=51, max_roll=100),
            ),
        )
        roller = oracles.OracleRoller([table], seed=3)
        labels = {roller.roll("t0").label for _ in range(200)}
        assert labels == {"alive"}

    def test_unknown_table_raises(self):
        roller = self._roller()
        with pytest.raises(oracles.OracleRollError):
            roller.roll("does/not/exist")

    def test_roll_in_category_picks_from_group(self):
        roller = self._roller(seed=8)
        table, entry = roller.roll_in_category("Twist Oracles")
        assert table.category == "Twist Oracles"
        assert entry.label

    @pytest.mark.asyncio
    async def test_load_roller_from_db(self, tmp_path):
        conn = await _content_conn(tmp_path)
        try:
            doc = json.loads(SAMPLE_DATASWORNS.read_text(encoding="utf-8"))
            await oracles.store_oracle_tables(conn, oracles.parse_datasworn_collection(doc))
            roller = await oracles.load_roller(conn, seed=11)
            entry = roller.roll("test/oracles/npcs/motivation")
            assert entry.weight > 0
        finally:
            await conn.close()


class TestDataswornFetch:
    """Graceful degradation: a failed fetch must warn + leave tables empty,
    never raise into the caller (task V3 §3 — the gate must not depend on it)."""

    @pytest.mark.asyncio
    async def test_network_failure_is_graceful(self, tmp_path, caplog):
        def handler(request):
            raise httpx.ConnectError("simulated offline", request=request)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            with caplog.at_level(logging.WARNING, logger="app.content.oracles"):
                report = await oracles.fetch_datasworn_packs(
                    tmp_path, client=client, packs=("classic", "delve")
                )
            assert report.fetched == ()
            assert len(report.warnings) == 2
            assert any("oracle" in w.lower() for w in report.warnings)
            # nothing written
            assert list(tmp_path.glob("*.json")) == []
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_successful_fetch_writes_and_parses(self, tmp_path):
        payload = json.loads(SAMPLE_DATASWORNS.read_text(encoding="utf-8"))

        def handler(request):
            return httpx.Response(200, json=payload)

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            report = await oracles.fetch_datasworn_packs(
                tmp_path, client=client, packs=("classic", "delve")
            )
            assert report.fetched == ("classic", "delve")
            assert (tmp_path / "classic.json").exists()
            assert (tmp_path / "delve.json").exists()
            tables = oracles.load_oracle_tables_from_dir(tmp_path)
            assert len(tables) == 6
        finally:
            await client.aclose()

    @pytest.mark.asyncio
    async def test_http_error_status_is_graceful(self, tmp_path):
        def handler(request):
            return httpx.Response(404, text="not found")

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            report = await oracles.fetch_datasworn_packs(tmp_path, client=client, packs=("classic",))
            assert report.fetched == ()
            assert len(report.warnings) == 1
        finally:
            await client.aclose()


# ---------------------------------------------------------------------------
# Open5e SRD sync (HTTP fully mocked — no live calls in tests)
# ---------------------------------------------------------------------------


def _doc():
    return {"key": "srd-2014", "name": "System Reference Document 5.1"}


def _canned_dataset():
    """Minimal records in the real Open5e v2 shape (verified live 2026-12)."""
    return {
        "creatures": [
            {
                "key": "srd_goblin",
                "name": "Goblin",
                "document": _doc(),
                "type": {"name": "Humanoid", "key": "humanoid"},
                "size": {"name": "Small", "key": "small"},
                "challenge_rating": 0.25,
                "armor_class": 15,
                "armor_detail": "leather armor, shield",
                "hit_points": 7,
                "hit_dice": "2d6",
                "speed": {"walk": 30, "unit": "feet"},
                "ability_scores": {"strength": 8, "dexterity": 14, "constitution": 10,
                                   "intelligence": 10, "wisdom": 8, "charisma": 8},
                "modifiers": {"strength": -1, "dexterity": 2},
                "alignment": "lawful evil",
                "actions": [{"name": "Scimitar", "desc": "Melee Weapon Attack: +4 to hit..."}],
                "environments": [{"name": "Caves", "key": "caves"}, {"name": "Hills", "key": "hills"}],
            },
            {
                "key": "srd_ogre",
                "name": "Ogre",
                "document": _doc(),
                "type": {"name": "Giant", "key": "giant"},
                "size": {"name": "Large", "key": "large"},
                "challenge_rating": 2.0,
                "armor_class": 11,
                "hit_points": 59,
                "speed": {"walk": 40, "unit": "feet"},
                "ability_scores": {"strength": 19, "dexterity": 9, "constitution": 16,
                                   "intelligence": 5, "wisdom": 7, "charisma": 7},
                "actions": [],
                "environments": [{"name": "Hills", "key": "hills"}],
            },
            {
                "key": "srd_bandit",
                "name": "Bandit",
                "document": _doc(),
                "type": {"name": "Humanoid", "key": "humanoid"},
                "size": {"name": "Medium", "key": "medium"},
                "challenge_rating": 0.125,
                "armor_class": 12,
                "hit_points": 11,
                "speed": {"walk": 30, "unit": "feet"},
                "ability_scores": {"strength": 11, "dexterity": 12, "constitution": 12,
                                   "intelligence": 10, "wisdom": 10, "charisma": 10},
                "actions": [],
                "environments": [],
            },
        ],
        "spells": [
            {
                "key": "srd_fireball",
                "name": "Fireball",
                "document": _doc(),
                "level": 3,
                "school": {"name": "Evocation", "key": "evocation"},
                "casting_time": "1 action",
                "range_text": "150 feet",
                "duration": "Instantaneous",
                "classes": [{"name": "Sorcerer", "key": "srd_sorcerer"}, {"name": "Wizard", "key": "srd_wizard"}],
                "desc": "A bright streak flashes from your pointing finger...",
                "higher_level": "When you cast this spell using a spell slot of 4th level or higher, the damage increases by 1d6 for each slot level above 3rd.",
                "ritual": False,
                "concentration": False,
            },
            {
                "key": "srd_ember-lash",
                "name": "Ember Lash",
                "document": _doc(),
                "level": 2,
                "school": {"name": "Evocation", "key": "evocation"},
                "casting_time": "1 bonus action",
                "range_text": "30 feet",
                "duration": "Instantaneous",
                "classes": [{"name": "Sorcerer", "key": "srd_sorcerer"}],
                "desc": "You snap your fingers and a whip of cindering flame...",
                "higher_level": None,
                "ritual": False,
                "concentration": False,
            },
        ],
        "items": [
            {
                "key": "srd_flame-tongue",
                "name": "Flame Tongue",
                "document": _doc(),
                "category": {"name": "Weapon", "key": "weapon"},
                "rarity": {"name": "Rare", "key": "rare", "rank": 3},
                "desc": "You can use a bonus action to speak this magic sword's command word...",
                "requires_attunement": True,
                "attunement_detail": "requires attunement",
                "weapon": None,
                "armor": None,
                "cost": "0.00",
                "weight": "3.000",
                "weight_unit": "lb",
            },
            {
                "key": "srd_cloak-of-quiet-steps",
                "name": "Cloak of Quiet Steps",
                "document": _doc(),
                "category": {"name": "Wondrous item", "key": "wondrous-item"},
                "rarity": {"name": "Uncommon", "key": "uncommon", "rank": 2},
                "desc": "While wearing this cloak of grey wool, you make no sound...",
                "requires_attunement": True,
                "attunement_detail": "requires attunement",
                "cost": "0.00",
                "weight": "1.000",
                "weight_unit": "lb",
            },
        ],
    }


def _make_handler(dataset, *, fail_creature_calls=0, fail_status=503, creature_page_size=2):
    """MockTransport handler serving canned pages; records every request URL."""

    state = {"requests": [], "creature_calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(str(request.url))
        path = request.url.path
        page = int(request.url.params.get("page", "1"))
        if path.endswith("/creatures/"):
            state["creature_calls"] += 1
            if state["creature_calls"] <= fail_creature_calls:
                return httpx.Response(fail_status, json={"error": "busy"})
            rows = dataset["creatures"]
            start = (page - 1) * creature_page_size
            chunk = rows[start : start + creature_page_size]
            next_url = None
            if start + creature_page_size < len(rows):
                next_url = (
                    "https://api.open5e.com/v2/creatures/"
                    f"?document__key__in=srd-2014&limit=100&page={page + 1}"
                )
            return httpx.Response(
                200, json={"count": len(rows), "next": next_url, "previous": None, "results": chunk}
            )
        if path.endswith("/spells/"):
            return httpx.Response(
                200,
                json={"count": len(dataset["spells"]), "next": None, "previous": None, "results": dataset["spells"]},
            )
        if path.endswith("/magicitems/"):
            return httpx.Response(
                200,
                json={"count": len(dataset["items"]), "next": None, "previous": None, "results": dataset["items"]},
            )
        return httpx.Response(404, json={"error": "not found"})

    return handler, state


class _SleepRecorder:
    def __init__(self):
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


class TestSrdSyncMappers:
    def test_map_creature(self):
        rec = _canned_dataset()["creatures"][0]
        row = srd_sync.map_creature(rec)
        assert row["slug"] == "srd_goblin"
        assert row["name"] == "Goblin"
        assert row["source_doc"] == "srd-2014"
        assert row["creature_type"] == "Humanoid"
        assert row["size"] == "Small"
        assert row["cr"] == 0.25
        assert row["ac"] == 15
        assert row["hp"] == 7
        assert json.loads(row["speed_json"])["walk"] == 30
        assert json.loads(row["stats_json"])["ability_scores"]["strength"] == 8
        assert json.loads(row["actions_json"])[0]["name"] == "Scimitar"
        assert json.loads(row["environment_tags_json"]) == ["Caves", "Hills"]

    def test_map_spell_appends_higher_level(self):
        row = srd_sync.map_spell(_canned_dataset()["spells"][0])
        assert row["slug"] == "srd_fireball"
        assert row["level"] == 3
        assert row["school"] == "Evocation"
        assert json.loads(row["classes_json"]) == ["Sorcerer", "Wizard"]
        assert "4th level or higher" in row["description"]

    def test_map_spell_without_higher_level(self):
        row = srd_sync.map_spell(_canned_dataset()["spells"][1])
        assert row["description"].startswith("You snap your fingers")
        assert "higher" not in row["description"].lower()

    def test_map_magic_item(self):
        row = srd_sync.map_magic_item(_canned_dataset()["items"][0])
        assert row["slug"] == "srd_flame-tongue"
        assert row["category"] == "Weapon"
        assert row["rarity"] == "Rare"
        props = json.loads(row["properties_json"])
        assert props["requires_attunement"] is True

    def test_mappers_skip_keyless_records(self):
        assert srd_sync.map_creature({"name": "No Key"}) is None
        assert srd_sync.map_spell({"name": "No Key"}) is None
        assert srd_sync.map_magic_item({"name": "No Key"}) is None


class TestSrdSyncHTTP:
    @pytest.mark.asyncio
    async def test_sync_paginates_filters_and_upserts(self, tmp_path):
        dataset = _canned_dataset()
        handler, state = _make_handler(dataset)
        sleeps = _SleepRecorder()
        options = srd_sync.SyncOptions(rate_limit_seconds=0.25, backoff_base=1.0, sleep=sleeps)
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client = srd_sync.Open5eClient(http, options=options)
        conn = await _content_conn(tmp_path)
        try:
            report = await srd_sync.sync_srd(conn, client=client)
            assert (report.creatures, report.spells, report.items) == (3, 2, 2)

            # SRD 5.1 filter applied on the first request of every endpoint
            first_requests = [u for u in state["requests"] if "page=" not in u]
            assert len(first_requests) == 3
            assert all("document__key__in=srd-2014" in u for u in first_requests)

            # rate-limit sleep between the two creature pages (spells/items single-page)
            assert sleeps.delays == [0.25]

            cur = await conn.execute("SELECT * FROM srd_creatures WHERE slug='srd_goblin'")
            goblin = await cur.fetchone()
            assert goblin["cr"] == 0.25
            assert goblin["creature_type"] == "Humanoid"
            cur = await conn.execute("SELECT description FROM srd_spells WHERE slug='srd_fireball'")
            assert "4th level or higher" in (await cur.fetchone())["description"]
            cur = await conn.execute("SELECT rarity FROM srd_items WHERE slug='srd_flame-tongue'")
            assert (await cur.fetchone())["rarity"] == "Rare"
        finally:
            await conn.close()
            await http.aclose()

    @pytest.mark.asyncio
    async def test_rerun_is_idempotent_and_upserts_changes(self, tmp_path):
        dataset = _canned_dataset()
        conn = await _content_conn(tmp_path)
        try:
            for run in (1, 2):
                handler, _ = _make_handler(dataset)
                http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                client = srd_sync.Open5eClient(
                    http, options=srd_sync.SyncOptions(rate_limit_seconds=0.0, sleep=_SleepRecorder())
                )
                report = await srd_sync.sync_srd(conn, client=client)
                await http.aclose()
                assert (report.creatures, report.spells, report.items) == (3, 2, 2)
                if run == 1:
                    dataset["creatures"][0]["name"] = "Goblin Chief"  # change upstream

            cur = await conn.execute("SELECT COUNT(*) AS n FROM srd_creatures")
            assert (await cur.fetchone())["n"] == 3
            cur = await conn.execute("SELECT name FROM srd_creatures WHERE slug='srd_goblin'")
            assert (await cur.fetchone())["name"] == "Goblin Chief"
        finally:
            await conn.close()

    @pytest.mark.asyncio
    async def test_retry_with_backoff_on_503(self, tmp_path):
        dataset = _canned_dataset()
        handler, state = _make_handler(dataset, fail_creature_calls=2, fail_status=503)
        sleeps = _SleepRecorder()
        options = srd_sync.SyncOptions(
            rate_limit_seconds=0.25, backoff_base=1.0, max_retries=3, sleep=sleeps
        )
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client = srd_sync.Open5eClient(http, options=options)
        conn = await _content_conn(tmp_path)
        try:
            report = await srd_sync.sync_srd(conn, client=client)
            assert report.creatures == 3
            # 2x503 + 2 pages (3 creatures, page size 2) = 4 creature calls
            assert state["creature_calls"] == 4
            # exponential backoff 1.0*2^0, 1.0*2^1, then rate-limit sleep between pages
            assert sleeps.delays == [1.0, 2.0, 0.25]
        finally:
            await conn.close()
            await http.aclose()

    @pytest.mark.asyncio
    async def test_non_retryable_status_raises_immediately(self, tmp_path):
        dataset = _canned_dataset()
        handler, state = _make_handler(dataset, fail_creature_calls=99, fail_status=404)
        sleeps = _SleepRecorder()
        options = srd_sync.SyncOptions(rate_limit_seconds=0.0, sleep=sleeps)
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client = srd_sync.Open5eClient(http, options=options)
        conn = await _content_conn(tmp_path)
        try:
            with pytest.raises(srd_sync.Open5eSyncError):
                await srd_sync.sync_srd(conn, client=client)
            assert len(state["requests"]) == 1  # first endpoint, no retries
            assert sleeps.delays == []
        finally:
            await conn.close()
            await http.aclose()


# ---------------------------------------------------------------------------
# offline SRD lookup + local-corpus fallback (Q2=c)
# ---------------------------------------------------------------------------


async def _seed_lookup_db(conn):
    await conn.executemany(
        "INSERT INTO srd_creatures (slug, name, source_doc, creature_type, size, cr, ac, hp,"
        " speed_json, stats_json, actions_json, environment_tags_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            ("srd_goblin", "Goblin", "srd-2014", "Humanoid", "Small", 0.25, 15, 7,
             '{"walk": 30, "unit": "feet"}', '{"ability_scores": {"strength": 8}}',
             '[{"name": "Scimitar"}]', '["Caves", "Hills"]'),
            ("srd_ogre", "Ogre", "srd-2014", "Giant", "Large", 2.0, 11, 59,
             '{"walk": 40, "unit": "feet"}', '{}', '[]', '["Hills"]'),
            ("srd_bandit", "Bandit", "srd-2014", "Humanoid", "Medium", 0.125, 12, 11,
             '{"walk": 30, "unit": "feet"}', '{}', '[]', '["Forest"]'),
        ],
    )
    await conn.executemany(
        "INSERT INTO srd_spells (slug, name, level, school, casting_time, range_text, duration,"
        " classes_json, description) VALUES (?,?,?,?,?,?,?,?,?)",
        [
            ("srd_fireball", "Fireball", 3, "Evocation", "1 action", "150 feet", "Instantaneous",
             '["Sorcerer", "Wizard"]', "A bright streak flashes..."),
            ("srd_ember-lash", "Ember Lash", 2, "Evocation", "1 bonus action", "30 feet",
             "Instantaneous", '["Sorcerer"]', "You snap your fingers..."),
            ("srd_whisperwind", "Whisperwind", 1, "Transmutation", "1 action",
             "Self (15-foot radius)", "Concentration, up to 10 minutes", '["Druid"]',
             "A soft wind follows you..."),
        ],
    )
    await conn.executemany(
        "INSERT INTO srd_items (slug, name, category, rarity, properties_json, description)"
        " VALUES (?,?,?,?,?,?)",
        [
            ("srd_flame-tongue", "Flame Tongue", "Weapon", "Rare", '{"requires_attunement": true}',
             "A flaming sword."),
            ("srd_cloak", "Cloak of Quiet Steps", "Wondrous item", "Uncommon",
             '{"requires_attunement": true}', "A silent cloak."),
            ("srd_rope", "Rope of Climbing", "Wondrous item", "Common", '{}', "A cooperative rope."),
        ],
    )


async def _seeded_conn(tmp_path):
    conn = await _content_conn(tmp_path)
    await _seed_lookup_db(conn)
    return conn


class TestSrdLookupDB:
    @pytest.mark.asyncio
    async def test_creatures_by_cr_range(self, tmp_path):
        conn = await _seeded_conn(tmp_path)
        try:
            low = await srd_lookup.creatures_by_cr(conn, 0.0, 1.0)
            assert {c["name"] for c in low} == {"Goblin", "Bandit"}
            high = await srd_lookup.creatures_by_cr(conn, 1.0, 3.0)
            assert {c["name"] for c in high} == {"Ogre"}
        finally:
            await conn.close()

    @pytest.mark.asyncio
    async def test_creatures_by_type_and_tags(self, tmp_path):
        conn = await _seeded_conn(tmp_path)
        try:
            humanoids = await srd_lookup.creatures_by_type(conn, "humanoid")
            assert {c["name"] for c in humanoids} == {"Goblin", "Bandit"}
            cave_dweller = await srd_lookup.creatures_by_type(conn, "caves")
            assert {c["name"] for c in cave_dweller} == {"Goblin"}
        finally:
            await conn.close()

    @pytest.mark.asyncio
    async def test_find_creature_exact_and_fuzzy(self, tmp_path):
        conn = await _seeded_conn(tmp_path)
        try:
            found = await srd_lookup.find_creature(conn, "goblin")
            assert len(found) == 1 and found[0]["name"] == "Goblin"
            fuzzy = await srd_lookup.find_creature(conn, "gobblin")
            assert fuzzy and fuzzy[0]["name"] == "Goblin"
            assert await srd_lookup.find_creature(conn, "zzzz nobody") == []
        finally:
            await conn.close()

    @pytest.mark.asyncio
    async def test_spell_and_item_queries(self, tmp_path):
        conn = await _seeded_conn(tmp_path)
        try:
            assert [s["name"] for s in await srd_lookup.spells_by_level(conn, 2)] == ["Ember Lash"]
            evocations = await srd_lookup.spells_by_school(conn, "evocation")
            assert {s["name"] for s in evocations} == {"Fireball", "Ember Lash"}
            fire = await srd_lookup.find_spell(conn, "faeball")
            assert fire and fire[0]["name"] == "Fireball"
            rares = await srd_lookup.items_by_rarity(conn, "rare")
            assert {i["name"] for i in rares} == {"Flame Tongue"}
            cloak = await srd_lookup.find_item(conn, "cloak of quiet steps")
            assert cloak and cloak[0]["rarity"] == "Uncommon"
        finally:
            await conn.close()


class TestSrdCorpusFallback:
    """Q2=c: when content.db lacks a hit, parse the local dnd5e-srd corpus."""

    def test_parse_creature_md(self):
        text = (CORPUS_ROOT / "10_Monsters/Monsters_Each/Thornback_Boar.md").read_text(encoding="utf-8")
        parsed = srd_lookup.parse_creature_md(text)
        assert parsed["name"] == "Thornback Boar"
        assert parsed["size"] == "Medium"
        assert parsed["creature_type"] == "beast"
        assert parsed["ac"] == 12
        assert parsed["hp"] == 19
        assert parsed["cr"] == 0.25  # "Challenge 1/4"
        assert parsed["ability_scores"]["strength"] == 13

    def test_parse_creature_md_integer_cr(self):
        text = "## Lich\n\n*Medium undead, any evil alignment*\n\n**Challenge** 21 (33,000 XP)\n"
        parsed = srd_lookup.parse_creature_md(text)
        assert parsed["cr"] == 21.0
        assert parsed["creature_type"] == "undead"

    def test_parse_spell_md(self):
        text = (CORPUS_ROOT / "07_Spells/Spells_Each/Ember_Lash.md").read_text(encoding="utf-8")
        parsed = srd_lookup.parse_spell_md(text)
        assert parsed["name"] == "Ember Lash"
        assert parsed["level"] == 2
        assert parsed["school"] == "evocation"
        assert parsed["casting_time"] == "1 bonus action"
        assert parsed["range_text"] == "30 feet"
        assert parsed["duration"] == "Instantaneous"
        assert "Dexterity saving throw" in parsed["description"]

    def test_parse_item_md(self):
        text = (CORPUS_ROOT / "09_Magic_Items/Magic_Items_Each/Cloak_of_Quiet_Steps.md").read_text(encoding="utf-8")
        parsed = srd_lookup.parse_item_md(text)
        assert parsed["name"] == "Cloak of Quiet Steps"
        assert parsed["category"] == "Wondrous item"
        assert parsed["rarity"] == "uncommon"
        assert parsed["requires_attunement"] is True

    def test_scan_corpus_finds_all_fixtures(self):
        creatures = srd_lookup.scan_corpus_creatures(CORPUS_ROOT)
        assert {c["name"] for c in creatures} == {"Thornback Boar", "Mire Hag"}
        spells = srd_lookup.scan_corpus_spells(CORPUS_ROOT)
        assert {s["name"] for s in spells} == {"Ember Lash", "Whisperwind"}
        items = srd_lookup.scan_corpus_items(CORPUS_ROOT)
        assert {i["name"] for i in items} == {"Cloak of Quiet Steps", "Phosphor Dust"}

    @pytest.mark.asyncio
    async def test_fallback_when_db_misses(self, tmp_path):
        conn = await _content_conn(tmp_path)
        try:
            # DB has no Thornback Boar -> corpus fallback kicks in
            found = await srd_lookup.find_creature(conn, "Thornback Boar", corpus_root=CORPUS_ROOT)
            assert len(found) == 1
            assert found[0]["source"] == "corpus"
            assert found[0]["cr"] == 0.25
            assert found[0]["creature_type"] == "beast"

            spell = await srd_lookup.find_spell(conn, "ember lash", corpus_root=CORPUS_ROOT)
            assert spell and spell[0]["level"] == 2 and spell[0]["source"] == "corpus"

            item = await srd_lookup.find_item(conn, "phosphor dust", corpus_root=CORPUS_ROOT)
            assert item and item[0]["rarity"] == "rare" and item[0]["source"] == "corpus"
        finally:
            await conn.close()

    @pytest.mark.asyncio
    async def test_db_hit_skips_corpus(self, tmp_path):
        conn = await _content_conn(tmp_path)
        await _seed_lookup_db(conn)
        try:
            found = await srd_lookup.find_creature(conn, "Goblin", corpus_root=CORPUS_ROOT)
            assert found and found[0]["source"] == "db"
        finally:
            await conn.close()
