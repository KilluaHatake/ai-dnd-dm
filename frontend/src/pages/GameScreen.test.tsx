/**
 * GameScreen tests — the mock feed must render a scripted session end to end
 * (status strip, narration, grid, party/quest rails, dice results) against the
 * real asset manifest (fetch stubbed; jsdom has no asset server).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { GameScreen } from "./GameScreen";
import realManifest from "../../public/assets/manifest.json";

const realFetch = globalThis.fetch;

beforeEach(() => {
  window.history.replaceState({}, "", "/play/DEMO01?mock=1");
  // Serve the real manifest so backdrop/portrait resolution is exercised.
  globalThis.fetch = vi.fn(
    async () => ({ ok: true, json: async () => realManifest }) as Response,
  ) as unknown as typeof fetch;
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

describe("GameScreen + mock feed", () => {
  it("renders the scripted session: header, narration, grid, rails, dice", async () => {
    render(<GameScreen role="player" roomCode="DEMO01" mockStepDelayMs={0} />);

    // header basics are immediate
    expect(screen.getByTestId("room-code").textContent).toBe("DEMO01");
    expect(screen.getByText("player")).toBeTruthy();

    // campaign title arrives with the post-worldgen snapshot
    await waitFor(() =>
      expect(screen.getByTestId("campaign-title").textContent).toBe("The Sunken Bell"),
    );

    // status strip settles on the FINAL feed state (turn 2 action window)
    await waitFor(() => {
      expect(screen.getByTestId("turn-number").textContent).toBe("Turn 2");
      expect(screen.getByTestId("phase-badge").textContent).toBe("COLLECTING_ACTIONS");
    });
    expect(screen.getByTestId("turn-timer").textContent).toContain("45s");
    expect(screen.getByTestId("location-strip").textContent).toContain("The Gilded Tankard");

    // narration: GM chunks merged into one line, NPC line separate
    const merged = await screen.findByText(/three slow knocks/);
    expect(merged.textContent).toContain("The Gilded Tankard falls quiet");
    expect(screen.getByText("Marla")).toBeTruthy();

    // backdrop resolved through the manifest (tavern × calm → tavern_calm.svg)
    const backdrop = screen.getByTestId("backdrop-image");
    expect(backdrop.getAttribute("src")).toBe("/assets/backdrops/tavern_calm.svg");

    // grid preview: 8×8 cells with fog + tokens
    const grid = await screen.findByTestId("grid-preview");
    expect(grid.querySelectorAll('[aria-label^="Tile "]')).toHaveLength(64);
    expect(grid.querySelector('[aria-label*="Aldric"]')).toBeTruthy();

    // party rail + quests + clocks
    expect(await screen.findByText(/Aldric/)).toBeTruthy();
    expect(screen.getByText(/Syla/)).toBeTruthy();
    expect(screen.getByText(/main · active/)).toBeTruthy();
    expect(screen.getByText("Ritual beneath the well")).toBeTruthy();

    // dice results rendered (prompts resolved)
    expect(await screen.findByText("success")).toBeTruthy();
    expect(screen.getByText("failure")).toBeTruthy();
    expect(screen.queryByTestId("dice-prompts")).toBeNull();
  });

  it("host role gets the director drawer; player role does not", async () => {
    const { unmount } = render(<GameScreen role="host" roomCode="HOST01" mockStepDelayMs={0} />);
    expect(screen.getByTestId("director-drawer")).toBeTruthy();
    expect(screen.getByText("Host director ▸")).toBeTruthy();
    unmount();

    window.history.replaceState({}, "", "/play/DEMO01?mock=1");
    render(<GameScreen role="player" roomCode="DEMO01" mockStepDelayMs={0} />);
    await waitFor(() => expect(screen.getByTestId("campaign-title").textContent).toBe("The Sunken Bell"));
    expect(screen.queryByTestId("director-drawer")).toBeNull();
  });

  it("degrades gracefully before the first snapshot (no grid, no location)", () => {
    render(<GameScreen role="player" roomCode="DEMO01" mockStepDelayMs={0} />);
    // synchronous first paint: placeholders, not crashes
    expect(screen.getByTestId("grid-placeholder").textContent).toMatch(/world generation/i);
    expect(screen.queryByTestId("backdrop-image")).toBeNull();
    expect(screen.getByTestId("phase-badge").textContent).toBe("—");
  });
});