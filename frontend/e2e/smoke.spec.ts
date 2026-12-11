/**
 * V4 smoke gate (REVIEW §4bis wave P2 / M8-lite):
 *  - app boots at "/", landing renders (create + join + demo)
 *  - create navigates to /host/:code, join navigates to /play/:code
 *  - mock-feed mode (?mock=1) renders the scripted session end to end,
 *    including the manifest-resolved backdrop actually loading over HTTP
 *  - mobile viewport has no horizontal overflow
 *
 * The server lifecycle is owned by playwright.config.ts webServer (vite
 * preview on dist) — never start a dev server by hand for these tests.
 *
 * V6b: real-mode create/join call the REST lobby (covered hermetically by
 * integration.spec.ts against the test-owned uvicorn); this shell smoke keeps
 * the backend-free ?mock=1 path for its navigation beats.
 */
import { expect, test } from "@playwright/test";

const ROOM_CODE_RE = /\/host\/[A-HJ-NP-Z2-9]{6}/;

test.describe("app shell", () => {
  test("landing renders at /", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByRole("heading", { name: /AI D&D DM/i })).toBeVisible();
    await expect(page.getByLabel(/Start a new campaign/i)).toBeVisible();
    await expect(page.getByLabel(/Join with a room code/i)).toBeVisible();
    await expect(page.getByRole("button", { name: /Create campaign/i })).toBeVisible();
    await expect(page.getByRole("button", { name: /Join session/i })).toBeVisible();
    await expect(page.getByRole("button", { name: /Watch the demo/i })).toBeVisible();
  });

  test("create campaign navigates to /host/:code and renders the host screen", async ({ page }) => {
    // V6b: ?mock=1 keeps this beat backend-free (real REST create is the
    // integration spec's job); the local-code + host-screen contract is V4's.
    await page.goto("/?mock=1");
    await page.getByLabel(/Start a new campaign/i).fill("The Sunken Bell");
    await page.getByRole("button", { name: /Create campaign/i }).click();
    await expect(page).toHaveURL(ROOM_CODE_RE);

    const code = new URL(page.url()).pathname.split("/")[2];
    await expect(page.getByTestId("room-code")).toHaveText(code);
    await expect(page.getByTestId("campaign-title")).toHaveText("The Sunken Bell");
    await expect(page.getByTestId("director-drawer")).toBeVisible();
    // mock feed connects without a backend — status settles on Connected
    await expect(page.getByRole("status").filter({ hasText: /Reconnect|Connect/ })).toBeVisible();
  });

  test("join by room code navigates to /play/:code (normalized)", async ({ page }) => {
    // V6b: real-mode join needs the REST ticket; normalization is covered here.
    await page.goto("/?mock=1");
    await page.getByLabel(/Join with a room code/i).fill("k7m2qd");
    await page.getByRole("button", { name: /Join session/i }).click();
    await expect(page).toHaveURL(/\/play\/K7M2QD\?mock=1$/);
    await expect(page.getByTestId("room-code")).toHaveText("K7M2QD");
    await expect(page.getByTestId("director-drawer")).toHaveCount(0);
  });
});

test.describe("mock feed (?mock=1)", () => {
  test("player view renders the scripted session", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(String(err)));

    await page.goto("/play/DEMO01?mock=1");

    // header / status strip settle on the final feed state (turn 2 window)
    await expect(page.getByTestId("campaign-title")).toHaveText("The Sunken Bell");
    await expect(page.getByTestId("turn-number")).toHaveText("Turn 2");
    await expect(page.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS");
    await expect(page.getByTestId("location-strip")).toContainText("The Gilded Tankard");

    // narration: merged GM line + NPC line with portrait chip
    await expect(page.getByText(/three slow knocks/)).toBeVisible();
    await expect(page.getByText("Marla", { exact: true })).toBeVisible();

    // grid: 8×8 tiles with fog + party tokens
    await expect(page.getByTestId("grid-preview")).toBeVisible();
    await expect(page.locator('[aria-label^="Tile "]')).toHaveCount(64);
    await expect(page.getByTestId("grid-preview").locator('[aria-label*="Aldric"]')).toBeVisible();

    // backdrop resolved through the manifest AND actually served
    const backdrop = page.getByTestId("backdrop-image");
    await expect(backdrop).toHaveAttribute("src", "/assets/backdrops/tavern_calm.svg");
    await expect
      .poll(async () => backdrop.evaluate((img) => (img as HTMLImageElement).naturalWidth))
      .toBeGreaterThan(0);

    // rails + dice outcomes
    await expect(page.getByText(/Aldric/)).toBeVisible();
    await expect(page.getByText("Ritual beneath the well")).toBeVisible();
    await expect(page.getByText("success", { exact: true })).toBeVisible();
    await expect(page.getByText("failure", { exact: true })).toBeVisible();

    expect(pageErrors, `uncaught page errors:\n${pageErrors.join("\n")}`).toEqual([]);
  });

  test("host view shows the director drawer and follows the feed", async ({ page }) => {
    await page.goto("/host/HOST01?mock=1");
    await expect(page.getByTestId("director-drawer")).toBeVisible();
    await expect(page.getByText("Host director ▸")).toBeVisible();
    await expect(page.getByTestId("campaign-title")).toHaveText("The Sunken Bell");
    await expect(page.getByTestId("phase-badge")).toHaveText("COLLECTING_ACTIONS");
  });

  test("demo button on the landing page enters mock mode", async ({ page }) => {
    await page.goto("/");
    await page.getByRole("button", { name: /Watch the demo/i }).click();
    await expect(page).toHaveURL(/\/play\/DEMO01\?mock=1$/);
    await expect(page.getByTestId("campaign-title")).toHaveText("The Sunken Bell");
  });
});

test.describe("mobile-first", () => {
  test("landing + player view fit a 390px viewport without horizontal overflow", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });

    await page.goto("/");
    await expect(page.getByRole("heading", { name: /AI D&D DM/i })).toBeVisible();
    let overflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1,
    );
    expect(overflow, "landing overflows horizontally at 390px").toBe(false);

    await page.goto("/play/DEMO01?mock=1");
    await expect(page.getByTestId("grid-preview")).toBeVisible();
    overflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth + 1,
    );
    expect(overflow, "player view overflows horizontally at 390px").toBe(false);
  });
});
