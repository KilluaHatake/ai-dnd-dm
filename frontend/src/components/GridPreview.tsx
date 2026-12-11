/**
 * GridPreview — DOM grid render (v1 cut of plan §11; no PixiJS, text-first).
 * Fog of war (unrevealed tiles), walls, reachable-tile highlights, party +
 * visible-entity tokens, and latest delta badges. When `onTileTap` is set,
 * every tile becomes a ≥44px touch/keyboard button and taps route to the V6
 * TileActionSheet; without it the grid is display-only (host TV view).
 */
import type { DeltaBadge, GridSnapshot, PartyMemberHUD, Point } from "../types/protocol";

export interface GridPreviewProps {
  grid: GridSnapshot | null;
  party: PartyMemberHUD[];
  reachableTiles: Point[];
  badges: DeltaBadge[];
  /** When set, tiles become ≥44px buttons and taps route here (V6 action sheet). */
  onTileTap?: (point: Point) => void;
  /** Tile selected for the action sheet (highlight ring); null/undefined → none. */
  selectedTile?: Point | null;
}

interface TokenMark {
  label: string;
  color: string;
  title: string;
  hostile: boolean;
}

export function GridPreview({ grid, party, reachableTiles, badges, onTileTap, selectedTile }: GridPreviewProps) {
  if (!grid) {
    return (
      <p
        className="rounded-md border border-dashed border-zinc-700 p-3 text-sm text-zinc-500"
        role="status"
        data-testid="grid-placeholder"
      >
        Awaiting world generation…
      </p>
    );
  }

  const width = grid.tiles.reduce((m, t) => Math.max(m, t.x + 1), 0);
  const height = grid.tiles.reduce((m, t) => Math.max(m, t.y + 1), 0);
  const tileAt = new Map(grid.tiles.map((t) => [`${t.x},${t.y}`, t]));
  const reachable = new Set(reachableTiles.map((p) => `${p.x},${p.y}`));
  const badgesAt = new Map<string, DeltaBadge[]>();
  for (const badge of badges) {
    const key = `${badge.target_x},${badge.target_y}`;
    const list = badgesAt.get(key);
    if (list) list.push(badge);
    else badgesAt.set(key, [badge]);
  }

  const tokens = new Map<string, TokenMark>();
  for (const entity of grid.entities) {
    if (!entity.is_alive || entity.is_hidden) continue; // FoW: hidden enemies stay hidden
    tokens.set(`${entity.x},${entity.y}`, {
      label: entity.name.slice(0, 1).toUpperCase(),
      color: entity.is_hostile ? "#dc2626" : "#38bdf8",
      title: `${entity.name} (${entity.kind})`,
      hostile: entity.is_hostile,
    });
  }
  for (const member of party) {
    tokens.set(`${member.pos_x},${member.pos_y}`, {
      label: member.name.slice(0, 1).toUpperCase(),
      color: member.token_color || "#eab308",
      title: `${member.name} — ${member.char_class} ${member.level}`,
      hostile: false,
    });
  }

  const cells = [];
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      const tile = tileAt.get(`${x},${y}`);
      const key = `${x},${y}`;
      const revealed = tile?.revealed ?? false;
      const walkable = tile?.walkable ?? true;
      const isReachable = reachable.has(key);
      const token = revealed ? tokens.get(key) : undefined;
      const cellBadges = revealed ? (badgesAt.get(key) ?? []) : [];

      let surface = "bg-zinc-900"; // unrevealed fog
      if (revealed) surface = walkable ? "bg-zinc-950" : "bg-zinc-700";
      if (revealed && isReachable) surface += " bg-amber-400/10 outline outline-1 -outline-offset-1 outline-amber-400/50";

      const stateLabel = !revealed ? "unexplored" : walkable ? "open floor" : "wall";
      const cellContent = (
        <>
          {!revealed && <span className="text-[10px] text-zinc-700 select-none">?</span>}
          {token && (
            <span
              title={token.title}
              className={`flex h-6 w-6 items-center justify-center text-[11px] font-bold text-zinc-950 ${
                token.hostile ? "rotate-45 rounded-[2px]" : "rounded-full"
              }`}
              style={{ backgroundColor: token.color }}
            >
              <span className={token.hostile ? "-rotate-45" : ""}>{token.label}</span>
            </span>
          )}
          {cellBadges.length > 0 && (
            <span className="absolute -top-1 right-0 rounded bg-zinc-900/90 px-0.5 text-[9px] font-semibold text-amber-300">
              {cellBadges.map((b) => b.label).join(" ")}
            </span>
          )}
        </>
      );

      const selected = selectedTile != null && selectedTile.x === x && selectedTile.y === y;
      const tileClasses = `relative flex aspect-square min-w-11 items-center justify-center ${surface}${
        selected ? " outline outline-2 -outline-offset-2 outline-amber-300" : ""
      }`;
      const tileLabel = `Tile ${x},${y}: ${stateLabel}${token ? `, ${token.title}` : ""}`;

      if (onTileTap) {
        cells.push(
          <button
            key={key}
            type="button"
            aria-label={tileLabel}
            data-tile-x={x}
            data-tile-y={y}
            data-reachable={isReachable ? "true" : undefined}
            onClick={() => onTileTap({ x, y })}
            className={`${tileClasses} cursor-pointer`}
          >
            {cellContent}
          </button>,
        );
      } else {
        cells.push(
          <div key={key} aria-label={tileLabel} data-reachable={isReachable ? "true" : undefined} className={tileClasses}>
            {cellContent}
          </div>,
        );
      }
    }
  }

  return (
    <div className="overflow-x-auto" data-testid="grid-preview">
      <div
        role="group"
        aria-label={`Battle grid ${width}×${height}`}
        className="grid gap-px rounded-md bg-zinc-800 p-px"
        style={{ gridTemplateColumns: `repeat(${width}, minmax(2.75rem, 1fr))` }}
      >
        {cells}
      </div>
    </div>
  );
}