/**
 * TileActionSheet — contextual actions for a tapped grid tile (plan §11
 * mobile controller: "tap destination tile, pick contextual action").
 *
 * Gating reads the socket store (frozen contract carries no action policy —
 * the server validates on receipt):
 *  - Move:     tile in grid_update.reachable_tiles + walkable +
 *              phase === COLLECTING_ACTIONS.
 *  - Interact: tile holds an interactable + tile revealed + COLLECTING_ACTIONS.
 *  - Attack:   tile holds a living, non-hidden, hostile entity + revealed +
 *              orthogonally adjacent to the player's own token + COLLECTING_ACTIONS.
 * Outside the action window every action is disabled with a visible hint.
 *
 * SAFETY: all tile/entity/interactable names render as text nodes only.
 */
import { useEffect, useRef } from "react";
import type {
  GamePhase,
  GridEntityPublic,
  GridTile,
  InteractablePublic,
  PartyMemberHUD,
  Point,
} from "../types/protocol";

export type TileAction =
  | { kind: "move"; point: Point }
  | { kind: "interact"; interactableId: string; label: string }
  | { kind: "attack"; entityId: string; label: string };

export interface TileActionSheetProps {
  /** selected tile; null → the sheet is closed and renders nothing. */
  point: Point | null;
  /** tile record at `point` (from the grid snapshot), if any. */
  tile: GridTile | null;
  entities: GridEntityPublic[];
  interactables: InteractablePublic[];
  party: PartyMemberHUD[];
  /** the local player's character (adjacency reference). */
  characterId: string | null;
  reachableTiles: Point[];
  phase: GamePhase | null;
  onChoose: (action: TileAction) => void;
  onClose: () => void;
}

const ACTIONS_OPEN: GamePhase = "COLLECTING_ACTIONS";

/** Orthogonal adjacency (melee reach = 1 tile). */
function isAdjacent(a: Point, b: Point): boolean {
  return Math.abs(a.x - b.x) + Math.abs(a.y - b.y) === 1;
}

export function TileActionSheet({
  point,
  tile,
  entities,
  interactables,
  party,
  characterId,
  reachableTiles,
  phase,
  onChoose,
  onClose,
}: TileActionSheetProps) {
  const sheetRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (point) sheetRef.current?.focus();
  }, [point]);

  useEffect(() => {
    if (!point) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [point, onClose]);

  if (!point) return null;

  const actionsOpen = phase === ACTIONS_OPEN;
  const walkable = tile?.walkable ?? false;
  const revealed = tile?.revealed ?? false;
  const reachable = reachableTiles.some((p) => p.x === point.x && p.y === point.y);
  const canMove = actionsOpen && walkable && reachable;

  const entity = entities.find(
    (e) => e.x === point.x && e.y === point.y && e.is_alive && !e.is_hidden,
  );
  const interactable = interactables.find((i) => i.x === point.x && i.y === point.y);
  const me = characterId ? party.find((m) => m.character_id === characterId) : undefined;
  const adjacent = me ? isAdjacent({ x: me.pos_x, y: me.pos_y }, point) : false;
  const canInteract = actionsOpen && revealed && Boolean(interactable);
  const canAttack = actionsOpen && revealed && Boolean(entity?.is_hostile) && adjacent;

  const moveHint = !actionsOpen
    ? "Locked until COLLECTING_ACTIONS"
    : !walkable
      ? "A wall blocks this tile"
      : "Not in reachable tiles";
  const interactHint = !interactable
    ? "Nothing to interact with here"
    : !revealed
      ? "Tile not revealed"
      : !actionsOpen
        ? "Locked until COLLECTING_ACTIONS"
        : "";
  const attackHint = !entity
    ? "No enemy in reach here"
    : !adjacent
      ? "Move adjacent to attack"
      : !revealed
        ? "Tile not revealed"
        : !actionsOpen
          ? "Locked until COLLECTING_ACTIONS"
          : "";

  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center sm:items-center">
      <div className="absolute inset-0 bg-zinc-950/70" onClick={onClose} aria-hidden data-testid="sheet-backdrop" />
      <div
        ref={sheetRef}
        role="dialog"
        aria-modal="true"
        aria-label={`Tile ${point.x},${point.y} actions`}
        data-testid="tile-action-sheet"
        tabIndex={-1}
        className="relative z-10 w-full max-w-md rounded-t-xl border border-zinc-700 bg-zinc-900 p-3 shadow-xl outline-none sm:rounded-xl"
      >
        <div className="mb-2 flex items-start justify-between gap-2">
          <div className="min-w-0">
            <h2 className="text-sm font-bold text-amber-300">
              Tile ({point.x}, {point.y})
            </h2>
            <p className="truncate text-xs text-zinc-400" data-testid="sheet-tile-summary">
              {!revealed ? "Unexplored" : walkable ? "Open floor" : "Wall"}
              {entity ? ` · ${entity.name}${entity.is_hostile ? " (hostile)" : ""}` : ""}
              {interactable ? ` · ${interactable.name} [${interactable.state}]` : ""}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            data-testid="sheet-close"
            aria-label="Close tile actions"
            className="min-h-11 min-w-11 shrink-0 rounded text-sm text-zinc-400 hover:text-zinc-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-amber-300"
          >
            ✕
          </button>
        </div>

        {!actionsOpen && (
          <p
            className="mb-2 rounded border border-zinc-700 bg-zinc-950 px-2 py-1 text-xs text-zinc-400"
            role="status"
            data-testid="sheet-window-hint"
          >
            Actions open when the action window opens (COLLECTING_ACTIONS).
          </p>
        )}

        <div className="space-y-2">
          <button
            type="button"
            data-testid="action-move"
            disabled={!canMove}
            onClick={() => onChoose({ kind: "move", point })}
            className="w-full rounded border border-amber-500/50 bg-amber-500/10 px-3 py-2 text-left text-sm font-semibold text-amber-200 hover:bg-amber-500/20 focus:outline-none focus-visible:ring-2 focus-visible:ring-amber-300 disabled:cursor-not-allowed disabled:opacity-40"
            style={{ minHeight: 44 }}
          >
            Move here
            {!canMove && <span className="block text-[10px] font-normal text-zinc-500">{moveHint}</span>}
          </button>

          <button
            type="button"
            data-testid="action-interact"
            disabled={!canInteract}
            onClick={() =>
              interactable &&
              onChoose({ kind: "interact", interactableId: interactable.interactable_id, label: interactable.name })
            }
            className="w-full rounded border border-sky-500/50 bg-sky-500/10 px-3 py-2 text-left text-sm font-semibold text-sky-200 hover:bg-sky-500/20 focus:outline-none focus-visible:ring-2 focus-visible:ring-sky-300 disabled:cursor-not-allowed disabled:opacity-40"
            style={{ minHeight: 44 }}
          >
            Interact{interactable ? `: ${interactable.name}` : ""}
            {!canInteract && interactHint && (
              <span className="block text-[10px] font-normal text-zinc-500">{interactHint}</span>
            )}
          </button>

          <button
            type="button"
            data-testid="action-attack"
            disabled={!canAttack}
            onClick={() => entity && onChoose({ kind: "attack", entityId: entity.entity_id, label: entity.name })}
            className="w-full rounded border border-red-500/50 bg-red-500/10 px-3 py-2 text-left text-sm font-semibold text-red-200 hover:bg-red-500/20 focus:outline-none focus-visible:ring-2 focus-visible:ring-red-300 disabled:cursor-not-allowed disabled:opacity-40"
            style={{ minHeight: 44 }}
          >
            Attack{entity ? `: ${entity.name}` : ""}
            {!canAttack && attackHint && (
              <span className="block text-[10px] font-normal text-zinc-500">{attackHint}</span>
            )}
          </button>
        </div>
      </div>
    </div>
  );
}
