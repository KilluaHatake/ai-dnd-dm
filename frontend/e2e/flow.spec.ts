/**
 * V6 flow gate — a full scripted session against the mock feed (?mock=1):
 * create/join → worldgen narration → grid_update → tile tap → TileActionSheet
 * → action input → lock-in → adjudicating → dice_prompt → roll → narration +
 * state_delta_applied → rewind → restored state asserted.
 *
 * The server lifecycle is owned by the webServer in playwright.config.ts
 * (npm run build && vite preview --port 4173) — never start a dev server by
 * hand. Mock-mode sockets expose the exact C2S frames they sent via
 * window.__mockSocket.sent for wire-level assertions.
 */
import { expect, test, type Page } from "@playwright/test";

const ROOM_CODE_RE = /\/host\/([A-HJ-NP-Z2-9]{6})/;

/** Exact C2S frames the mock socket sent (debug handle; mock mode only). */
async function sentFrames(page: Page): Promise<Array<Record<string, unknown>>> {
  return page.evaluate(() => {
    const w = window as unknown as { __mockSocket?: { sent: string[] } };
    return (w.__mockSocket?.sent ?? []).map((frame) => JSON.parse(frame) as Record<string, unknown>);
  });
}

test.describe("V6 full session flow (mock feed)", () => {
  test("create → join → worldgen → action sheet → lock-in → dice → deltas", async ({ browser }) => {
    const pageErrors: string[] = [];

    // ---- create beat: landing (mock preserved) → /host/:code ----------------
    const hostPage = await browser.newPage();
    hostPage.on("pageerror", (err) => pageErrors.push(String(err)));
    await hostPage.goto("/?mock=1");
    await hostPage.getByLabel(/Start a new campaign/i).fill("The Sunken Bell");
    await hostPage.getByRole("button", { name: /Create campaign/i }).click();
    await expect(hostPage).toHaveURL(ROOM_CODE_RE);
    const roomCode = new URL(hostPage.url()).pathname.split("/")[2];
    await expect(hostPage.getByTestId("room-code")).toHaveText(roomCode);
    // host gets the director drawer; the host-scoped plot is fixture-backed
    await expect(hostPage.getByTestId("director-drawer")).toBeVisible();

    // ---- join beat: landing → join with the room code → /play/:code?mock=1 --
    const page = await browser.newPage();
    page.on("pageerror", (err) => pageErrors.push(String(err)));
    await page.goto("/?mock=1");
    // lowercase input exercises normalization (codes are uppercased)
    await page.getByLabel(/Join with a room code/i).fill(roomCode.toLowerCase());
    await page.getByRole("button", { name: /Join session/i }).click();
    await expect(page).toHaveURL(new RegExp(`/play/${roomCode}\\?mock=1$`));

    // ---- worldgen narration streams (safe text; GM chunk merges) -------------
    await expect(page.getByText(/falls quiet as dusk/)).toBeVisible();
    await expect(page.getByText("Marla", { exact: true })).toBeVisible();

    // ---- action window opens; grid_update moves Aldric's token to (4,5) -----
    await expect(page.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS");
    await expect(page.locator('[aria-label^="Tile 4,5"][aria-label*="Aldric"]')).toBeVisible();

    // ---- tile tap → TileActionSheet → Move ----------------------------------
    await page.locator('button[aria-label^="Tile 3,5"]').click();
    const sheet = page.getByTestId("tile-action-sheet");
    await expect(sheet).toBeVisible();
    await expect(sheet).toContainText("Tile (3, 5)");
    await expect(page.getByTestId("action-move")).toBeEnabled();
    await page.getByTestId("action-move").click();
    await expect(sheet).toHaveCount(0); // sheet closes on choice

    // ---- draft accumulates: move chip + freeform text + quick action --------
    await expect(page.getByTestId("lock-in-summary")).toContainText("Move → (3, 5)");
    await page.getByTestId("action-text-input").fill("I press my ear to the cellar door and listen.");
    await page.getByTestId("quick-search_area").click();
    await page.getByTestId("whisper-toggle").click();

    // ---- lock-in: ONE confirm_action on the wire, then locked-out UI --------
    const lockIn = page.getByTestId("lock-in-button");
    await expect(lockIn).toBeEnabled();
    await lockIn.click();
    await expect(lockIn).toContainText("Locked in ✓");
    let frames = await sentFrames(page);
    const confirms = frames.filter((frame) => frame.type === "confirm_action");
    expect(confirms).toHaveLength(1);
    expect(confirms[0]).toMatchObject({
      move_to: { x: 3, y: 5 },
      quick_action: "search_area",
      text: "I press my ear to the cellar door and listen.",
      is_whisper: true,
    });

    // ---- adjudicating → dice_prompt mirrors the server -----------------------
    await expect(page.getByTestId("phase-badge")).toHaveText("ADJUDICATING");
    await expect(page.getByTestId("dice-prompts")).toContainText("Perception");
    await expect(page.getByTestId("dice-prompts")).toContainText("DC 13");

    // ---- ROLLING_DICE: roll both checks (server does all roll math) ---------
    await expect(page.getByTestId("phase-badge")).toHaveText("ROLLING_DICE");
    await expect(page.getByTestId("roll-button-chk_1")).toBeEnabled();
    await page.getByTestId("roll-button-chk_1").click();
    await expect(page.getByTestId("roll-button-chk_2")).toBeEnabled();
    await page.getByTestId("roll-button-chk_2").click();
    frames = await sentFrames(page);
    expect(frames.filter((frame) => frame.type === "submit_dice_roll").map((frame) => frame.check_id)).toEqual([
      "chk_1",
      "chk_2",
    ]);

    // ---- server-side results render + state_delta_applied badges ------------
    await expect(page.getByText("success", { exact: true })).toBeVisible();
    await expect(page.getByText("failure", { exact: true })).toBeVisible();
    await expect(page.getByText("-3 HP")).toBeVisible();
    await expect(page.getByText("+1 Loot")).toBeVisible();

    // ---- loop head: turn 2 action window + new narration --------------------
    await expect(page.getByTestId("turn-number")).toHaveText("Turn 2");
    await expect(page.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS");
    await expect(page.getByText(/well cover slides aside/)).toBeVisible();

    expect(pageErrors, `unexpected page errors: ${pageErrors.join(" | ")}`).toEqual([]);
    await hostPage.close();
    await page.close();
  });

  test("host director: causal rewind restores state; note + overrides emit frames", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(String(err)));
    await page.goto("/host/HOST01?mock=1");

    // follow the scripted feed to the loop head (turn 2 action window)
    await expect(page.getByTestId("turn-number")).toHaveText("Turn 2");
    await expect(page.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS");

    // the GM secret plot is host-scoped (D7/R3) and fixture-backed in mock mode
    await expect(page.getByTestId("gm-secret-plot")).toContainText("fixture");

    // ---- rewind: causal splice delivers the restored state -------------------
    await page.getByText("Host director ▸").click();
    await page.getByTestId("override-rewind").click();
    await expect(page.getByTestId("turn-number")).toHaveText("Turn 1");
    await expect(page.getByTestId("phase-badge")).toHaveText("NARRATING");
    await expect(page.getByText(/Time folds inward/)).toBeVisible();
    // Aldric restored to his post-worldgen tile (3,4), not the turn-1 move (4,5)
    await expect(page.locator('[aria-label^="Tile 3,4"][aria-label*="Aldric"]')).toBeVisible();

    // ---- OOC note + remaining overrides land as host-scoped frames -----------
    await page.getByTestId("note-input").fill("Watch the third knock.");
    await page.getByTestId("note-send").click();
    await page.getByTestId("override-regenerate").click();
    await page.getByTestId("override-long-rest").click();
    const frames = await sentFrames(page);
    expect(frames.find((frame) => frame.type === "host_director_note")).toMatchObject({
      note: "Watch the third knock.",
    });
    expect(frames.filter((frame) => frame.type === "host_override").map((frame) => frame.action)).toContain(
      "rewind_last_turn",
    );
    await expect(page.getByTestId("note-sent")).toContainText("Watch the third knock.");

    expect(pageErrors, `unexpected page errors: ${pageErrors.join(" | ")}`).toEqual([]);
  });

  test("player mobile: ≥44px touch targets, sheet usable, no horizontal overflow", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(String(err)));
    await page.goto("/play/DEMO01?mock=1");

    await expect(page.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS");

    // grid tile tap targets are ≥44px (2.75rem column minimum)
    const tile = page.locator('button[aria-label^="Tile 3,5"]');
    await expect(tile).toBeVisible();
    const tileBox = await tile.boundingBox();
    expect(tileBox?.width ?? 0).toBeGreaterThanOrEqual(44);
    expect(tileBox?.height ?? 0).toBeGreaterThanOrEqual(44);

    // the action sheet opens on tap and its controls are touch-sized
    await tile.click();
    const sheet = page.getByTestId("tile-action-sheet");
    await expect(sheet).toBeVisible();
    const moveBox = await page.getByTestId("action-move").boundingBox();
    expect(moveBox?.height ?? 0).toBeGreaterThanOrEqual(44);
    const lockBox = await page.getByTestId("lock-in-button").boundingBox();
    expect(lockBox?.height ?? 0).toBeGreaterThanOrEqual(44);

    await page.getByTestId("sheet-close").click();
    await expect(sheet).toHaveCount(0);

    // no horizontal overflow at 390px with the action layer mounted
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1,
    );
    expect(overflow).toBe(false);

    expect(pageErrors, `unexpected page errors: ${pageErrors.join(" | ")}`).toEqual([]);
  });
});
