#!/usr/bin/env python3
"""Ingest one-page modules and World Info lorebooks into ``data/content.db`` (V3/M3).

Accepts any mix of:

* ``.md`` / ``.txt`` / ``.pdf`` — chunked (~450 tokens, ~60 overlap, stable
  boundaries for the phase-2 M6 indexer) into ``lore_packs`` + ``lore_chunks``.
* ``.json`` — SillyTavern/Marinara World Info lorebooks (``{"entries": {...}}``
  or a bare list) into ``lore_packs`` (pack_type ``lorebook``) + keyword
  metadata, imported via ``lorebook.import_world_info``.

``pack_id`` defaults to a content-derived id (modules) or the filename stem
(lorebooks); both are idempotent — re-ingesting replaces the previous pack.

Run from the repo root with the backend venv:

    cd backend && uv run python ../scripts/ingest_module.py ../content_packs/modules/sample_one_page_dungeon.md
    cd backend && uv run python ../scripts/ingest_module.py ../content_packs/modules/sample_lorebook.json --pack-id rookery-down
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

# Make `app` importable regardless of the caller's cwd (script lives in
# scripts/; the package root is backend/).
_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_ROOT = _REPO_ROOT / "backend"
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.content import lorebook, module_ingest  # noqa: E402
from app.db import database  # noqa: E402

logger = logging.getLogger("ingest_module")

SUPPORTED_SUFFIXES = {".md", ".txt", ".pdf", ".json"}


def _is_lorebook_json(data: object) -> bool:
    """SillyTavern shape: dict with ``entries``; Marinara shape: list of dicts."""
    if isinstance(data, dict):
        return isinstance(data.get("entries"), (dict, list))
    return isinstance(data, list) and all(isinstance(item, dict) for item in data)


async def ingest_file(conn, path: Path, *, pack_id: str | None) -> str:
    """Ingest one file; returns a one-line human summary."""
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError(f"unsupported file type {suffix!r} (use .md/.txt/.pdf/.json)")

    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if not _is_lorebook_json(data):
            raise ValueError(
                f"{path.name}: JSON is not a World Info lorebook "
                "(expected {\"entries\": ...} or a list of entries)"
            )
        resolved_pack_id = pack_id or path.stem
        count = await lorebook.import_world_info(
            conn, data, pack_id=resolved_pack_id, source_filename=path.name
        )
        return f"lorebook {path.name} → pack {resolved_pack_id!r}: {count} entries"

    report = await module_ingest.ingest_module_file(conn, path, pack_id=pack_id)
    return f"module {path.name} → pack {report.pack_id!r} {report.title!r}: {report.chunk_count} chunks"


async def run_ingest(paths: list[Path], *, pack_id: str | None) -> int:
    conn = await database.init_content_db()  # data/content.db (repo-root relative)
    exit_code = 0
    try:
        for path in paths:
            try:
                summary = await ingest_file(conn, path, pack_id=pack_id if len(paths) == 1 else None)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                logger.error("FAILED %s: %s", path, exc)
                exit_code = 1
                continue
            logger.info("%s", summary)
    finally:
        await conn.close()
    return exit_code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="+", type=Path, help="module/lorebook files to ingest")
    parser.add_argument(
        "--pack-id",
        default=None,
        help="explicit pack id (only honoured for a single file; otherwise derived)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    missing = [str(p) for p in args.files if not p.is_file()]
    if missing:
        parser.error(f"no such file(s): {', '.join(missing)}")

    return asyncio.run(run_ingest(args.files, pack_id=args.pack_id))


if __name__ == "__main__":
    raise SystemExit(main())
