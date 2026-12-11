/**
 * TileActionSheet tests (task V6): the sheet gates every action on the frozen
 * contract's reachable/adjacent/phase state and emits TileAction payloads.
 * Names render as text nodes only (no HTML injection).
 */
import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { TileActionSheet, type TileAction } from "./TileActionSheet";
import type {
  GamePhase,
  GridEntityPublic,
  GridTile,
  InteractablePublic,
  PartyMemberHUD,
  Point,
} from "../types/protocol";

const POINT: Point = { x: 3, y: 5 };

const makeTile = (x: number, y: number, walkable = true, revealed = true): GridTile => ({
  x,
  y,
  walkable,
  revealed,
});

const makeEnemy = (x: number, y: number, overrides: Partial<GridEntityPublic> = {}): GridEntityPublic => ({
  entity_id: "ent_goblin_1",
  name: "Cellar goblin",
  kind: "enemy",
  x,
  y,
  hp_current: 7,
  hp_max: 7,
  sprite_id: "sprite_goblin",
  is_hostile: true,
  is_alive: true,
  is_hidden: false,
  ...overrides,
});

const WELL: InteractablePublic = {
  interactable_id: "int_well",
  name: "Old well",
  state: "displaced",
  x: POINT.x,
  y: POINT.y,
};

const ALDRIC: PartyMemberHUD = {
  character_id: "char_fighter",
  name: "Aldric",
  player_name: "ana",
  race: "human",
  char_class: "fighter",
  level: 2,
  hp_current: 21,
  hp_max: 24,
  armor_class: 16,
  pos_x: 3,
  pos_y: 4,
  stats: { str: 16, dex: 10, con: 14, int: 8, wis: 10, cha: 12 },
  token_color: "#dc2626",
  sprite_id: "sprite_fighter",
  portrait_id: "portrait_fighter",
  conditions: [],
  is_alive: true,
};

interface SheetOverrides {
  point?: Point | null;
  tile?: GridTile | null;
  entities?: GridEntityPublic[];
  interactables?: InteractablePublic[];
  party?: PartyMemberHUD[];
  characterId?: string | null;
  reachableTiles?: Point[];
  phase?: GamePhase | null;
}

function renderSheet(overrides: SheetOverrides = {}) {
  const onChoose = vi.fn<(action: TileAction) => void>();
  const onClose = vi.fn<() => void>();
  const props = {
    point: POINT,
    tile: makeTile(POINT.x, POINT.y),
    entities: [],
    interactables: [],
    party: [ALDRIC],
    characterId: "char_fighter",
    reachableTiles: [POINT],
    phase: "COLLECTING_ACTIONS" as GamePhase | null,
    onChoose,
    onClose,
    ...overrides,
  };
  render(<TileActionSheet {...props} />);
  return { onChoose, onClose };
}

describe("TileActionSheet", () => {
  it("renders nothing when no tile is selected", () => {
    const { container } = render(
      <TileActionSheet
        point={null}
        tile={null}
        entities={[]}
        interactables={[]}
        party={[]}
        characterId={null}
        reachableTiles={[]}
        phase="COLLECTING_ACTIONS"
        onChoose={() => {}}
        onClose={() => {}}
      />,
    );
    expect(container.innerHTML).toBe("");
  });

  describe("Move gating", () => {
    it("enables on a reachable, walkable tile inside COLLECTING_ACTIONS", () => {
      const { onChoose } = renderSheet();
      const move = screen.getByTestId("action-move") as HTMLButtonElement;
      expect(move.disabled).toBe(false);
      fireEvent.click(move);
      expect(onChoose).toHaveBeenCalledWith({ kind: "move", point: POINT });
    });

    it("disables with a hint when the tile is not reachable", () => {
      renderSheet({ reachableTiles: [{ x: 0, y: 0 }] });
      const move = screen.getByTestId("action-move") as HTMLButtonElement;
      expect(move.disabled).toBe(true);
      expect(move.textContent).toContain("Not in reachable tiles");
    });

    it("disables with a hint on a wall tile", () => {
      renderSheet({ tile: makeTile(POINT.x, POINT.y, false) });
      const move = screen.getByTestId("action-move") as HTMLButtonElement;
      expect(move.disabled).toBe(true);
      expect(move.textContent).toContain("A wall blocks this tile");
    });

    it("disables every action outside COLLECTING_ACTIONS with a visible hint", () => {
      renderSheet({ phase: "NARRATING" });
      expect(screen.getByTestId("sheet-window-hint").textContent).toContain("COLLECTING_ACTIONS");
      for (const id of ["action-move", "action-interact", "action-attack"]) {
        expect((screen.getByTestId(id) as HTMLButtonElement).disabled).toBe(true);
      }
    });
  });

  describe("Interact gating", () => {
    it("enables on a revealed interactable and emits its id + label", () => {
      const { onChoose } = renderSheet({ interactables: [WELL] });
      const interact = screen.getByTestId("action-interact") as HTMLButtonElement;
      expect(interact.disabled).toBe(false);
      expect(interact.textContent).toContain("Old well");
      fireEvent.click(interact);
      expect(onChoose).toHaveBeenCalledWith({ kind: "interact", interactableId: "int_well", label: "Old well" });
    });

    it("disables on an unrevealed tile", () => {
      renderSheet({ tile: makeTile(POINT.x, POINT.y, true, false), interactables: [WELL] });
      const interact = screen.getByTestId("action-interact") as HTMLButtonElement;
      expect(interact.disabled).toBe(true);
      expect(interact.textContent).toContain("Tile not revealed");
    });

    it("disables when nothing is interactable here", () => {
      renderSheet();
      const interact = screen.getByTestId("action-interact") as HTMLButtonElement;
      expect(interact.disabled).toBe(true);
      expect(interact.textContent).toContain("Nothing to interact with");
    });
  });

  describe("Attack gating", () => {
    it("enables on a living, revealed, hostile entity orthogonally adjacent to me", () => {
      // Aldric at (3,4); enemy on the tapped tile (3,3) → adjacent.
      const enemy = makeEnemy(3, 3);
      const { onChoose } = renderSheet({
        point: { x: 3, y: 3 },
        tile: makeTile(3, 3),
        entities: [enemy],
        reachableTiles: [{ x: 3, y: 3 }],
      });
      const attack = screen.getByTestId("action-attack") as HTMLButtonElement;
      expect(attack.disabled).toBe(false);
      expect(attack.textContent).toContain("Cellar goblin");
      fireEvent.click(attack);
      expect(onChoose).toHaveBeenCalledWith({
        kind: "attack",
        entityId: "ent_goblin_1",
        label: "Cellar goblin",
      });
    });

    it("disables with a hint when not adjacent", () => {
      renderSheet({
        point: { x: 5, y: 5 },
        tile: makeTile(5, 5),
        entities: [makeEnemy(5, 5)],
        reachableTiles: [{ x: 5, y: 5 }],
      });
      const attack = screen.getByTestId("action-attack") as HTMLButtonElement;
      expect(attack.disabled).toBe(true);
      expect(attack.textContent).toContain("Move adjacent to attack");
    });

    it("treats hidden enemies as absent (FoW)", () => {
      renderSheet({
        point: { x: 3, y: 3 },
        tile: makeTile(3, 3),
        entities: [makeEnemy(3, 3, { is_hidden: true })],
      });
      const attack = screen.getByTestId("action-attack") as HTMLButtonElement;
      expect(attack.disabled).toBe(true);
      expect(attack.textContent).toContain("No enemy in reach");
    });
  });

  it("closes via ✕, backdrop click, and Escape", () => {
    const { onClose } = renderSheet();
    fireEvent.click(screen.getByTestId("sheet-close"));
    expect(onClose).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByTestId("sheet-backdrop"));
    expect(onClose).toHaveBeenCalledTimes(2);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(3);
  });

  it("renders names as plain text — hostile markup is never parsed as HTML", () => {
    const evil: InteractablePublic = {
      interactable_id: "int_evil",
      name: '<img src=x onerror="window.__pwned=1">',
      state: "cursed",
      x: POINT.x,
      y: POINT.y,
    };
    renderSheet({ interactables: [evil] });
    expect(screen.getByTestId("sheet-tile-summary").textContent).toContain("<img src=x");
    expect(screen.queryByTestId("tile-action-sheet")?.querySelector("img")).toBeNull();
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
  });
});
