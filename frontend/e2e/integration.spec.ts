/**
 * V6b integration E2E — the REAL stack, end to end:
 *
 *   test-owned uvicorn (e2e/dev-stack.py: REAL create_app, throwaway
 *   campaigns.db, deterministic FakeLLMClient — no live LLM, no network)
 *   behind the vite preview /api + /ws proxy (same-origin, no CORS).
 *
 * Flow (one campaign, host + player tabs):
 *   1. host creates via REST  → room code + one-shot host token (session)
 *   2. host WS auth (D3 first-frame) → snapshot, phase LOBBY
 *   3. player joins via REST (OQ2 ticket) → WS auth → CharacterBuilder
 *   4. player create_character → the post-add snapshot IS the ack (no
 *      character_id frame exists in the frozen contract) → builder retires
 *   5. player tab reload → session + rotated-token persistence survive →
 *      reconnect resyncs, character still bound
 *   6. host start_campaign → WORLD_GEN (backgrounded) → COLLECTING_ACTIONS,
 *      opening narration streams into the log
 *   7. turn 1: player text action → lock in → adjudication (fake, exactly
 *      ONE dice check) → roll → resolution → turn 2 window
 *   8. turn 2: grid_update carried reachable_tiles (the V8 gap: none exist
 *      before the first resolution) → move draft accumulates
 *   9. host rewind_last_turn → machine restores the receipt → collection
 *      reopens; the player resyncs from the broadcast
 *
 * Determinism: FakeLLMClient worldgen + adjudication are canned; the only
 * variable is WebSocket timing, absorbed by expect() auto-retry.
 */
import { expect, test } from "@playwright/test";

const ROOM_CODE_RE = /\/host\/[A-Z0-9]{6}/;

test.describe("real-stack integration (uvicorn + FakeLLMClient)", () => {
  test("create → worldgen → join → character → turn → dice → move → rewind", async ({
    page,
    browser,
  }) => {
    test.setTimeout(120_000);
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(`host: ${String(err)}`));

    // ---- 1. host creates the campaign via REST ---------------------------
    await page.goto("/");
    await page.getByLabel(/Start a new campaign/i).fill("The Sunken Bell");
    await page.getByRole("button", { name: /Create campaign/i }).click();
    await expect(page).toHaveURL(ROOM_CODE_RE);
    const roomCode = new URL(page.url()).pathname.split("/")[2];
    expect(roomCode).toMatch(/^[A-Z0-9]{6}$/);

    // ---- 2. host WS auth (first-frame D3) → snapshot renders --------------
    await expect(page.getByTestId("campaign-title")).toHaveText("The Sunken Bell");
    await expect(page.getByTestId("phase-badge")).toHaveText("LOBBY");
    await expect(page.getByTestId("room-code")).toHaveText(roomCode);

    // ---- 3. player joins via REST ticket → builder (LOBBY, no character) --
    const playerPage = await browser.newPage();
    playerPage.on("pageerror", (err) => pageErrors.push(`player: ${String(err)}`));
    await playerPage.goto("/");
    await playerPage.getByLabel(/Your name/i).fill("Beda");
    // lowercase input exercises normalization before the REST join
    await playerPage.getByLabel(/Join with a room code/i).fill(roomCode.toLowerCase());
    await playerPage.getByRole("button", { name: /Join session/i }).click();
    await expect(playerPage).toHaveURL(new RegExp(`/play/${roomCode}`));

    await expect(playerPage.getByTestId("character-builder")).toBeVisible({ timeout: 20_000 });

    // ---- 4. create_character → the post-add snapshot is the ack -----------
    await playerPage.getByTestId("char-name-input").fill("Beda of the Ford");
    await playerPage.getByTestId("char-class-select").selectOption("Rogue");
    await playerPage.getByTestId("stat-wis").fill("14");
    await playerPage.getByTestId("char-create-button").click();

    // builder retires once the derived myCharacterId lands (party snapshot)
    await expect(playerPage.getByTestId("character-builder")).toHaveCount(0, { timeout: 20_000 });
    // and the host (room broadcast) sees the new party member
    await expect(playerPage.getByTestId("phase-badge")).toHaveText("LOBBY");
    await expect(page.getByText(/Beda/)).toBeVisible({ timeout: 20_000 });

    // ---- 5. reload resilience: session + token persistence survive --------
    await playerPage.reload();
    await expect(playerPage.getByTestId("character-builder")).toHaveCount(0, { timeout: 20_000 });
    await expect(playerPage.getByTestId("phase-badge")).toHaveText("LOBBY");

    // ---- 6. host starts the campaign → WORLD_GEN → COLLECTING_ACTIONS -----
    await page.getByText("Host director ▸").click(); // open the drawer
    await expect(page.getByTestId("start-campaign-section")).toBeVisible();
    await page.getByTestId("start-campaign").click(); // empty theme → null

    // worldgen is backgrounded; with the fake LLM it is fast, so accept
    // either the indicator or an immediate phase change — then demand the
    // collection window.
    await expect
      .poll(() => page.getByTestId("phase-badge").textContent(), { timeout: 45_000 })
      .not.toBe("LOBBY");
    await expect(page.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS", { timeout: 45_000 });
    // the opening narration streamed into the log (worldgen → NARRATING → window)
    await expect(page.getByRole("log", { name: "Narration" }).locator("li").first()).toBeVisible({
      timeout: 20_000,
    });
    // the start section retires outside LOBBY
    await expect(page.getByTestId("start-campaign-section")).toHaveCount(0);

    // ---- 7. turn 1: text action → lock in → dice (exactly one check) ------
    await expect(playerPage.getByTestId("action-text-input")).toBeEnabled();
    await playerPage.getByTestId("action-text-input").fill("I study the room for hidden doors.");
    await playerPage.getByTestId("lock-in-button").click();

    // fake adjudication always prompts exactly one check
    await expect(playerPage.getByTestId("dice-prompts")).toBeVisible({ timeout: 30_000 });
    const rollButtons = playerPage.locator('[data-testid^="roll-button-"]');
    await expect(rollButtons).toHaveCount(1, { timeout: 10_000 });
    await expect(rollButtons.first()).toBeEnabled();
    await rollButtons.first().click();

    // resolution commits → turn 2 collection window on both tabs
    await expect(playerPage.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS", {
      timeout: 30_000,
    });
    await expect(playerPage.getByTestId("turn-number")).toHaveText("Turn 2");
    await expect(page.getByTestId("turn-number")).toHaveText("Turn 2");

    // ---- 8. turn 2: reachable tiles exist only after a resolution ---------
    // (V8 gap: no grid_update/reachable_tiles before the first turn resolves)
    const reachable = playerPage.locator('[data-testid="grid-preview"] [data-reachable="true"]');
    await expect(reachable.first()).toBeVisible({ timeout: 20_000 });
    const reachableCount = await reachable.count();
    expect(reachableCount).toBeGreaterThan(0);

    await reachable.first().click();
    const sheet = playerPage.getByTestId("tile-action-sheet");
    await expect(sheet).toBeVisible();
    const move = playerPage.getByTestId("action-move");
    await expect(move).toBeEnabled();
    await move.click();
    await expect(sheet).toHaveCount(0);
    await expect(playerPage.getByTestId("lock-in-summary")).toContainText("Move →");

    // ---- 9. host rewind restores the turn receipt --------------------------
    await expect(page.getByTestId("override-rewind")).toBeEnabled();
    await page.getByTestId("override-rewind").click();
    await expect(page.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS", {
      timeout: 30_000,
    });
    // the rewound turn is no longer "Turn 2" (collection reopens at the
    // restored turn); the player resyncs from the room broadcast.
    await expect(page.getByTestId("turn-number")).not.toHaveText("Turn 2");
    await expect(playerPage.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS", {
      timeout: 30_000,
    });

    expect(pageErrors, `uncaught page errors: ${pageErrors.join(" | ")}`).toEqual([]);
    await playerPage.close();
  });
});
