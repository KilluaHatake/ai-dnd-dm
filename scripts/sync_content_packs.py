#!/usr/bin/env python3
"""Sync reusable reference content into ``data/content.db`` (V3/M3, plan §7).

Two independent steps, each skippable and each failing independently:

1. **SRD sync** — Open5e v2 (``document__key__in=srd-2014``, the SRD 5.1 OGL
   document): creatures + spells + magic items → ``srd_creatures`` /
   ``srd_spells`` / ``srd_items``. Network at sync time only; idempotent
   upserts, per-page commits (resumable), rate-limited, retry+backoff.
2. **Datasworn oracles** — fetch the compiled Ironsworn Classic + Delve
   collections (CC-BY 4.0) into ``content_packs/oracles/datasworn/`` and load
   every rollable table into ``oracle_tables``. **Graceful**: a failed fetch
   only warns — the gate and gameplay never depend on it (offline fixtures
   cover the loader/roller paths in tests).

Run from the repo root with the backend venv (no live network needed when
both steps are skipped):

    cd backend && uv run python ../scripts/sync_content_packs.py
    cd backend && uv run python ../scripts/sync_content_packs.py --skip-srd
    cd backend && uv run python ../scripts/sync_content_packs.py --skip-oracles

Exit code is 0 when every *requested* step succeeded, 1 otherwise.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

# Make `app` importable regardless of the caller's cwd (script lives in
# scripts/; the package root is backend/).
_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_ROOT = _REPO_ROOT / "backend"
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.content import oracles, srd_sync  # noqa: E402
from app.db import database  # noqa: E402

DATASWORNS_DIR = _REPO_ROOT / "content_packs" / "oracles" / "datasworn"

logger = logging.getLogger("sync_content_packs")


async def run_sync(*, skip_srd: bool, skip_oracles: bool, rate_limit: float) -> int:
    """Run the requested steps; returns a process exit code."""
    failures: list[str] = []
    conn = await database.init_content_db()  # data/content.db (repo-root relative)
    try:
        if not skip_srd:
            logger.info("SRD sync: Open5e v2 (srd-2014) → srd_creatures/srd_spells/srd_items")
            try:
                report = await srd_sync.sync_srd(
                    conn, options=srd_sync.SyncOptions(rate_limit_seconds=rate_limit)
                )
                logger.info(
                    "SRD sync done: %d creatures, %d spells, %d items",
                    report.creatures,
                    report.spells,
                    report.items,
                )
            except srd_sync.Open5eSyncError as exc:
                logger.error("SRD sync FAILED (content.db left as-is): %s", exc)
                failures.append("srd")

        if not skip_oracles:
            logger.info("Datasworn: fetching compiled collections → %s", DATASWORNS_DIR)
            fetch_report = await oracles.fetch_datasworn_packs(DATASWORNS_DIR)
            for warning in fetch_report.warnings:
                logger.warning("%s", warning)
            tables = oracles.load_oracle_tables_from_dir(DATASWORNS_DIR)
            stored = await oracles.store_oracle_tables(conn, tables)
            logger.info(
                "Oracle load: %d collection(s) fetched, %d table(s) stored",
                len(fetch_report.fetched),
                stored,
            )
            if not fetch_report.fetched and not tables:
                # Graceful by contract, but surface it loudly in the summary.
                logger.warning(
                    "No Datasworn data available (fetch failed and no cached "
                    "collections on disk) — oracle_tables left as-is."
                )

        # Summary of what content.db holds now.
        for table in ("srd_creatures", "srd_spells", "srd_items", "oracle_tables", "lore_packs"):
            cur = await conn.execute(f"SELECT COUNT(*) AS n FROM {table}")
            row = await cur.fetchone()
            logger.info("content.db %-14s %6d rows", table, row["n"])
    finally:
        await conn.close()

    if failures:
        logger.error("Sync finished WITH ERRORS: %s", ", ".join(failures))
        return 1
    logger.info("Sync finished OK.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--skip-srd", action="store_true", help="skip the Open5e SRD sync step")
    parser.add_argument("--skip-oracles", action="store_true", help="skip the Datasworn fetch+load step")
    parser.add_argument(
        "--rate-limit",
        type=float,
        default=0.5,
        metavar="SECONDS",
        help="delay between Open5e page requests (default: 0.5)",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    return asyncio.run(run_sync(skip_srd=args.skip_srd, skip_oracles=args.skip_oracles, rate_limit=args.rate_limit))


if __name__ == "__main__":
    raise SystemExit(main())
