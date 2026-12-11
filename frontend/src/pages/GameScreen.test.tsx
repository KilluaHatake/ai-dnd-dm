/**
 * GameScreen tests — the mock feed must render a scripted session end to end
 * (status strip, narration, grid, party/quest rails, dice results) against the
 * real asset manifest (fetch stubbed; jsdom has no asset server).
 */
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { GameScreen } from "./GameScreen";
import { createMockFeed } from "../hooks/mockFeed";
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

  it("player: tile tap → action sheet → draft → lock-in emits ONE confirm_action", async () => {
    // Feed up to grid_update (action window open, reachables live) so the
    // interaction is deterministic; stepDelayMs 0 drains it immediately.
    const feed = createMockFeed({ role: "player", roomCode: "DEMO01", stepDelayMs: 0 });
    const gridIdx = feed.findIndex((entry) => entry.msg.type === "grid_update");
    render(<GameScreen role="player" roomCode="DEMO01" mockStepDelayMs={0} mockFeed={feed.slice(0, gridIdx + 1)} />);

    await waitFor(() => expect(screen.getByTestId("phase-badge").textContent).toBe("COLLECTING_ACTIONS"));
    // grid_update applied: Aldric's token moved to (4,5)
    expect(await screen.findByLabelText(/Tile 4,5.*Aldric/)).toBeTruthy();

    // tap a reachable tile → sheet opens, Move enabled (walkable + reachable + window open)
    fireEvent.click(screen.getByLabelText(/Tile 3,5: open floor/));
    await screen.findByTestId("tile-action-sheet");
    const move = screen.getByTestId("action-move") as HTMLButtonElement;
    expect(move.disabled).toBe(false);
    fireEvent.click(move);
    await waitFor(() => expect(screen.queryByTestId("tile-action-sheet")).toBeNull());

    // the draft accumulates move + text + quick action + whisper
    expect(screen.getByTestId("lock-in-summary").textContent).toContain("Move → (3, 5)");
    fireEvent.change(screen.getByTestId("action-text-input"), { target: { value: "I listen at the cellar door" } });
    fireEvent.click(screen.getByTestId("quick-search_area"));
    fireEvent.click(screen.getByTestId("whisper-toggle"));

    const lockBtn = screen.getByTestId("lock-in-button") as HTMLButtonElement;
    expect(lockBtn.disabled).toBe(false);
    fireEvent.click(lockBtn);

    // locked out for this turn; exactly ONE confirm_action on the wire
    expect(screen.getByTestId("lock-in-button").textContent).toContain("Locked in ✓");
    const sent = (window as unknown as { __mockSocket?: { sent: string[] } }).__mockSocket?.sent ?? [];
    const frames = sent.map((frame) => JSON.parse(frame) as { type: string });
    expect(frames.filter((frame) => frame.type === "confirm_action")).toHaveLength(1);
    expect(frames.find((frame) => frame.type === "confirm_action")).toMatchObject({
      move_to: { x: 3, y: 5 },
      quick_action: "search_area",
      text: "I listen at the cellar door",
      is_whisper: true,
    });
  });

  it("player: sheet gates Move on unreachable/wall tiles with visible hints", async () => {
    const feed = createMockFeed({ role: "player", roomCode: "DEMO01", stepDelayMs: 0 });
    const gridIdx = feed.findIndex((entry) => entry.msg.type === "grid_update");
    render(<GameScreen role="player" roomCode="DEMO01" mockStepDelayMs={0} mockFeed={feed.slice(0, gridIdx + 1)} />);

    await waitFor(() => expect(screen.getByTestId("phase-badge").textContent).toBe("COLLECTING_ACTIONS"));
    await screen.findByLabelText(/Tile 1,1/);
    fireEvent.click(screen.getByLabelText(/Tile 1,1/)); // wall, unrevealed, not reachable

    const move = (await screen.findByTestId("action-move")) as HTMLButtonElement;
    expect(move.disabled).toBe(true);
    expect(move.textContent).toContain("A wall blocks this tile");
    expect(screen.getByTestId("sheet-tile-summary").textContent).toContain("Unexplored");
  });

  it("host: grid stays display-only — no action bar, lock-in, or sheet", async () => {
    render(<GameScreen role="host" roomCode="HOST01" mockStepDelayMs={0} />);
    // the LOBBY snapshot already carries the title with grid=null; wait for the
    // post-worldgen snapshot so the real grid is on screen.
    await screen.findByTestId("grid-preview");

    expect(screen.queryByTestId("action-input-bar")).toBeNull();
    expect(screen.queryByTestId("lock-in")).toBeNull();
    expect(screen.queryByTestId("tile-action-sheet")).toBeNull();

    const grid = screen.getByTestId("grid-preview");
    expect(grid.querySelectorAll('[aria-label^="Tile "]')).toHaveLength(64);
    expect(grid.querySelectorAll("button[aria-label^='Tile ']")).toHaveLength(0);
  });

  it("host: GM secret plot renders from the host-scoped fixture (mock mode)", async () => {
    render(<GameScreen role="host" roomCode="HOST01" mockStepDelayMs={0} />);
    await screen.findByTestId("grid-preview");
    const panel = await screen.findByTestId("gm-secret-plot");
    expect(panel.textContent).toContain("fixture");
  });

  it("host: rewind causally splices the restored state (mock mode)", async () => {
    render(<GameScreen role="host" roomCode="HOST01" mockStepDelayMs={0} />);
    await waitFor(() => expect(screen.getByTestId("turn-number").textContent).toBe("Turn 2"));

    fireEvent.click(screen.getByText("Host director ▸")); // open the drawer
    fireEvent.click(screen.getByTestId("override-rewind"));

    // the splice delivers the restored snapshot: turn 1, NARRATING, pre-move grid
    await waitFor(() => {
      expect(screen.getByTestId("turn-number").textContent).toBe("Turn 1");
      expect(screen.getByTestId("phase-badge").textContent).toBe("NARRATING");
    });
    expect(await screen.findByText(/Time folds inward/)).toBeTruthy();
    // Aldric restored to his post-worldgen position (3,4) — not (4,5)
    expect(screen.getByLabelText(/Tile 3,4.*Aldric/)).toBeTruthy();
    expect(screen.queryByLabelText(/Tile 4,5.*Aldric/)).toBeNull();
  });

  it("host: OOC note + regenerate/long-rest emit host-scoped frames", async () => {
    render(<GameScreen role="host" roomCode="HOST01" mockStepDelayMs={0} />);
    await waitFor(() => expect(screen.getByTestId("turn-number").textContent).toBe("Turn 2"));

    fireEvent.change(screen.getByTestId("note-input"), { target: { value: "Watch the third knock." } });
    fireEvent.click(screen.getByTestId("note-send"));
    fireEvent.click(screen.getByTestId("override-regenerate"));
    fireEvent.click(screen.getByTestId("override-long-rest"));

    const sent = (window as unknown as { __mockSocket?: { sent: string[] } }).__mockSocket?.sent ?? [];
    const frames = sent.map((frame) => JSON.parse(frame) as { type: string; note?: string; action?: string });
    expect(frames.find((frame) => frame.type === "host_director_note")).toMatchObject({
      note: "Watch the third knock.",
    });
    expect(frames.filter((frame) => frame.type === "host_override").map((frame) => frame.action)).toEqual([
      "regenerate_last_turn",
      "trigger_long_rest",
    ]);
    expect((await screen.findByTestId("note-sent")).textContent).toContain("Watch the third knock.");
  });
});

describe("GameScreen — V6b worldgen UX + action-window gating", () => {
  it("shows the worldgen indicator during WORLD_GEN and retires it after", async () => {
    const feed = createMockFeed({ role: "player", roomCode: "DEMO01", stepDelayMs: 0 });
    const wgIdx = feed.findIndex(
      (entry) => entry.msg.type === "phase_changed" && entry.msg.phase === "WORLD_GEN",
    );
    const { unmount } = render(
      <GameScreen role="player" roomCode="DEMO01" mockStepDelayMs={0} mockFeed={feed.slice(0, wgIdx + 1)} />,
    );
    const indicator = await screen.findByTestId("worldgen-indicator");
    expect(indicator.textContent).toMatch(/Generating the world/i);

    // once the phase moves on (NARRATING), the indicator retires
    const narrIdx = feed.findIndex(
      (entry) => entry.msg.type === "phase_changed" && entry.msg.phase === "NARRATING",
    );
    unmount();
    render(
      <GameScreen role="player" roomCode="DEMO01" mockStepDelayMs={0} mockFeed={feed.slice(0, narrIdx + 1)} />,
    );
    await waitFor(() => expect(screen.queryByTestId("worldgen-indicator")).toBeNull());
  });

  it("tile taps are locked outside COLLECTING_ACTIONS (no sheet opens)", async () => {
    // Slice through the post-worldgen snapshot into NARRATING: the grid is
    // live but the action window is not — taps must be inert (the server
    // would reject confirm_action and the hub would swallow it).
    const feed = createMockFeed({ role: "player", roomCode: "DEMO01", stepDelayMs: 0 });
    const narrIdx = feed.findIndex(
      (entry) => entry.msg.type === "phase_changed" && entry.msg.phase === "NARRATING",
    );
    render(<GameScreen role="player" roomCode="DEMO01" mockStepDelayMs={0} mockFeed={feed.slice(0, narrIdx + 1)} />);

    const tiles = await screen.findAllByLabelText(/Tile \d+,\d+: open floor/);
    expect(tiles.length).toBeGreaterThan(0);
    fireEvent.click(tiles[0]);
    // give any (erroneous) sheet open a chance to appear
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(screen.queryByTestId("tile-action-sheet")).toBeNull();
  });
});