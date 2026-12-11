/**
 * assetLoader tests — manifest resolution paths + procedural fallbacks
 * (plan §5A). Runs against the REAL public/assets/manifest.json plus
 * inline fixtures for edge cases (unknown ids, junk entries, defaults).
 */
import { describe, it, expect, vi } from "vitest";
import realManifest from "../../public/assets/manifest.json";
import {
  AssetLoader,
  EMPTY_MANIFEST,
  loadManifest,
  sanitizeManifest,
  fallbackTokenDataUri,
  type AssetManifest,
  type Fallback,
} from "./assetLoader";

const loader = new AssetLoader(realManifest as AssetManifest);

const okFetch = (body: unknown) =>
  vi.fn().mockResolvedValue({ ok: true, json: async () => body }) as unknown as typeof fetch;

describe("AssetLoader.create / loadManifest (tolerant loading)", () => {
  it("parses a well-formed manifest", async () => {
    const l = await AssetLoader.create({ fetchImpl: okFetch(realManifest) });
    expect(l.loadBackdrop("tavern", "calm").entry).not.toBeNull();
  });

  it("falls back to EMPTY_MANIFEST when fetch rejects (no throw)", async () => {
    const boom = vi.fn().mockRejectedValue(new Error("network down")) as unknown as typeof fetch;
    const m = await loadManifest("/assets/manifest.json", boom);
    expect(m).toEqual(EMPTY_MANIFEST);
    const l = new AssetLoader(m);
    expect(l.loadPortrait("portrait_fighter").src).toBeNull();
  });

  it("falls back to EMPTY_MANIFEST on HTTP error / bad JSON / wrong shape", async () => {
    const notOk = vi.fn().mockResolvedValue({ ok: false }) as unknown as typeof fetch;
    expect(await loadManifest("/x", notOk)).toEqual(EMPTY_MANIFEST);

    const badJson = vi.fn().mockResolvedValue({ ok: true, json: async () => { throw new Error("parse"); } }) as unknown as typeof fetch;
    expect(await loadManifest("/x", badJson)).toEqual(EMPTY_MANIFEST);

    const wrongShape = okFetch({ manifest_version: 1, backdrops: "nope", portraits: null });
    const m = await loadManifest("/x", wrongShape);
    expect(m.backdrops).toEqual({});
    expect(m.portraits).toEqual({});
  });

  it("sanitizeManifest drops entries without a usable file string", () => {
    const m = sanitizeManifest({
      manifest_version: 3,
      backdrops: { good: { file: "a.svg" }, junk: { biome: "x" }, arr: [1] },
      portraits: { p: { file: "p.svg", initials: "P" } },
      sprites: {},
      icons: {},
    });
    expect(m.manifest_version).toBe(3);
    expect(Object.keys(m.backdrops)).toEqual(["good"]);
    expect(m.portraits.p.initials).toBe("P");
  });
});

describe("loadBackdrop (biome×mood resolution, plan §5A)", () => {
  it("resolves scene-id keys (biome_scene_mood) against the real manifest", () => {
    const r = loader.loadBackdrop("dungeon", "tense");
    expect(r.id).toBe("dungeon_corridor_tense");
    expect(r.src).toBe("/assets/backdrops/dungeon_corridor_tense.svg");
    expect(r.entry?.biome).toBe("dungeon");
  });

  it("is case/whitespace tolerant", () => {
    const r = loader.loadBackdrop(" Dungeon ", "Tense");
    expect(r.id).toBe("dungeon_corridor_tense");
  });

  it("falls back to any backdrop of the same biome, deterministically", () => {
    // dungeon has _calm and _tense; unknown mood → lexicographically first.
    const r = loader.loadBackdrop("dungeon", "ominous");
    expect(r.id).toBe("dungeon_corridor_calm");
    expect(r.src).toBe("/assets/backdrops/dungeon_corridor_calm.svg");
  });

  it("never throws on unknown biome/mood — returns procedural fallback", () => {
    const r = loader.loadBackdrop("swamp", "calm");
    expect(r.entry).toBeNull();
    expect(r.src).toBeNull();
    expect(r.fallback.gradientCss).toMatch(/^linear-gradient\(160deg, hsl\(\d+ \d+% \d+%\)/);
    expect(r.fallback.motif).toBe("token");
    // deterministic: same input → same output
    expect(loader.loadBackdrop("swamp", "calm").fallback.gradientCss).toBe(r.fallback.gradientCss);
  });

  it("darkens/desaturates the fallback for ominous moods", () => {
    const tense = loader.loadBackdrop("dungeon", "tense").fallback;
    const calm = loader.loadBackdrop("dungeon", "calm").fallback;
    expect(tense.gradientCss).toContain("42%"); // ominous saturation
    expect(calm.gradientCss).toContain("36%");
    expect(tense.gradientCss).not.toBe(calm.gradientCss);
  });

  it("uses a 'default' key when present and nothing else matches", () => {
    const m = sanitizeManifest({
      backdrops: { default: { file: "d.svg", biome: "default", mood: "any" } },
      portraits: {}, sprites: {}, icons: {},
    });
    const r = new AssetLoader(m).loadBackdrop("alien", "weird");
    expect(r.id).toBe("default");
    expect(r.src).toBe("/assets/d.svg");
  });
});

describe("loadPortrait / loadSprite / loadIcon", () => {
  it("resolves known portraits with manifest metadata", () => {
    const r = loader.loadPortrait("portrait_fighter");
    expect(r.src).toBe("/assets/portraits/portrait_fighter.svg");
    expect(r.fallback.initials).toBe("F");
    expect(r.fallback.color).toBe("#b91c1c");
  });

  it("derives initials + color for unknown portrait ids (no throw)", () => {
    const r = loader.loadPortrait("portrait_druid");
    expect(r.entry).toBeNull();
    expect(r.src).toBeNull();
    expect(r.fallback.initials).toBe("D");
    expect(r.fallback.color).toMatch(/^hsl\(\d+ 55% 42%\)$/);
  });

  it("resolves sprite frame rects and kind-coded fallback colors", () => {
    const chest = loader.loadSprite("sprite_chest");
    expect(chest.src).toBe("/assets/sprites/sprite_chest.svg");
    expect(chest.frame).toEqual({ x: 0, y: 0, w: 64, h: 64 });
    expect(chest.fallback.color).toBe("hsl(215 15% 55%)"); // prop = stone

    const goblin = loader.loadSprite("sprite_goblin");
    expect(goblin.fallback.color).toMatch(/^hsl\(\d+ 60% 45%\)$/); // creature/hero coded
  });

  it("returns null frame + fallback for unknown sprites", () => {
    const r = loader.loadSprite("sprite_undefined_thing");
    expect(r.src).toBeNull();
    expect(r.frame).toBeNull();
    expect(r.fallback.gradientCss).toContain("linear-gradient");
  });

  it("resolves icons and degrades unknown ones", () => {
    expect(loader.loadIcon("icon_sword").src).toBe("/assets/icons/icon_sword.svg");
    const missing = loader.loadIcon("icon_laser_gun");
    expect(missing.src).toBeNull();
    expect(missing.fallback.initials).toBeUndefined();
  });
});

describe("urlFor / fallbackTokenDataUri", () => {
  it("joins baseUrl and file paths predictably", () => {
    expect(loader.urlFor("backdrops/tavern_calm.svg")).toBe("/assets/backdrops/tavern_calm.svg");
    const cdn = new AssetLoader(realManifest as AssetManifest, { baseUrl: "https://cdn.example/art" });
    expect(cdn.urlFor("/backdrops/tavern_calm.svg")).toBe("https://cdn.example/art/backdrops/tavern_calm.svg");
  });

  it("builds a valid data-URI SVG token with initials", () => {
    const fb: Fallback = {
      gradientCss: "linear-gradient(160deg, hsl(1 2% 3%) 0%, hsl(2 2% 3%) 100%)",
      colors: ["hsl(1 2% 3%)", "hsl(2 2% 3%)"],
      motif: "corridor",
      initials: "G",
    };
    const uri = fallbackTokenDataUri(fb);
    expect(uri.startsWith("data:image/svg+xml,")).toBe(true);
    const svg = decodeURIComponent(uri.slice("data:image/svg+xml,".length));
    expect(svg).toContain("<svg");
    expect(svg).toContain(">G</text>");
    expect(svg).toContain('viewBox="0 0 64 64"');
  });

  it("strips markup characters from initials (no injection via fallback token)", () => {
    const fb: Fallback = { gradientCss: "", colors: ["#000", "#111"], motif: "token", initials: "<b>x</b>" };
    const svg = decodeURIComponent(fallbackTokenDataUri(fb).slice("data:image/svg+xml,".length));
    expect(svg).not.toContain("<b>");
    expect(svg).toContain(">bx/b</text>");
  });
});