# ATTRIBUTIONS — visual asset pack

## Current state (v1 / M8-lite)

**All files under `frontend/public/assets/` are project-original placeholders** authored
for this repository (simple hand-written SVGs: gradients, geometric silhouettes,
initial-based avatars). They carry no third-party license obligations. This satisfies
REVIEW.md §2c Q5 (placeholder SVG set, no external downloads, no image generation).

## Reserved license lines (fill in when real art swaps in — Q6)

When placeholder files are replaced, add a line per asset (or per source pack) here.
Planned sources and their licenses:

| Source | Used for | License | Status |
|--------|----------|---------|--------|
| LPC / Kenney LPC base + item sheet | hero & creature sprite sheets (`sprites/`) | CC-BY-SA 3.0 **and** GPL-3.0 (dual; attribute both communities) | not yet swapped |
| game-icons.net | action/UI icons (`icons/`) | CC-BY 3.0 (attribute author + link per icon) | not yet swapped |
| 0x72 DungeonTileset II | tileset/prop frames (`sprites/`, grid floors) | CC0 (public domain — attribution optional, listed for completeness) | not yet swapped |
| ComfyUI (user-owned local generation) | backdrops (`backdrops/`), portraits (`portraits/`) | user-owned output; record prompt/source pack per file | not yet swapped |

Rules:
- One row per swapped file (or per sheet/pack with a file list), including author and
  source URL where the license requires it.
- CC-BY requires attribution *in the app or docs* — this file plus a comment in the
  manifest entry satisfies it for the current build.
- Never commit assets whose license is unclear; the procedural fallback in
  `src/visual/assetLoader.ts` means the game works with placeholders indefinitely.
