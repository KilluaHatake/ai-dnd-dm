/**
 * Manifest-driven asset resolution with graceful procedural fallback (plan §5A).
 *
 * Everything visual resolves through `public/assets/manifest.json` (schema:
 * `public/assets/README.md`), so swapping placeholder SVGs for ComfyUI backdrops,
 * LPC sheets or game-icons.net glyphs needs zero code changes. If a manifest
 * entry — or the manifest itself — is missing, every resolver returns a
 * deterministic procedural fallback (CSS gradient + color-coded token) instead
 * of throwing: the app works out of the box (REVIEW §2c Q5).
 *
 * v1 is text-first DOM rendering; nothing here touches PixiJS (phase 2).
 */

// ---------------------------------------------------------------------------
// Manifest shapes (mirror of public/assets/manifest.json — schema v1)
// ---------------------------------------------------------------------------

export interface FrameRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface BackdropEntry {
  file: string;
  biome: string;
  mood: string;
  width?: number;
  height?: number;
  placeholder?: boolean;
}

export interface PortraitEntry {
  file: string;
  initials?: string;
  color?: string;
  label?: string;
  placeholder?: boolean;
}

export type SpriteKind = "hero" | "creature" | "prop";

export interface SpriteEntry {
  file: string;
  kind?: SpriteKind;
  /** null for single-image placeholders; a sheet path once LPC/0x72 art lands. */
  sheet?: string | null;
  /** frame rect within `sheet` (whole image for placeholders). */
  frame?: FrameRect | null;
  placeholder?: boolean;
}

export interface IconEntry {
  file: string;
  placeholder?: boolean;
}

export interface AssetManifest {
  manifest_version: number;
  backdrops: Record<string, BackdropEntry>;
  portraits: Record<string, PortraitEntry>;
  sprites: Record<string, SpriteEntry>;
  icons: Record<string, IconEntry>;
}

export const EMPTY_MANIFEST: AssetManifest = {
  manifest_version: 1,
  backdrops: {},
  portraits: {},
  sprites: {},
  icons: {},
};

// ---------------------------------------------------------------------------
// Fallback descriptors
// ---------------------------------------------------------------------------

export type FallbackMotif = "corridor" | "tavern" | "ruins" | "token";

export interface Fallback {
  /** CSS `linear-gradient(...)` — drop into a style/background. */
  gradientCss: string;
  /** [top, bottom] hsl stops the gradient uses. */
  colors: [string, string];
  motif: FallbackMotif;
  /** 1–2 char initials (portraits / speaker tokens). */
  initials?: string;
  /** solid accent color (tokens, rings, glyph strokes). */
  color?: string;
}

export interface ResolvedAsset<E> {
  /** manifest key that matched (requested key when nothing matched). */
  id: string;
  /** manifest entry, or null when absent — callers must not assume one. */
  entry: E | null;
  /** resolvable URL when `entry` exists, else null (use `fallback`). */
  src: string | null;
  fallback: Fallback;
}

export type ResolvedBackdrop = ResolvedAsset<BackdropEntry>;
export type ResolvedPortrait = ResolvedAsset<PortraitEntry>;
export type ResolvedIcon = ResolvedAsset<IconEntry>;

/** Sprite resolution additionally exposes the sheet frame rect (phase-2 sheets). */
export interface ResolvedSprite extends ResolvedAsset<SpriteEntry> {
  frame: FrameRect | null;
}

// ---------------------------------------------------------------------------
// Deterministic color derivation (color-coded fallbacks, plan §5A)
// ---------------------------------------------------------------------------

const BIOME_HUES: Record<string, number> = {
  dungeon: 222,
  crypt: 250,
  cave: 205,
  tavern: 28,
  city: 215,
  ruins: 262,
  forest: 140,
  desert: 42,
  coast: 190,
  mountain: 250,
  swamp: 95,
};

const OMEN_MOODS = new Set(["tense", "boss", "ominous", "danger"]);

/** djb2 → 0..359. Stable across reloads; not cryptographic (it is art). */
function hashHue(s: string): number {
  let h = 5381;
  for (let i = 0; i < s.length; i += 1) h = ((h << 5) + h + s.charCodeAt(i)) | 0;
  return Math.abs(h) % 360;
}

function biomeHue(biome: string): number {
  const key = biome.trim().toLowerCase();
  return BIOME_HUES[key] ?? hashHue(key || "unknown");
}

function gradientColors(hue: number, ominous: boolean): [string, string] {
  const light = ominous ? 10 : 18;
  const sat = ominous ? 42 : 36;
  return [
    `hsl(${hue} ${sat}% ${light + 8}%)`,
    `hsl(${(hue + 18) % 360} ${sat - 6}% ${light}%)`,
  ];
}

function gradientCss(colors: [string, string]): string {
  return `linear-gradient(160deg, ${colors[0]} 0%, ${colors[1]} 100%)`;
}

function motifForBiome(biome: string): FallbackMotif {
  const key = biome.trim().toLowerCase();
  if (key === "dungeon" || key === "crypt" || key === "cave") return "corridor";
  if (key === "tavern" || key === "city") return "tavern";
  if (key === "ruins" || key === "desert" || key === "mountain") return "ruins";
  return "token";
}

function deriveInitials(id: string): string {
  const slug = id.replace(/^portrait_/, "");
  const letter = slug.trim().charAt(0).toUpperCase();
  return letter || "?";
}

// ---------------------------------------------------------------------------
// Manifest loading (never throws — plan §5A "works out of the box")
// ---------------------------------------------------------------------------

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function hasFileStr(v: unknown): v is { file: string } {
  return isRecord(v) && typeof v.file === "string" && v.file.length > 0;
}

/** Tolerant shape-check: keeps well-formed entries, drops junk, never throws. */
export function sanitizeManifest(raw: unknown): AssetManifest {
  if (!isRecord(raw)) return { ...EMPTY_MANIFEST, backdrops: {}, portraits: {}, sprites: {}, icons: {} };
  const pick = (src: unknown): Record<string, Record<string, unknown>> => {
    const out: Record<string, Record<string, unknown>> = {};
    if (isRecord(src)) {
      for (const [k, v] of Object.entries(src)) {
        if (hasFileStr(v)) out[k] = v as Record<string, unknown>;
      }
    }
    return out;
  };
  const version = typeof raw.manifest_version === "number" ? raw.manifest_version : 1;
  return {
    manifest_version: version,
    backdrops: pick(raw.backdrops) as unknown as Record<string, BackdropEntry>,
    portraits: pick(raw.portraits) as unknown as Record<string, PortraitEntry>,
    sprites: pick(raw.sprites) as unknown as Record<string, SpriteEntry>,
    icons: pick(raw.icons) as unknown as Record<string, IconEntry>,
  };
}

/**
 * Fetch + parse the manifest. Any failure (network, 404, bad JSON, wrong
 * shape) resolves to a sanitized manifest — typically EMPTY — so callers can
 * always proceed with procedural fallbacks.
 */
export async function loadManifest(
  manifestUrl = "/assets/manifest.json",
  fetchImpl: typeof fetch = globalThis.fetch,
): Promise<AssetManifest> {
  try {
    const res = await fetchImpl(manifestUrl, { headers: { accept: "application/json" } });
    if (!res.ok) return sanitizeManifest(null);
    const raw: unknown = await res.json();
    return sanitizeManifest(raw);
  } catch {
    return sanitizeManifest(null);
  }
}

// ---------------------------------------------------------------------------
// Procedural fallback token (data-URI SVG for <img> slots)
// ---------------------------------------------------------------------------

const MOTIF_GEOMETRY: Record<FallbackMotif, string> = {
  corridor:
    '<path d="M8,56 L8,20 L32,8 L56,20 L56,56" fill="none" stroke="#f1e5c9" stroke-width="3" opacity="0.7"/><path d="M20,56 L20,30 L32,22 L44,30 L44,56" fill="none" stroke="#f1e5c9" stroke-width="2.5" opacity="0.5"/>',
  tavern:
    '<circle cx="32" cy="30" r="12" fill="#fbbf24" opacity="0.55"/><rect x="14" y="46" width="36" height="5" rx="2" fill="#f1e5c9" opacity="0.6"/>',
  ruins:
    '<rect x="14" y="18" width="8" height="34" fill="#f1e5c9" opacity="0.55"/><rect x="42" y="24" width="8" height="28" fill="#f1e5c9" opacity="0.45"/><rect x="10" y="52" width="44" height="4" rx="2" fill="#f1e5c9" opacity="0.6"/>',
  token:
    '<path d="M32,14 L50,32 L32,50 L14,32 Z" fill="none" stroke="#f1e5c9" stroke-width="3" opacity="0.7"/>',
};

/**
 * Build a tiny original SVG token as a data URI: gradient background + motif
 * geometry and/or initials. Used wherever an <img> needs a src but the real
 * file is absent (graceful fallback, plan §5A).
 */
export function fallbackTokenDataUri(fallback: Fallback, size = 64): string {
  const [c1, c2] = fallback.colors;
  const motif = MOTIF_GEOMETRY[fallback.motif] ?? MOTIF_GEOMETRY.token;
  const initials =
    fallback.initials && fallback.initials.length > 0
      ? `<text x="32" y="42" font-family="system-ui, sans-serif" font-size="26" font-weight="700" fill="#f8fafc" text-anchor="middle">${fallback.initials.replace(/[<>&]/g, "")}</text>`
      : "";
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="${size}" height="${size}">` +
    `<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">` +
    `<stop offset="0%" stop-color="${c1}"/><stop offset="100%" stop-color="${c2}"/>` +
    `</linearGradient></defs>` +
    `<rect width="64" height="64" rx="12" fill="url(#g)"/>` +
    motif +
    initials +
    `</svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

// ---------------------------------------------------------------------------
// Loader
// ---------------------------------------------------------------------------

function joinUrl(baseUrl: string, file: string): string {
  const base = baseUrl.endsWith("/") ? baseUrl : `${baseUrl}/`;
  return `${base}${file.replace(/^\//, "")}`;
}

export interface AssetLoaderOptions {
  /** prefix for entry `file` paths (default "/assets/", matches public/assets). */
  baseUrl?: string;
}

export class AssetLoader {
  private readonly manifest: AssetManifest;
  private readonly baseUrl: string;

  constructor(manifest: AssetManifest, options: AssetLoaderOptions = {}) {
    this.manifest = manifest;
    this.baseUrl = options.baseUrl ?? "/assets/";
  }

  /** Fetch the manifest (tolerant) and return a ready loader. */
  static async create(
    options: AssetLoaderOptions & { manifestUrl?: string; fetchImpl?: typeof fetch } = {},
  ): Promise<AssetLoader> {
    const manifest = await loadManifest(options.manifestUrl ?? "/assets/manifest.json", options.fetchImpl ?? globalThis.fetch);
    return new AssetLoader(manifest, options);
  }

  /** Absolute-ish URL for a manifest-relative file path. */
  urlFor(file: string): string {
    return joinUrl(this.baseUrl, file);
  }

  private resolveEntry<K extends "backdrops" | "portraits" | "sprites" | "icons">(
    category: K,
    id: string,
  ): AssetManifest[K][string] | null {
    const map = this.manifest[category] as Record<string, unknown> | undefined;
    if (!map || typeof map !== "object") return null;
    const entry = map[id];
    return hasFileStr(entry) ? (entry as AssetManifest[K][string]) : null;
  }

  private srcFor(entry: { file: string } | null): string | null {
    return entry ? this.urlFor(entry.file) : null;
  }

  /**
   * Backdrop for a location's biome×mood (plan §5A). Manifest keys are scene
   * ids, which may be `{biome}_{mood}` (tavern_calm) or `{biome}_{scene}_{mood}`
   * (dungeon_corridor_tense). Resolution order: exact `{biome}_{mood}` →
   * scene keys `{biome}_*_{mood}` (lexicographically first) → any `{biome}_*`
   * (lexicographically first) → `default` → procedural fallback. Never throws.
   */
  loadBackdrop(biome: string, mood: string): ResolvedBackdrop {
    const b = (biome ?? "").trim().toLowerCase();
    const m = (mood ?? "").trim().toLowerCase();
    const key = `${b}_${m}`;
    const map = this.manifest.backdrops ?? {};
    let matchedKey: string | null = null;
    let entry: BackdropEntry | null = null;
    if (map[key] && hasFileStr(map[key])) {
      matchedKey = key;
      entry = map[key] as BackdropEntry;
    } else {
      const candidates = Object.keys(map)
        .filter((k) => k.startsWith(`${b}_`) && hasFileStr(map[k]))
        .sort();
      const sceneMatch = candidates.find((k) => k.endsWith(`_${m}`));
      if (sceneMatch) {
        matchedKey = sceneMatch;
        entry = map[sceneMatch] as BackdropEntry;
      } else if (candidates.length > 0) {
        matchedKey = candidates[0];
        entry = map[matchedKey] as BackdropEntry;
      } else if (map["default"] && hasFileStr(map["default"])) {
        matchedKey = "default";
        entry = map["default"] as BackdropEntry;
      }
    }
    const colors = gradientColors(biomeHue(b || key), OMEN_MOODS.has(m));
    return {
      id: matchedKey ?? key,
      entry,
      src: this.srcFor(entry),
      fallback: { gradientCss: gradientCss(colors), colors, motif: motifForBiome(b || key) },
    };
  }

  /** Portrait for a hero class / NPC archetype id (e.g. "portrait_fighter"). */
  loadPortrait(id: string): ResolvedPortrait {
    const entry = this.resolveEntry("portraits", id);
    const colors = gradientColors(hashHue(id), false);
    return {
      id,
      entry,
      src: this.srcFor(entry),
      fallback: {
        gradientCss: gradientCss(colors),
        colors,
        motif: "token",
        initials: entry?.initials ?? deriveInitials(id),
        color: entry?.color ?? `hsl(${hashHue(id)} 55% 42%)`,
      },
    };
  }

  /** Grid sprite token (hero class, creature slug, chest/door/torch prop). */
  loadSprite(id: string): ResolvedSprite {
    const entry = this.resolveEntry("sprites", id);
    const kind = entry?.kind ?? "hero";
    const hue = kind === "prop" ? 215 : hashHue(id);
    const colors = gradientColors(hue, kind === "creature");
    return {
      id,
      entry,
      src: this.srcFor(entry),
      frame: entry?.frame ?? null,
      fallback: {
        gradientCss: gradientCss(colors),
        colors,
        motif: "token",
        color: kind === "prop" ? "hsl(215 15% 55%)" : `hsl(${hue} 60% 45%)`,
      },
    };
  }

  /** Action/UI icon (sword, shield, potion, footprints, ...). */
  loadIcon(id: string): ResolvedIcon {
    const entry = this.resolveEntry("icons", id);
    const colors = gradientColors(hashHue(id), false);
    return {
      id,
      entry,
      src: this.srcFor(entry),
      fallback: {
        gradientCss: gradientCss(colors),
        colors,
        motif: "token",
        color: `hsl(${hashHue(id)} 45% 55%)`,
      },
    };
  }
}