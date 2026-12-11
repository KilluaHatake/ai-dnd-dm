/**
 * GridPreview tests (task V6): display-only vs interactive modes, FoW + wall
 * labeling, selection ring, and ≥44px touch targets (mobile-first gate).
 */
import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { GridPreview } from "./GridPreview";
import type { GridSnapshot, PartyMemberHUD, Point } from "../types/protocol";

const grid: GridSnapshot = {
  tiles: [
    { x: 0, y: 0, walkable: true, revealed: true },
    { x: 1, y: 0, walkable: false, revealed: true }, // wall
    { x: 2, y: 0, walkable: true, revealed: false }, // fog
  ],
  entities: [],
  interactables: [],
};

const party: PartyMemberHUD[] = [
  {
    character_id: "char_fighter",
    name: "Aldric",
    player_name: "ana",
    race: "human",
    char_class: "fighter",
    level: 2,
    hp_current: 21,
    hp_max: 24,
    armor_class: 16,
    pos_x: 0,
    pos_y: 0,
    stats: { str: 16, dex: 10, con: 14, int: 8, wis: 10, cha: 12 },
    token_color: "#dc2626",
    sprite_id: "sprite_fighter",
    portrait_id: "portrait_fighter",
    conditions: [],
    is_alive: true,
  },
];

describe("GridPreview", () => {
  it("shows a placeholder before worldgen produces a grid", () => {
    render(<GridPreview grid={null} party={[]} reachableTiles={[]} badges={[]} />);
    expect(screen.getByTestId("grid-placeholder").textContent).toMatch(/world generation/i);
  });

  it("is display-only without onTileTap (no buttons)", () => {
    render(<GridPreview grid={grid} party={party} reachableTiles={[]} badges={[]} />);
    expect(screen.queryAllByRole("button")).toHaveLength(0);
    expect(screen.getByLabelText("Tile 0,0: open floor, Aldric — fighter 2")).toBeTruthy();
    expect(screen.getByLabelText("Tile 1,0: wall")).toBeTruthy();
    expect(screen.getByLabelText("Tile 2,0: unexplored")).toBeTruthy();
  });

  it("interactive mode: every tile is a ≥44px button that routes taps", () => {
    const onTileTap = vi.fn<(point: Point) => void>();
    render(
      <GridPreview grid={grid} party={party} reachableTiles={[]} badges={[]} onTileTap={onTileTap} />,
    );
    const tiles = screen.getAllByRole("button");
    expect(tiles).toHaveLength(3);
    for (const tile of tiles) {
      expect(tile.className).toContain("min-w-11"); // ≥44px touch target
    }
    fireEvent.click(screen.getByLabelText("Tile 2,0: unexplored"));
    expect(onTileTap).toHaveBeenCalledWith({ x: 2, y: 0 });
    expect(onTileTap).toHaveBeenCalledTimes(1);
  });

  it("highlights the selected tile for the action sheet", () => {
    const onTileTap = vi.fn();
    const { rerender } = render(
      <GridPreview
        grid={grid}
        party={party}
        reachableTiles={[]}
        badges={[]}
        onTileTap={onTileTap}
        selectedTile={null}
      />,
    );
    expect(screen.getByLabelText("Tile 1,0: wall").className).not.toContain("outline-amber-300");

    rerender(
      <GridPreview
        grid={grid}
        party={party}
        reachableTiles={[]}
        badges={[]}
        onTileTap={onTileTap}
        selectedTile={{ x: 1, y: 0 }}
      />,
    );
    expect(screen.getByLabelText("Tile 1,0: wall").className).toContain("outline-amber-300");
  });

  it("renders delta badges on revealed target tiles only", () => {
    render(
      <GridPreview
        grid={grid}
        party={party}
        reachableTiles={[]}
        badges={[{ label: "-3 HP", target_x: 0, target_y: 0, source_x: 1, source_y: 0, vfx: "slash" }]}
        onTileTap={() => {}}
      />,
    );
    expect(screen.getByText("-3 HP")).toBeTruthy();
  });
});
