"""Adventure-module ingestion: .md/.txt/.pdf → ``lore_chunks`` (plan §7).

Chunks are ~450 tokens with ~60 tokens of overlap between consecutive
chunks, sized by a deliberately cheap ``len//4`` token heuristic (v1 ships
no tokenizer dependency; phase-2 M6 RAG will swap in real token counts and
embeddings — the chunk *boundaries* stay stable because the heuristic is
pure and deterministic).

**Embeddings are a phase-2 concern.** ``content_schema.lore_chunks.embedding``
is ``BLOB NOT NULL`` and the schema is frozen for v1, so this module inserts
empty-BLOB placeholders (``b""``) and flags the row for the M6 indexer to
fill. No fastembed/RAG runs in v1 (REVIEW §4bis Q8).

Ingestion is idempotent: the default ``pack_id`` is a content hash, so
re-ingesting an unchanged file replaces the same pack (no duplicates).
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

logger = logging.getLogger(__name__)

#: plan §7 chunk sizing (~450 tokens, ~60 overlap).
DEFAULT_TARGET_TOKENS = 450
DEFAULT_OVERLAP_TOKENS = 60

#: v1 token heuristic: ~4 characters per token (no tokenizer in v1 deps).
CHARS_PER_TOKEN = 4

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class Chunk:
    """One ingest chunk: section heading context + text + position."""

    section_heading: str
    text: str
    index: int


@dataclass(frozen=True)
class IngestReport:
    pack_id: str
    title: str
    chunk_count: int


def estimate_tokens(text: str) -> int:
    """Cheap v1 token estimate (~4 chars/token). Never zero for non-empty text."""
    if not text:
        return 0
    return max(1, len(text) // CHARS_PER_TOKEN)


def tail_of(text: str, n_tokens: int) -> str:
    """Trailing ``n_tokens``-worth of ``text``, snapped to a word boundary.

    Used to build the overlap head of the next chunk. Returns the whole text
    when it already fits; ``""`` when a partial word would be required.
    """
    if n_tokens <= 0 or not text:
        return ""
    budget = n_tokens * CHARS_PER_TOKEN
    if len(text) <= budget:
        return text
    cut = text[-budget:]
    space = cut.find(" ")
    return cut[space + 1 :] if space != -1 else ""


def _hard_split(text: str, target_tokens: int) -> list[str]:
    """Split an oversized run of text into ≤target-token word-aligned pieces."""
    size = max(1, target_tokens) * CHARS_PER_TOKEN
    pieces: list[str] = []
    while len(text) > size:
        cut = text[:size]
        space = cut.rfind(" ")
        end = space if space > 0 else size
        pieces.append(text[:end])
        text = text[end:].lstrip()
    if text:
        pieces.append(text)
    return pieces


def _blocks_with_headings(text: str) -> list[tuple[str, str]]:
    """Group non-empty lines into (section_heading, paragraph) blocks.

    Markdown headings set the section context; blank lines end a block.
    Heading lines themselves are metadata (kept in ``section_heading``),
    not chunk content.
    """
    blocks: list[tuple[str, str]] = []
    heading = ""
    buffer: list[str] = []

    def flush() -> None:
        if buffer:
            blocks.append((heading, "\n".join(buffer).strip()))
            buffer.clear()

    for line in text.splitlines():
        match = _HEADING_RE.match(line)
        if match:
            flush()
            heading = match.group(2).strip()
        elif line.strip():
            buffer.append(line)
        else:
            flush()
    flush()
    return blocks


def _units(text: str, target_tokens: int) -> list[tuple[str, str]]:
    """Break text into packable units, each ≤target tokens when possible.

    A block that fits stays whole; oversized blocks are sentence-split;
    oversized sentences are hard-split. Each unit carries the heading active
    at its start.
    """
    units: list[tuple[str, str]] = []
    for heading, block in _blocks_with_headings(text):
        block = block.strip()
        if not block:
            continue
        if estimate_tokens(block) <= target_tokens:
            units.append((block, heading))
            continue
        for sentence in _SENTENCE_SPLIT_RE.split(block):
            sentence = sentence.strip()
            if not sentence:
                continue
            if estimate_tokens(sentence) <= target_tokens:
                units.append((sentence, heading))
            else:
                for piece in _hard_split(sentence, target_tokens):
                    if piece.strip():
                        units.append((piece.strip(), heading))
    return units


def chunk_text(
    text: str,
    *,
    target_tokens: int = DEFAULT_TARGET_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[Chunk]:
    """Deterministic greedy chunker (~``target_tokens`` per chunk, overlap head).

    Chunk i>0 begins with the trailing ``overlap_tokens`` of chunk i-1 when
    that tail fits alongside the first new unit (best-effort: dropped when it
    would breach the size budget). Every chunk is ≤ ``target_tokens`` by
    construction (units are pre-split; the packer never overfills).
    """
    units = _units(text, target_tokens)
    if not units:
        return []

    chunks: list[Chunk] = []
    cur_units: list[str] = []
    cur_tokens = 0
    cur_heading = ""

    def flush() -> None:
        nonlocal cur_units, cur_tokens
        if cur_units:
            chunks.append(Chunk(cur_heading, "\n\n".join(cur_units), len(chunks)))
            cur_units = []
            cur_tokens = 0

    for unit_text, unit_heading in units:
        unit_tokens = estimate_tokens(unit_text)
        if cur_units and cur_tokens + unit_tokens > target_tokens:
            prev_text = "\n\n".join(cur_units)
            flush()
            cur_heading = unit_heading or cur_heading
            tail = tail_of(prev_text, overlap_tokens)
            if tail and estimate_tokens(tail) + unit_tokens <= target_tokens:
                cur_units = [tail]
                cur_tokens = estimate_tokens(tail)
            elif tail:
                logger.debug("overlap dropped at chunk %d (would breach size budget)", len(chunks))
        if not cur_units:
            cur_heading = unit_heading or cur_heading
        cur_units.append(unit_text)
        cur_tokens += unit_tokens
    flush()
    return chunks


def read_source_text(path: str | Path) -> str:
    """Read ingestible source text: .pdf via pypdf (lazy import), else UTF-8."""
    path = Path(path)
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader  # lazy: md/txt paths never need pypdf

        reader = PdfReader(str(path))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)
    return path.read_text(encoding="utf-8", errors="replace")


def chunk_file(
    path: str | Path,
    *,
    target_tokens: int = DEFAULT_TARGET_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[Chunk]:
    """Chunk a .md/.txt/.pdf module file (see :func:`chunk_text`)."""
    return chunk_text(read_source_text(path), target_tokens=target_tokens, overlap_tokens=overlap_tokens)


def default_pack_id(data: bytes) -> str:
    """Content-hash pack id — makes re-ingestion idempotent."""
    return "pack_" + hashlib.sha1(data).hexdigest()[:16]


async def ingest_module_file(
    conn: aiosqlite.Connection,
    path: str | Path,
    *,
    pack_id: str | None = None,
    title: str | None = None,
    pack_type: str = "adventure_module",
    summary: str | None = None,
) -> IngestReport:
    """Chunk + store one module file into ``lore_packs``/``lore_chunks``.

    Replaces any previous chunks for the same ``pack_id`` (idempotent
    re-ingest). ``embedding`` columns get empty-BLOB placeholders — the
    phase-2 M6 indexer owns real vectors (schema is frozen for v1).
    """
    path = Path(path)
    data = path.read_bytes()
    pack_id = pack_id or default_pack_id(data)
    chunks = chunk_file(path)
    book_title = title or path.stem.replace("_", " ").strip() or pack_id
    if summary is None:
        summary = " ".join(read_source_text(path).split())[:240]

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    await conn.execute("BEGIN")
    try:
        await conn.execute(
            "INSERT OR REPLACE INTO lore_packs "
            "(id, title, source_filename, pack_type, summary, chunk_count, ingested_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (pack_id, book_title, path.name, pack_type, summary, len(chunks), now),
        )
        await conn.execute("DELETE FROM lore_chunks WHERE lore_pack_id = ?", (pack_id,))
        for chunk in chunks:
            await conn.execute(
                # embedding: phase-2 placeholder (M6 RAG). See module docstring.
                "INSERT INTO lore_chunks "
                "(lore_pack_id, section_heading, chunk_index, content, embedding) "
                "VALUES (?, ?, ?, ?, ?)",
                (pack_id, chunk.section_heading, chunk.index, chunk.text, b""),
            )
        await conn.execute("COMMIT")
    except Exception:
        await conn.execute("ROLLBACK")
        raise
    logger.info("Ingested module %r: %d chunks (pack %s)", book_title, len(chunks), pack_id)
    return IngestReport(pack_id=pack_id, title=book_title, chunk_count=len(chunks))
