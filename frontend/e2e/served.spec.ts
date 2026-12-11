/**
 * V8 (M8-lite) SERVED-STACK gate — the automated 2-client LAN proof.
 *
 * Unlike integration.spec.ts (dev stack: uvicorn behind the vite preview
 * proxy), this runs against the SERVE-AND-PLAY stack exactly as phones get
 * it: ONE origin — FastAPI serving the BUILT frontend (StaticFiles + SPA
 * fallback) + REST + WS, bound 0.0.0.0 (e2e/served-stack.py +
 * playwright.served.config.ts). FakeLLM stands in for strata (deterministic,
 * <1s worldgen); the LIVE-LLM proof is V9's.
 *
 * Coverage (REVIEW §4bis V8 gate):
 *   0. the origin serves the BUILT app (hashed /assets/* script, not dev mode)
 *   1. LAN bind: /health answers on the machine's non-internal IPv4s
 *   2. host creates (REST, same origin) → host WS auth → LOBBY
 *   3. player joins via ticket → create_character
 *   4. host start_campaign → WORLD_GEN → COLLECTING_ACTIONS
 *   5. V8 fix proof (V6b gap #1): the FIRST window already carries
 *      reachable_tiles — move highlights exist on turn 1 (pre-V8 they only
 *      arrived at the first turn resolution)
 *   6. turn 1: MOVE from those highlights → lock in → dice prompt (fake:
 *      exactly one check) → roll → resolution → Turn 1 window on both tabs
 *   7. host rewind_last_turn → receipt restored → player resyncs (Turn 0)
 *
 * The physical 2-phone run is the user's pending step — docs/LAN_TEST.md is
 * the runbook; this spec is the automated equivalent for the v1 gate.
 */
import os from "node:os";

import { expect, test } from "@playwright/test";

const ROOM_CODE_RE = /\/host\/[A-Z0-9]{6}/;
/** Mirrors playwright.served.config.ts (webServer binds the same port). */
const PORT = Number(process.env.SERVED_PORT ?? 8124);

test.describe("served stack (single origin, 0.0.0.0) — V8 gate", () => {
  test("LAN bind: /health answers on every non-internal IPv4", async () => {
    const ips = Object.values(os.networkInterfaces())
      .flat()
      .filter((i): i is os.NetworkInterfaceInfo => Boolean(i) && i!.family === "IPv4" && !i!.internal)
      .map((i) => i!.address!);
    test.skip(ips.length === 0, "no non-internal IPv4 interface on this machine");
    const results = await Promise.all(
      ips.map(async (ip) => {
        try {
          const r = await fetch(`http://${ip}:${PORT}/health`, { signal: AbortSignal.timeout(3_000) });
          return { ip, ok: r.ok };
        } catch {
          return { ip, ok: false };
        }
      }),
    );
    const ok = results.filter((r) => r.ok).map((r) => r.ip);
    expect(ok.length, `no interface served /health: ${JSON.stringify(results)}`).toBeGreaterThan(0);
  });

  test("create → worldgen → join → character → turn-1 MOVE → dice → resolution → rewind → resync", async ({
    page,
    browser,
  }) => {
    test.setTimeout(120_000);
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(`host: ${String(err)}`));

    // ---- 0. the served origin serves the BUILT app (StaticFiles mount) ----
    await page.goto("/");
    const scriptSrcs = await page
      .locator("script[src]")
      .evaluateAll((els) => els.map((el) => el.getAttribute("src") ?? ""));
    expect(
      scriptSrcs.some((s) => s.startsWith("/assets/")),
      `expected a hashed vite asset from the static mount, got: ${scriptSrcs.join(", ")}`,
    ).toBe(true);

    // ---- 1. host creates the campaign via REST (same origin) -------------
    await page.getByLabel(/Start a new campaign/i).fill("The Served Bell");
    await page.getByRole("button", { name: /Create campaign/i }).click();
    await expect(page).toHaveURL(ROOM_CODE_RE);
    const roomCode = new URL(page.url()).pathname.split("/")[2];
    expect(roomCode).toMatch(/^[A-Z0-9]{6}$/);

    // ---- 2. host WS auth (first-frame D3) → snapshot renders -------------
    await expect(page.getByTestId("campaign-title")).toHaveText("The Served Bell");
    await expect(page.getByTestId("phase-badge")).toHaveText("LOBBY");
    await expect(page.getByTestId("room-code")).toHaveText(roomCode);

    // ---- 3. player joins via REST ticket → builder (no character yet) ----
    const playerPage = await browser.newPage();
    playerPage.on("pageerror", (err) => pageErrors.push(`player: ${String(err)}`));
    await playerPage.goto("/");
    await playerPage.getByLabel(/Your name/i).fill("Beda");
    // lowercase input exercises normalization before the REST join
    await playerPage.getByLabel(/Join with a room code/i).fill(roomCode.toLowerCase());
    await playerPage.getByRole("button", { name: /Join session/i }).click();
    await expect(playerPage).toHaveURL(new RegExp(`/play/${roomCode}`));
    await expect(playerPage.getByTestId("character-builder")).toBeVisible({ timeout: 20_000 });

    // ---- 4. create_character → the post-add snapshot is the ack ----------
    await playerPage.getByTestId("char-name-input").fill("Beda of the Ford");
    await playerPage.getByTestId("char-class-select").selectOption("Rogue");
    await playerPage.getByTestId("stat-wis").fill("14");
    await playerPage.getByTestId("char-create-button").click();
    await expect(playerPage.getByTestId("character-builder")).toHaveCount(0, { timeout: 20_000 });
    await expect(page.getByText(/Beda/)).toBeVisible({ timeout: 20_000 });

    // ---- 5. host starts → WORLD_GEN (backgrounded) → COLLECTING_ACTIONS --
    await page.getByText("Host director ▸").click(); // open the drawer
    await expect(page.getByTestId("start-campaign-section")).toBeVisible();
    await page.getByTestId("start-campaign").click(); // empty theme → null
    await expect
      .poll(() => page.getByTestId("phase-badge").textContent(), { timeout: 45_000 })
      .not.toBe("LOBBY");
    await expect(page.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS", { timeout: 45_000 });
    // frame semantics (state_machine._set_phase): the badge carries the LAST
    // RESOLVED turn — "Turn 0" before the first resolution.
    await expect(page.getByTestId("turn-number")).toHaveText("Turn 0");

    // ---- 6. V8 FIX PROOF: the FIRST window carries move highlights -------
    // (pre-V8: reachable_tiles only arrived via grid_update at turn
    // resolution — no move highlights on turn 1. Filter to revealed+walkable
    // tiles: aria-label states "open floor" only for those.)
    const reachable = playerPage.locator(
      '[data-testid="grid-preview"] [data-reachable="true"][aria-label*="open floor"]',
    );
    await expect(reachable.first()).toBeVisible({ timeout: 20_000 });
    expect(await reachable.count()).toBeGreaterThan(0);

    // ---- 7. turn 1: MOVE from the first-window highlights → lock in ------
    await reachable.first().click();
    const sheet = playerPage.getByTestId("tile-action-sheet");
    await expect(sheet).toBeVisible();
    const move = playerPage.getByTestId("action-move");
    await expect(move).toBeEnabled();
    await move.click();
    await expect(sheet).toHaveCount(0);
    await expect(playerPage.getByTestId("lock-in-summary")).toContainText("Move →");
    await playerPage.getByTestId("lock-in-button").click();

    // fake adjudication always prompts exactly one check → the player rolls
    await expect(playerPage.getByTestId("dice-prompts")).toBeVisible({ timeout: 30_000 });
    const rollButtons = playerPage.locator('[data-testid^="roll-button-"]');
    await expect(rollButtons).toHaveCount(1, { timeout: 10_000 });
    await expect(rollButtons.first()).toBeEnabled();
    await rollButtons.first().click();

    // resolution commits (current_turn bump) → next window on both tabs
    await expect(playerPage.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS", {
      timeout: 30_000,
    });
    await expect(playerPage.getByTestId("turn-number")).toHaveText("Turn 1");
    await expect(page.getByTestId("turn-number")).toHaveText("Turn 1");

    // ---- 8. host rewind restores the turn receipt → player resyncs -------
    await expect(page.getByTestId("override-rewind")).toBeEnabled();
    await page.getByTestId("override-rewind").click();
    await expect(page.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS", {
      timeout: 30_000,
    });
    // restore_turn_snapshot puts the DB back pre-turn → the badge returns to
    // "Turn 0"; the player resyncs from the room broadcast (emit_snapshot).
    await expect(page.getByTestId("turn-number")).toHaveText("Turn 0");
    await expect(playerPage.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS", {
      timeout: 30_000,
    });
    await expect(playerPage.getByTestId("turn-number")).toHaveText("Turn 0");

    expect(pageErrors, `uncaught page errors: ${pageErrors.join(" | ")}`).toEqual([]);
    await playerPage.close();
  });
});