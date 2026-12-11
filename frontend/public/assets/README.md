# Visual asset pack — schema & conventions (plan §5A)

All artwork in this directory is resolved through `manifest.json` so that swapping
placeholder SVGs for ComfyUI backdrops, LPC sprite sheets or game-icons.net glyphs
requires **zero code changes** (assetLoader reads the manifest at runtime).

## Directory layout

```text
assets/
├── manifest.json      # single resolution point (this README documents its schema)
├── ATTRIBUTIONS.md    # licensing: current originals + reserved lines for future swaps
├── README.md          # this file
├── backdrops/         # 16:9 scene backgrounds  (placeholder SVGs; future: ComfyUI .webp)
├── portraits/         # 1:1 hero/NPC portraits  (placeholder SVGs; future: ComfyUI .webp)
├── sprites/           # 64×64 grid tokens       (placeholder SVGs; future: 0x72/LPC sheets)
└── icons/             # 64×64 action/UI glyphs  (placeholder SVGs; future: game-icons.net)
```

## manifest.json schema

Top level:

| key | type | meaning |
|-----|------|---------|
| `manifest_version` | int | bump when the schema changes (currently 1) |
| `conventions` | object | documentation-only hints (viewBox ids, id scheme) — ignored by the loader |
| `backdrops` | map id → BackdropEntry | scene backgrounds keyed `{biome}_{mood}` |
| `portraits` | map id → PortraitEntry | hero classes + NPC archetypes, keyed `portrait_{slug}` |
| `sprites` | map id → SpriteEntry | hero classes, creature slugs, props, keyed `sprite_{slug}` |
| `icons` | map id → IconEntry | action/UI glyphs, keyed `icon_{slug}` |

**BackdropEntry** — `file` (string, path relative to this directory), `biome` (string,
e.g. `dungeon`), `mood` (string, e.g. `tense`), `width`/`height` (int, placeholder
1600×900 = 16:9), `placeholder` (bool). Resolution order used by the loader:
exact `{biome}_{mood}` → scene keys `{biome}_*_{mood}` (lexicographically first,
e.g. `dungeon_corridor_tense`) → any `{biome}_*` (lexicographically first) →
`default` key → procedural fallback. Never throws on a miss.

**PortraitEntry** — `file`, `initials` (1–2 chars used by the procedural fallback and
speaker popups), `color` (hex, class/archetype accent), `label` (display name),
`placeholder`.

**SpriteEntry** — `file`, `kind` (`hero` | `creature` | `prop`), `sheet` (`null` for a
single-image placeholder; a future LPC/0x72 entry sets the PNG sheet path), `frame`
({x, y, w, h} rect **within the sheet** — for placeholders the whole 64×64 image),
`placeholder`.

**IconEntry** — `file`, `placeholder`.

Every entry may also carry unknown extra keys; the loader ignores them (forward-compat).

## Drawing conventions (placeholder set)

- **viewBox**: backdrops `0 0 1600 900`; everything else `0 0 64 64`.
- **Palette** (shared tokens — keep new art consistent):
  ink `#0b1020` `#131a2e` `#1e293b` · stone `#334155` `#475569` `#64748b` `#94a3b8` ·
  parchment `#f1e5c9` · gold `#eab308` / deep `#a16207` · ember `#f97316` / flame
  `#fbbf24` / hearth `#ea580c` · blood `#b91c1c` `#dc2626` · arcane `#7c3aed` ·
  nature `#15803d` `#16a34a`.
- **Biome gradient families**: dungeon = cold slate (#1e293b→#0b1020); tavern = warm
  amber (#3f2410→#1c0f06) with hearth glow; ruins = indigo/teal (#312e81→#0f172a).
  Moods shift lightness/saturation: `tense`/`boss` darker + ominous accent,
  `calm` softer/warmer.
- **Portraits** are initial-based avatars: rounded square in the class color + large
  light initial; NPCs use the same template with archetype colors.
- **Sprites** are color-coded geometric tokens on transparent background (ring + head +
  torso for heroes; species shapes for creatures; simple silhouettes for props).
- **Icons** are 4px stroke glyphs in parchment `#f1e5c9`, round caps/joins, with at most
  one accent fill (e.g. potion liquid, heart).
- No external references: no `<image href>`, no web fonts (system sans-serif only), no
  scripts, no filters beyond simple gradients.

## Swapping in real art later

1. Drop the real file next to the placeholder (e.g. `backdrops/tavern_calm.webp`).
2. Point the manifest entry's `file` at it and set `placeholder: false` (optionally fix
   `width`/`height`, and for sprites set `sheet` + real `frame` rects).
3. No code change: `assetLoader` resolves through the manifest; anything still missing
   falls back to procedural gradients/tokens (plan §5A).

Record every swapped file's license in **ATTRIBUTIONS.md** (Q6).
