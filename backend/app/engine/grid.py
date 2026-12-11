"""Tactical & exploration grid engine — plan §6 (V2 / milestone M2).

Python owns all 2D coordinates, wall collisions and Fog of War:

1. ``generate_location_grid`` — procedural, seed-DETERMINISTIC room/grid
   generation with guaranteed-reachable party spawns, exit tiles, 2–4
   interactables (chest/item/trap/shrine) and grid_entities (NPCs + creatures).
2. ``get_reachable_tiles`` — BFS up to ``move_range``, blocking walls, water
   and hostile tokens (plan §6.2).
3. ``resolve_player_movement`` — pre-Pass-1 deterministic movement: steps each
   player along their BFS path, reveals FoW (``DEFAULT_VISION_RADIUS=2``
   euclidean disc), halts early on hidden-trap tiles or ambush line-of-sight,
   and validates adjacency/range to targeted interactables/enemies (§6.3, §8
   ADJUDICATING-phase movement semantics).
4. ``build_spatial_digest`` — a ~250-token text summary of movement,
   discoveries and distances for Pass 1 instead of raw 100-cell JSON (§6.4).

PURITY / OWNERSHIP:
* No DB writes, no LLM calls, no WS (V1 owns persistence, V5 the hub).
* Row shapes below mirror plan §4A so V1 repositories can persist them
  directly: ``TileRow.to_dict()`` → ``locations.grid_tiles_json`` (superset of
  the frozen ``GridTile`` wire fields), ``InteractableRow.to_dict()`` →
  ``locations.interactables_json``, ``GridEntityRow.to_dict()`` →
  ``grid_entities`` columns (V1 stamps ``campaign_id``/``location_id`` and
  coerces bools to INTEGER / ``conditions`` to ``conditions_json``), and
  ``FoWState.to_state_flags()`` → ``locations.state_flags_json`` (per-player
  revealed-tile sets; the tile-level ``revealed`` flag is the party-wide
  union). ``persistence_bundle()`` assembles the whole shape incl.
  ``locations.discovered``.
* Entity ids are deterministic placeholders (``ent_{seed}_{i}`` etc.) so
  generation is reproducible; V1 may re-key with UUIDs at insert time.
* The FROZEN wire types in ``app.ws.protocol`` are reused READ-ONLY via the
  ``*_to_protocol`` projections (no drift; the contract is not edited here).
* Creature/NPC defaults are SRD-approximate placeholders until V3/V7
  ``srd_lookup`` supplies CR-matched ``CreatureSpec``s (plan §9 Pass 0).
"""

from __future__ import annotations

import itertools
import math
import random
from collections import deque
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.ws.protocol import GridEntityPublic, GridTile, InteractablePublic

__all__ = [
    "DEFAULT_GRID_HEIGHT",
    "DEFAULT_GRID_WIDTH",
    "DEFAULT_MOVE_RANGE",
    "DEFAULT_VISION_RADIUS",
    "DIGEST_CHAR_BUDGET",
    "TILE_WALKABLE",
    "CreatureSpec",
    "EntityKind",
    "FoWState",
    "GridEntityRow",
    "GridGenerationError",
    "InteractableKind",
    "InteractableRow",
    "LocationGrid",
    "MovementOrder",
    "MovementResult",
    "MovementStatus",
    "NpcSpec",
    "TileKind",
    "TileRow",
    "build_spatial_digest",
    "entity_to_protocol",
    "find_path",
    "generate_location_grid",
    "get_reachable_tiles",
    "has_line_of_sight",
    "interactable_to_protocol",
    "resolve_player_movement",
    "tile_to_protocol",
]

#: A grid coordinate. The engine uses plain tuples everywhere; the frozen
#: protocol ``Point`` is only constructed at the WS boundary (V5).
Point = tuple[int, int]

# ---------------------------------------------------------------------------
# Constants (plan §6; DEFAULT_VISION_RADIUS mirrors app.config.Settings)
# ---------------------------------------------------------------------------

DEFAULT_GRID_WIDTH: int = 10
DEFAULT_GRID_HEIGHT: int = 10
#: FoW vision disc radius in tiles (euclidean: dx² + dy² <= radius²).
DEFAULT_VISION_RADIUS: int = 2
#: Fallback per-turn movement allowance when a character supplies none.
DEFAULT_MOVE_RANGE: int = 4
#: ~250 tokens at ~4 chars/token (plan §6.4 Spatial Digest budget).
DIGEST_CHAR_BUDGET: int = 1000

TileKind = Literal["floor", "wall", "water", "exit"]
InteractableKind = Literal["chest", "item", "trap", "shrine"]
EntityKind = Literal["enemy", "npc"]
MovementStatus = Literal[
    "moved",
    "no_move",
    "halted_trap",
    "ambush",
    "rejected_bounds",
    "rejected_no_path",
    "rejected_occupied",
    "rejected_target_missing",
    "rejected_target_dead",
    "rejected_target_unreachable",
    "rejected_target_out_of_range",
]

#: Tile kind → passability (plan §6.2: walls and water block BFS).
TILE_WALKABLE: Mapping[TileKind, bool] = {
    "floor": True,
    "wall": False,
    "water": False,
    "exit": True,
}

#: Statuses after which a player's final tile counts as claimed (occupied).
_CLAIMED_STATUSES = frozenset({"moved", "no_move", "halted_trap", "ambush"})


class GridGenerationError(RuntimeError):
    """Procedural generation could not satisfy its invariants (retry budget)."""


# ---------------------------------------------------------------------------
# Row shapes (persistence targets — plan §4A)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class TileRow:
    """One grid cell. Row shape for ``locations.grid_tiles_json``.

    Superset of the frozen wire ``GridTile`` (x/y/walkable/revealed); ``kind``
    and the id links are server-side extras. ``revealed`` is the PARTY-WIDE
    union of the per-player FoW sets (kept in ``state_flags_json``).
    """

    x: int
    y: int
    kind: TileKind = "floor"
    walkable: bool = True
    revealed: bool = False
    #: Set when a hidden trap sits on this tile (interactable id).
    hidden_trap_id: str | None = None
    #: Set when an interactable occupies this tile (interactable id).
    interactable_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": self.x,
            "y": self.y,
            "kind": self.kind,
            "walkable": self.walkable,
            "revealed": self.revealed,
            "hidden_trap_id": self.hidden_trap_id,
            "interactable_id": self.interactable_id,
        }


@dataclass(slots=True)
class InteractableRow:
    """One interactable object. Row shape for ``locations.interactables_json``.

    ``state`` is free-form on the wire (frozen ``InteractablePublic.state``);
    engine conventions: ``pristine`` → ``triggered``/``looted``/``disarmed``
    for traps/chests, driven by Pass-1 ``interactable_update`` mutations.
    """

    interactable_id: str
    kind: InteractableKind
    name: str
    x: int
    y: int
    state: str = "pristine"
    #: Traps start hidden+armed; revealed when triggered (or disarmed).
    is_hidden: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "interactable_id": self.interactable_id,
            "kind": self.kind,
            "name": self.name,
            "state": self.state,
            "x": self.x,
            "y": self.y,
            "is_hidden": self.is_hidden,
        }


@dataclass(slots=True)
class GridEntityRow:
    """One NPC/creature token. Row shape for ``grid_entities`` (plan §4A).

    Field names mirror the DDL columns (``pos_x``/``pos_y``, ``is_hostile``,
    ...). V1 stamps ``id`` (from ``entity_id``), ``campaign_id`` and
    ``location_id`` at insert and coerces bools → INTEGER / ``conditions`` →
    ``conditions_json``.
    """

    entity_id: str
    kind: EntityKind
    name: str
    pos_x: int
    pos_y: int
    hp_current: int
    hp_max: int
    armor_class: int = 12
    srd_slug: str | None = None
    npc_id: str | None = None
    sprite_id: str = "monster_goblin"
    is_hostile: bool = True
    is_hidden: bool = False
    is_alive: bool = True
    conditions: list[str] = field(default_factory=list)

    @property
    def x(self) -> int:
        return self.pos_x

    @property
    def y(self) -> int:
        return self.pos_y

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "kind": self.kind,
            "srd_slug": self.srd_slug,
            "npc_id": self.npc_id,
            "name": self.name,
            "sprite_id": self.sprite_id,
            "pos_x": self.pos_x,
            "pos_y": self.pos_y,
            "hp_current": self.hp_current,
            "hp_max": self.hp_max,
            "armor_class": self.armor_class,
            "is_hostile": self.is_hostile,
            "is_hidden": self.is_hidden,
            "is_alive": self.is_alive,
            "conditions": list(self.conditions),
        }


@dataclass(frozen=True, slots=True)
class CreatureSpec:
    """Creature template for generation. V7 worldgen supplies these from
    content.db (CR-matched srd_lookup); the defaults below are SRD-approximate
    placeholders so generation works standalone (V2 scope)."""

    name: str
    srd_slug: str | None = None
    hp: int = 7
    armor_class: int = 12
    sprite_id: str | None = None
    is_hostile: bool = True

    def resolved_sprite_id(self) -> str:
        if self.sprite_id:
            return self.sprite_id
        if self.srd_slug:
            return f"monster_{self.srd_slug}"
        return "monster_goblin"


@dataclass(frozen=True, slots=True)
class NpcSpec:
    """Friendly-NPC template (grid_entities rows with ``kind="npc"``)."""

    name: str
    npc_id: str | None = None
    hp: int = 4
    armor_class: int = 10
    sprite_id: str = "npc_villager"


# ---------------------------------------------------------------------------
# Fog of War
# ---------------------------------------------------------------------------


@dataclass
class FoWState:
    """Per-player revealed-tile sets (plan §6 FoW). Serialized into
    ``locations.state_flags_json`` as ``{"fow_revealed": {char_id: ["x,y"]}}``
    so V1 can persist it without schema changes."""

    revealed: dict[str, set[Point]] = field(default_factory=dict)

    def is_revealed(self, character_id: str, point: Point) -> bool:
        return point in self.revealed.get(character_id, frozenset())

    def revealed_for(self, character_id: str) -> set[Point]:
        return set(self.revealed.get(character_id, frozenset()))

    def union(self) -> set[Point]:
        """Party-wide revealed set (feeds ``TileRow.revealed`` / host view)."""
        out: set[Point] = set()
        for pts in self.revealed.values():
            out |= pts
        return out

    def to_state_flags(self) -> dict[str, Any]:
        return {
            "fow_revealed": {
                cid: [f"{x},{y}" for x, y in sorted(pts)]
                for cid, pts in sorted(self.revealed.items())
            }
        }

    @classmethod
    def from_state_flags(cls, flags: Mapping[str, Any]) -> FoWState:
        raw = flags.get("fow_revealed", {}) if flags else {}
        state = cls()
        for cid, items in raw.items():
            pts: set[Point] = set()
            for item in items:
                x_s, _, y_s = str(item).partition(",")
                pts.add((int(x_s), int(y_s)))
            state.revealed[str(cid)] = pts
        return state




# ---------------------------------------------------------------------------
# The grid
# ---------------------------------------------------------------------------


class LocationGrid:
    """A generated (or hand-built) location grid: tiles, tokens, interactables,
    spawns, exits and per-player FoW. Pure in-memory engine state."""

    def __init__(
        self,
        width: int = DEFAULT_GRID_WIDTH,
        height: int = DEFAULT_GRID_HEIGHT,
        biome: str = "dungeon",
        seed: int = 0,
        fill: TileKind = "floor",
    ) -> None:
        if width < 1 or height < 1:
            raise ValueError(f"grid dimensions must be >= 1, got {width}x{height}")
        if fill not in TILE_WALKABLE:
            raise ValueError(f"unknown tile kind {fill!r}")
        self.width = width
        self.height = height
        self.biome = biome
        self.seed = seed
        self.tiles: list[TileRow] = [
            TileRow(x=x, y=y, kind=fill, walkable=TILE_WALKABLE[fill])
            for y in range(height)
            for x in range(width)
        ]
        self.spawns: list[Point] = []
        self.exits: list[Point] = []
        self.interactables: list[InteractableRow] = []
        self.entities: list[GridEntityRow] = []
        self.fow = FoWState()

    # -- geometry ------------------------------------------------------------

    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.width and 0 <= y < self.height

    def tile_at(self, x: int, y: int) -> TileRow:
        if not self.in_bounds(x, y):
            raise IndexError(f"tile ({x},{y}) out of bounds ({self.width}x{self.height})")
        return self.tiles[y * self.width + x]

    def set_kind(self, x: int, y: int, kind: TileKind) -> None:
        if kind not in TILE_WALKABLE:
            raise ValueError(f"unknown tile kind {kind!r}")
        tile = self.tile_at(x, y)
        tile.kind = kind
        tile.walkable = TILE_WALKABLE[kind]

    def is_walkable(self, x: int, y: int) -> bool:
        return self.in_bounds(x, y) and self.tile_at(x, y).walkable

    def neighbors4(self, x: int, y: int) -> list[Point]:
        """In-bounds orthogonal neighbours (deterministic order)."""
        out: list[Point] = []
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if self.in_bounds(nx, ny):
                out.append((nx, ny))
        return out

    # -- occupancy -------------------------------------------------------------

    def entity_at(self, x: int, y: int, living_only: bool = True) -> GridEntityRow | None:
        for ent in self.entities:
            if (ent.pos_x, ent.pos_y) == (x, y) and (ent.is_alive or not living_only):
                return ent
        return None

    def living_entity_tiles(self) -> set[Point]:
        return {(e.pos_x, e.pos_y) for e in self.entities if e.is_alive}

    def hostile_blocking_tiles(self) -> set[Point]:
        """Tokens that block BFS movement (plan §6.2: hostile tokens only)."""
        return {(e.pos_x, e.pos_y) for e in self.entities if e.is_alive and e.is_hostile}

    def interactable_at(self, x: int, y: int) -> InteractableRow | None:
        for row in self.interactables:
            if (row.x, row.y) == (x, y):
                return row
        return None

    # -- mutation helpers (generation + tests + V5 entity moves) ---------------

    def add_entity(self, row: GridEntityRow) -> None:
        if not self.in_bounds(row.pos_x, row.pos_y):
            raise ValueError(f"entity {row.entity_id} out of bounds")
        self.entities.append(row)

    def add_interactable(self, row: InteractableRow) -> None:
        if not self.in_bounds(row.x, row.y):
            raise ValueError(f"interactable {row.interactable_id} out of bounds")
        tile = self.tile_at(row.x, row.y)
        tile.interactable_id = row.interactable_id
        if row.kind == "trap":
            tile.hidden_trap_id = row.interactable_id
        self.interactables.append(row)

    # -- Fog of War --------------------------------------------------------------

    def reveal_around(
        self, character_id: str, x: int, y: int, radius: int = DEFAULT_VISION_RADIUS
    ) -> list[Point]:
        """Reveal the euclidean disc around (x, y) for one player.

        Returns the newly revealed tiles (sorted). Also flips the party-wide
        ``TileRow.revealed`` union flag. Out-of-bounds offsets are skipped.
        """
        points: list[Point] = []
        r2 = radius * radius
        for dy in range(-radius, radius + 1):
            for dx in range(-radius, radius + 1):
                if dx * dx + dy * dy > r2:
                    continue
                nx, ny = x + dx, y + dy
                if self.in_bounds(nx, ny):
                    points.append((nx, ny))
        return self.reveal_tiles_for(character_id, points)

    def reveal_tiles_for(self, character_id: str, points: Sequence[Point]) -> list[Point]:
        """Add explicit tiles to a player's FoW set; returns the new ones."""
        bucket = self.fow.revealed.setdefault(character_id, set())
        newly = sorted(p for p in set(points) if p not in bucket)
        bucket.update(newly)
        for p in newly:
            if self.in_bounds(p[0], p[1]):
                self.tile_at(p[0], p[1]).revealed = True
        return newly

    # -- persistence bundle (plan §4A shapes; see module docstring) --------------

    def persistence_bundle(self) -> dict[str, Any]:
        """JSON-serializable dict covering every location/grid persistence
        column V1 needs: ``grid_tiles_json`` / ``interactables_json`` /
        ``state_flags_json`` (FoW) on ``locations``, ``grid_entities`` rows,
        plus generation metadata (spawns/exits) and ``discovered``."""
        return {
            "grid_width": self.width,
            "grid_height": self.height,
            "biome": self.biome,
            "seed": self.seed,
            "grid_tiles_json": [t.to_dict() for t in self.tiles],
            "interactables_json": [i.to_dict() for i in self.interactables],
            "grid_entities": [e.to_dict() for e in self.entities],
            "state_flags_json": self.fow.to_state_flags(),
            "spawns": [{"x": x, "y": y} for x, y in self.spawns],
            "exits": [{"x": x, "y": y} for x, y in self.exits],
            "discovered": 0,
        }


# ---------------------------------------------------------------------------
# BFS / paths / line of sight
# ---------------------------------------------------------------------------


def _bfs(
    grid: LocationGrid,
    start: Point,
    move_range: int,
    blocked: set[Point] | None = None,
) -> tuple[dict[Point, int], dict[Point, Point | None]]:
    """Breadth-first search over walkable tiles. Returns (dist, prev).

    ``blocked`` tiles (hostile tokens by default at the call sites below) and
    non-walkable tiles (walls/water) are impassable. ``move_range`` clamps to
    >= 0 steps.
    """
    if blocked is None:
        blocked = grid.hostile_blocking_tiles()
    move_range = max(move_range, 0)
    if not grid.is_walkable(*start):
        return {}, {}
    dist: dict[Point, int] = {start: 0}
    prev: dict[Point, Point | None] = {start: None}
    queue: deque[Point] = deque([start])
    while queue:
        cur = queue.popleft()
        d = dist[cur]
        if d >= move_range:
            continue
        for nb in grid.neighbors4(*cur):
            if nb in dist or nb in blocked:
                continue
            if not grid.is_walkable(*nb):
                continue
            dist[nb] = d + 1
            prev[nb] = cur
            queue.append(nb)
    return dist, prev


def get_reachable_tiles(grid: LocationGrid, start: Point, move_range: int) -> set[Point]:
    """Tiles reachable within ``move_range`` steps (start included).

    Blocks walls, water and hostile living tokens (plan §6.2).
    """
    dist, _ = _bfs(grid, start, move_range)
    return set(dist)


def find_path(
    grid: LocationGrid, start: Point, goal: Point, move_range: int
) -> list[Point] | None:
    """Shortest walkable path start → goal (inclusive), or None.

    The goal must be walkable, unblocked and within ``move_range`` steps.
    ``start == goal`` yields ``[start]``.
    """
    if start == goal:
        return [start] if grid.is_walkable(*start) else None
    dist, prev = _bfs(grid, start, move_range)
    if goal not in dist:
        return None
    path: list[Point] = [goal]
    node = goal
    while (parent := prev.get(node)) is not None:
        path.append(parent)
        node = parent
    path.reverse()
    return path


def _line_points(a: Point, b: Point) -> Iterator[Point]:
    """Bresenham samples from a to b (inclusive of both endpoints)."""
    x0, y0 = a
    x1, y1 = b
    dx, dy = abs(x1 - x0), abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    while True:
        yield (x0, y0)
        if (x0, y0) == (x1, y1):
            return
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            x0 += sx
        if e2 < dx:
            err += dx
            y0 += sy


def has_line_of_sight(grid: LocationGrid, a: Point, b: Point) -> bool:
    """True when no non-walkable tile (wall/water) blocks the Bresenham line
    between ``a`` and ``b`` (endpoints themselves never block)."""
    if a == b:
        return True
    if not (grid.in_bounds(*a) and grid.in_bounds(*b)):
        return False
    for p in _line_points(a, b):
        if p in (a, b):
            continue
        if not grid.in_bounds(*p) or not grid.is_walkable(*p):
            return False
    return True


# ---------------------------------------------------------------------------
# Pre-Pass-1 movement resolution (plan §6.3, §8 ADJUDICATING)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class MovementOrder:
    """One player's locked-in turn action (mirrors ``confirm_action``: the
    hub maps ``move_to``/``target_kind``/``target_id`` onto this)."""

    character_id: str
    name: str = ""
    x: int = 0
    y: int = 0
    move_range: int = DEFAULT_MOVE_RANGE
    move_to: Point | None = None
    #: "entity" | "interactable" | None (target_id alone tries entity, then
    #: interactable).
    target_kind: str | None = None
    target_id: str | None = None


@dataclass(slots=True)
class MovementResult:
    """Outcome of one order. Positions are returned for the caller to commit
    (the engine never writes character rows); FoW/trap/ambush side effects are
    applied to the grid in place."""

    character_id: str
    name: str
    status: MovementStatus
    start_x: int
    start_y: int
    final_x: int
    final_y: int
    path: list[Point]
    distance: int
    newly_revealed: list[Point]
    triggered_trap_id: str | None = None
    ambush_entity_id: str | None = None
    reason: str | None = None


def _target_candidates(grid: LocationGrid, target: Point, allow_standing: bool) -> list[Point]:
    cands = set(grid.neighbors4(*target))
    if allow_standing and grid.in_bounds(*target):
        cands.add(target)
    return sorted(cands)


def _find_ambush(grid: LocationGrid, pos: Point, vision_radius: int) -> GridEntityRow | None:
    """First HIDDEN living hostile with line-of-sight within the vision disc.

    Ambush semantics (plan §6.3): only hidden entities interrupt movement —
    a visible hostile does not halt the walk (combat is Pass 1's job).
    """
    r2 = vision_radius * vision_radius
    for ent in grid.entities:
        if not (ent.is_alive and ent.is_hostile and ent.is_hidden):
            continue
        dx = ent.pos_x - pos[0]
        dy = ent.pos_y - pos[1]
        if dx * dx + dy * dy > r2:
            continue
        if has_line_of_sight(grid, pos, (ent.pos_x, ent.pos_y)):
            return ent
    return None


def _resolve_one(
    grid: LocationGrid,
    order: MovementOrder,
    claimed: set[Point],
    vision_radius: int,
) -> MovementResult:
    start: Point = (order.x, order.y)
    base: dict[str, Any] = {
        "character_id": order.character_id,
        "name": order.name,
        "start_x": order.x,
        "start_y": order.y,
    }

    def rejected(status: MovementStatus, reason: str) -> MovementResult:
        return MovementResult(
            status=status,
            final_x=order.x,
            final_y=order.y,
            path=[start],
            distance=0,
            newly_revealed=[],
            reason=reason,
            **base,
        )

    if not grid.in_bounds(*start) or not grid.is_walkable(*start):
        return rejected("rejected_bounds", f"start tile ({order.x},{order.y}) not walkable")

    # -- target resolution (adjacency/range validation inputs) ----------------
    target_row: GridEntityRow | InteractableRow | None = None
    if order.target_id:
        if order.target_kind in (None, "entity"):
            target_row = next(
                (e for e in grid.entities if e.entity_id == order.target_id), None
            )
        if target_row is None and order.target_kind in (None, "interactable"):
            target_row = next(
                (i for i in grid.interactables if i.interactable_id == order.target_id), None
            )
        if target_row is None:
            return rejected("rejected_target_missing", f"no target {order.target_id!r}")
        if isinstance(target_row, GridEntityRow) and not target_row.is_alive:
            return rejected("rejected_target_dead", f"target {order.target_id} is dead")
    target_tile: Point | None = (
        (target_row.pos_x, target_row.pos_y)
        if isinstance(target_row, GridEntityRow)
        else ((target_row.x, target_row.y) if isinstance(target_row, InteractableRow) else None)
    )
    allow_standing = isinstance(target_row, InteractableRow)

    dist, _ = _bfs(grid, start, order.move_range)
    occupied = grid.living_entity_tiles() | (claimed - {start})

    # -- destination selection --------------------------------------------------
    if order.move_to is not None:
        dest: Point = (int(order.move_to[0]), int(order.move_to[1]))
        if not grid.in_bounds(*dest) or not grid.is_walkable(*dest):
            return rejected("rejected_bounds", f"move_to {dest} not walkable/in bounds")
        if dest in occupied:
            return rejected("rejected_occupied", f"destination {dest} occupied")
        if dest not in dist:
            return rejected("rejected_no_path", f"destination {dest} unreachable in {order.move_range}")
        if target_tile is not None:
            adjacent = abs(dest[0] - target_tile[0]) + abs(dest[1] - target_tile[1]) <= 1
            on_target = allow_standing and dest == target_tile
            if not (adjacent or on_target):
                return rejected(
                    "rejected_target_out_of_range",
                    f"move_to {dest} not adjacent to target at {target_tile}",
                )
    elif target_tile is not None:
        candidates = [
            t
            for t in _target_candidates(grid, target_tile, allow_standing)
            if t in dist and t not in occupied
        ]
        if not candidates:
            return rejected(
                "rejected_target_unreachable",
                f"no reachable tile adjacent to target at {target_tile} within {order.move_range}",
            )
        candidates.sort(key=lambda t: (dist[t], t[1], t[0]))
        dest = candidates[0]
        if dest == start:
            newly = grid.reveal_around(order.character_id, *start, vision_radius)
            return MovementResult(
                status="no_move",
                final_x=start[0],
                final_y=start[1],
                path=[start],
                distance=0,
                newly_revealed=newly,
                reason="target already in range",
                **base,
            )
    else:
        # No movement and no target: hold position (still reveal surroundings).
        newly = grid.reveal_around(order.character_id, *start, vision_radius)
        return MovementResult(
            status="no_move",
            final_x=start[0],
            final_y=start[1],
            path=[start],
            distance=0,
            newly_revealed=newly,
            reason="no movement ordered",
            **base,
        )

    # -- walk the path step by step (interruptible) ------------------------------
    path = find_path(grid, start, dest, order.move_range)
    if path is None:  # pragma: no cover — destination passed the same BFS above
        return rejected("rejected_no_path", "path recomputation failed")

    walked: list[Point] = [start]
    newly_all: list[Point] = list(grid.reveal_around(order.character_id, *start, vision_radius))
    status: MovementStatus = "moved"
    trap_id: str | None = None
    ambush_id: str | None = None
    reason: str | None = None

    for step in path[1:]:
        walked.append(step)
        tile = grid.tile_at(*step)

        # Hidden-trap interruption (gate: early stop on trap tiles).
        if tile.hidden_trap_id:
            trap = next(
                (i for i in grid.interactables if i.interactable_id == tile.hidden_trap_id), None
            )
            if trap is not None and trap.state == "armed":
                trap.state = "triggered"
                trap.is_hidden = False
                tile.revealed = True
                newly_all += grid.reveal_around(order.character_id, *step, vision_radius)
                status = "halted_trap"
                trap_id = tile.hidden_trap_id
                reason = f"hidden trap at ({step[0]},{step[1]}) triggered"
                break
            # Non-armed trap (already triggered/disarmed): link remains, walk on.

        # Ambush line-of-sight interruption (§6.3).
        amb = _find_ambush(grid, step, vision_radius)
        if amb is not None:
            grid.reveal_tiles_for(order.character_id, [(amb.pos_x, amb.pos_y)])
            amb.is_hidden = False  # spotted
            newly_all += grid.reveal_around(order.character_id, *step, vision_radius)
            status = "ambush"
            ambush_id = amb.entity_id
            reason = f"ambush: {amb.name} at ({amb.pos_x},{amb.pos_y}) in line of sight"
            break

        newly_all += grid.reveal_around(order.character_id, *step, vision_radius)

    return MovementResult(
        status=status,
        final_x=walked[-1][0],
        final_y=walked[-1][1],
        path=walked,
        distance=len(walked) - 1,
        newly_revealed=newly_all,
        triggered_trap_id=trap_id,
        ambush_entity_id=ambush_id,
        reason=reason,
        **base,
    )


def resolve_player_movement(
    grid: LocationGrid,
    orders: Sequence[MovementOrder],
    *,
    vision_radius: int = DEFAULT_VISION_RADIUS,
) -> list[MovementResult]:
    """Resolve all players' locked-in moves BEFORE Pass 1 runs (§8).

    Processes orders in the given (lock-in) order; each resolved final tile is
    claimed so later orders cannot end on top of it. Side effects applied to
    ``grid`` in place: FoW reveals (per player), trap triggering, ambush
    spotting. Character positions are NOT stored here — the caller commits
    ``MovementResult.final_x/final_y``.
    """
    claimed: set[Point] = {(o.x, o.y) for o in orders}
    results: list[MovementResult] = []
    for order in orders:
        res = _resolve_one(grid, order, claimed, vision_radius)
        if res.status in _CLAIMED_STATUSES:
            claimed.add((res.final_x, res.final_y))
        results.append(res)
    return results


# ---------------------------------------------------------------------------
# Spatial Digest (plan §6.4 — ~250 tokens for Pass 1, not raw 100-cell JSON)
# ---------------------------------------------------------------------------


def build_spatial_digest(
    grid: LocationGrid,
    results: Sequence[MovementResult],
    *,
    turn_number: int | None = None,
    max_chars: int = DIGEST_CHAR_BUDGET,
) -> str:
    """Compact GM-side text summary of the post-movement state for Pass 1.

    Server-only content (hidden entities, armed traps) IS included — Pass 1
    runs with full GM knowledge (like ``gm_secret_plot``, which is injected
    separately and never appears here). Deterministic; truncated at line
    boundaries to ``max_chars`` (~250 tokens at 4 chars/token).
    """
    union = grid.fow.union()
    lines: list[str] = []

    head = f"SPATIAL DIGEST — {grid.biome} {grid.width}x{grid.height}"
    if turn_number is not None:
        head += f" (turn {turn_number})"
    lines.append(head)

    # Party: positions, what happened, fog gained.
    party_bits: list[str] = []
    for r in results:
        nm = r.name or r.character_id
        if r.status == "moved":
            act = f"moved {r.distance} from ({r.start_x},{r.start_y})"
        elif r.status == "no_move":
            act = "held"
        elif r.status == "halted_trap":
            act = f"HALTED-TRAP {r.triggered_trap_id}"
        elif r.status == "ambush":
            act = f"AMBUSH {r.ambush_entity_id}"
        else:
            act = r.status
        party_bits.append(f"{nm}@({r.final_x},{r.final_y}) {act} +{len(r.newly_revealed)}fog")
    lines.append("PARTY: " + ("; ".join(party_bits) if party_bits else "none"))

    # Entities (all living ones; unseen flagged HIDDEN for the GM).
    ent_bits: list[str] = []
    for e in grid.entities:
        if not e.is_alive:
            continue
        seen = (e.pos_x, e.pos_y) in union
        d = min(
            (math.dist((e.pos_x, e.pos_y), (r.final_x, r.final_y)) for r in results),
            default=None,
        )
        ds = f" ~{d:.0f}t" if d is not None else ""
        tag = "" if seen else " HIDDEN"
        ent_bits.append(f"{e.name} {e.kind} hp{e.hp_current}/{e.hp_max} ({e.pos_x},{e.pos_y}){ds}{tag}")
    lines.append("ENTITIES: " + ("; ".join(ent_bits) if ent_bits else "none"))

    # Interactables with state + discovery flag.
    it_bits: list[str] = []
    for i in grid.interactables:
        seen = (i.x, i.y) in union
        hidden_tag = " HIDDEN" if (i.is_hidden and not seen) else ""
        it_bits.append(f"{i.name} {i.kind} ({i.x},{i.y}) {i.state}{hidden_tag}")
    lines.append("INTERACTABLES: " + ("; ".join(it_bits) if it_bits else "none"))

    # Exits with nearest-party distance.
    if grid.exits:
        exit_bits: list[str] = []
        for ex in grid.exits:
            d = min(
                (math.dist(ex, (r.final_x, r.final_y)) for r in results),
                default=float("inf"),
            )
            ds = f" ~{d:.0f}t" if math.isfinite(d) else ""
            exit_bits.append(f"({ex[0]},{ex[1]}){ds}")
        lines.append("EXITS: " + "; ".join(exit_bits))

    # Newly revealed points of interest this turn.
    disc: list[str] = []
    for r in results:
        who = r.name or r.character_id
        for p in r.newly_revealed:
            if not grid.in_bounds(*p):
                continue
            tile = grid.tile_at(*p)
            ent = grid.entity_at(*p)
            if ent is not None:
                disc.append(f"{ent.name} ({p[0]},{p[1]}) by {who}")
            elif tile.interactable_id:
                row = next(
                    (i for i in grid.interactables if i.interactable_id == tile.interactable_id),
                    None,
                )
                if row is not None:
                    disc.append(f"{row.name} ({p[0]},{p[1]}) by {who}")
            elif tile.kind == "exit":
                disc.append(f"exit ({p[0]},{p[1]}) by {who}")
    if disc:
        lines.append("NEWLY REVEALED: " + "; ".join(dict.fromkeys(disc)))

    # GM-only: things the party has NOT seen yet.
    gm_bits: list[str] = []
    for e in grid.entities:
        if e.is_alive and e.is_hostile and e.is_hidden:
            gm_bits.append(f"hidden {e.name} ({e.pos_x},{e.pos_y})")
    for i in grid.interactables:
        if i.kind == "trap" and i.is_hidden and i.state == "armed":
            gm_bits.append(f"armed trap ({i.x},{i.y})")
    if gm_bits:
        lines.append("GM-ONLY (unseen): " + "; ".join(gm_bits))

    lines.append(f"FOG: {len(union)}/{grid.width * grid.height} revealed party-wide")
    if len(results) >= 2:
        spread = max(
            math.dist((a.final_x, a.final_y), (b.final_x, b.final_y))
            for i, a in enumerate(results)
            for b in results[i + 1 :]
        )
        lines.append(f"SPREAD: max ~{spread:.0f}t between party members")

    text = "\n".join(lines)
    if len(text) > max_chars:
        cut = text[:max_chars]
        nl = cut.rfind("\n")
        if nl > max_chars // 2:
            text = cut[:nl] + "\n...(truncated)"
        else:
            text = cut + "...(truncated)"
    return text


# ---------------------------------------------------------------------------
# Frozen-protocol projections (read-only reuse; no contract drift)
# ---------------------------------------------------------------------------


def tile_to_protocol(tile: TileRow) -> GridTile:
    """Project a tile row onto the FROZEN wire ``GridTile`` (subset fields)."""
    return GridTile(x=tile.x, y=tile.y, walkable=tile.walkable, revealed=tile.revealed)


def entity_to_protocol(entity: GridEntityRow) -> GridEntityPublic:
    """Project an entity row onto the FROZEN wire ``GridEntityPublic``."""
    return GridEntityPublic(
        entity_id=entity.entity_id,
        name=entity.name,
        kind=entity.kind,
        x=entity.pos_x,
        y=entity.pos_y,
        hp_current=entity.hp_current,
        hp_max=entity.hp_max,
        sprite_id=entity.sprite_id,
        is_hostile=entity.is_hostile,
        is_alive=entity.is_alive,
        is_hidden=entity.is_hidden,
    )


def interactable_to_protocol(row: InteractableRow) -> InteractablePublic:
    """Project an interactable row onto the FROZEN wire ``InteractablePublic``."""
    return InteractablePublic(
        interactable_id=row.interactable_id, name=row.name, state=row.state, x=row.x, y=row.y
    )


# ---------------------------------------------------------------------------
# Procedural generation (plan §6.1)
# ---------------------------------------------------------------------------

#: SRD-approximate placeholder roster until V3/V7 srd_lookup supplies
#: CR-matched specs (plan §9 Pass 0). Stats are close-to-SRD but NOT
#: authoritative; sprite ids follow the ``monster_{slug}`` convention.
_BIOME_CREATURES: Mapping[str, tuple[CreatureSpec, ...]] = {
    "dungeon": (
        CreatureSpec("Skeleton", srd_slug="skeleton", hp=13, armor_class=13),
        CreatureSpec("Zombie", srd_slug="zombie", hp=22, armor_class=8),
        CreatureSpec("Cultist", srd_slug="cultist", hp=9, armor_class=12),
    ),
    "crypt": (
        CreatureSpec("Skeleton", srd_slug="skeleton", hp=13, armor_class=13),
        CreatureSpec("Zombie", srd_slug="zombie", hp=22, armor_class=8),
    ),
    "cave": (
        CreatureSpec("Goblin", srd_slug="goblin", hp=7, armor_class=15),
        CreatureSpec("Wolf", srd_slug="wolf", hp=11, armor_class=13),
    ),
    "forest": (
        CreatureSpec("Wolf", srd_slug="wolf", hp=11, armor_class=13),
        CreatureSpec("Bandit", srd_slug="bandit", hp=11, armor_class=12),
    ),
    "ruins": (
        CreatureSpec("Cultist", srd_slug="cultist", hp=9, armor_class=12),
        CreatureSpec("Bandit", srd_slug="bandit", hp=11, armor_class=12),
    ),
    "city": (
        CreatureSpec("Bandit", srd_slug="bandit", hp=11, armor_class=12),
        CreatureSpec("Guard", srd_slug="guard", hp=11, armor_class=16),
    ),
}
_DEFAULT_CREATURES: tuple[CreatureSpec, ...] = (
    CreatureSpec("Goblin", srd_slug="goblin", hp=7, armor_class=15),
    CreatureSpec("Bandit", srd_slug="bandit", hp=11, armor_class=12),
)

_DEFAULT_NPC_NAMES: tuple[str, ...] = (
    "Fen the Torchbearer",
    "Rowan the Herbalist",
    "Osric the Gatekeeper",
    "Lisha the Peddler",
    "Corin the Watchman",
    "Mera the Scribe",
)

_INTERACTABLE_NAMES: Mapping[str, tuple[str, ...]] = {
    "chest": ("Old Chest", "Iron-bound Chest", "Weathered Chest", "Carved Chest"),
    "item": ("Glinting Item", "Abandoned Pack", "Dusty Satchel", "Glinting Pouch"),
    "trap": ("Poisoned Needle Snare", "Pressure Plate Trap", "Hidden Tripwire", "Rusted Cage Trap"),
    "shrine": ("Minor Shrine", "Crumbling Shrine", "Moonlit Shrine", "Whispering Shrine"),
}


@dataclass(frozen=True, slots=True)
class _BiomeProfile:
    room_count: tuple[int, int]
    room_size: tuple[int, int]
    max_water: int  # per 100 tiles of area
    creatures: tuple[CreatureSpec, ...]


_BIOME_PROFILES: Mapping[str, _BiomeProfile] = {
    "dungeon": _BiomeProfile((3, 5), (2, 4), 3, _BIOME_CREATURES["dungeon"]),
    "crypt": _BiomeProfile((3, 5), (2, 4), 2, _BIOME_CREATURES["crypt"]),
    "cave": _BiomeProfile((3, 5), (2, 4), 5, _BIOME_CREATURES["cave"]),
    "forest": _BiomeProfile((2, 4), (3, 5), 6, _BIOME_CREATURES["forest"]),
    "ruins": _BiomeProfile((3, 5), (2, 4), 3, _BIOME_CREATURES["ruins"]),
    "city": _BiomeProfile((3, 4), (2, 4), 1, _BIOME_CREATURES["city"]),
}
_DEFAULT_PROFILE = _BiomeProfile((3, 4), (2, 4), 3, _DEFAULT_CREATURES)


class _GenerationRetry(Exception):
    """Internal: layout failed verification; retry with a derived subseed."""


def _carve_rect(grid: LocationGrid, rect: tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = rect
    for y in range(y0, y1 + 1):
        for x in range(x0, x1 + 1):
            grid.set_kind(x, y, "floor")


def _overlaps(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def _rect_center(rect: tuple[int, int, int, int]) -> Point:
    x0, y0, x1, y1 = rect
    return ((x0 + x1) // 2, (y0 + y1) // 2)


def _carve_corridor(
    grid: LocationGrid, a: Point, b: Point, rng: random.Random, corridor_tiles: set[Point]
) -> None:
    """L-shaped corridor between two points; records the carved tiles."""
    horizontal_first = rng.random() < 0.5

    def carve_line(p: Point, q: Point) -> None:
        if p[0] == q[0]:
            for y in range(min(p[1], q[1]), max(p[1], q[1]) + 1):
                grid.set_kind(p[0], y, "floor")
                corridor_tiles.add((p[0], y))
        else:
            for x in range(min(p[0], q[0]), max(p[0], q[0]) + 1):
                grid.set_kind(x, p[1], "floor")
                corridor_tiles.add((x, p[1]))

    if horizontal_first:
        carve_line(a, (b[0], a[1]))
        carve_line((b[0], a[1]), b)
    else:
        carve_line(a, (a[0], b[1]))
        carve_line((a[0], b[1]), b)


def _bfs_order(grid: LocationGrid, start: Point) -> list[Point]:
    """Walkable tiles in BFS visit order from ``start`` (start first)."""
    dist, _ = _bfs(grid, start, grid.width + grid.height, blocked=set())
    return sorted(dist, key=lambda p: (dist[p], p[1], p[0]))


def _pick_specs(
    rng: random.Random, pool: Sequence[Any], count: int
) -> list[Any]:
    if count <= 0:
        return []
    if count <= len(pool):
        return list(rng.sample(list(pool), count))
    return list(rng.choices(list(pool), k=count))


def _generate_once(
    width: int,
    height: int,
    biome: str,
    profile: _BiomeProfile,
    rng: random.Random,
    seed: int,
    party_size: int,
    enemy_count: int,
    npc_count: int,
    interactable_count: int,
    creature_specs: Sequence[CreatureSpec] | None,
    npc_specs: Sequence[NpcSpec] | None,
) -> LocationGrid:
    grid = LocationGrid(width=width, height=height, biome=biome, seed=seed, fill="wall")
    area = width * height

    # 1. Rooms (random placement + deterministic fallback slots guarantee the
    #    minimum room count so spawns/anchors always have room).
    rooms: list[tuple[int, int, int, int]] = []
    target_rooms = rng.randint(*profile.room_count)
    min_rooms = profile.room_count[0]
    max_w = min(profile.room_size[1], width - 2)
    max_h = min(profile.room_size[1], height - 2)
    attempts = 0
    while len(rooms) < target_rooms and attempts < 300:
        attempts += 1
        rw = min(rng.randint(*profile.room_size), max_w)
        rh = min(rng.randint(*profile.room_size), max_h)
        if rw < 2 or rh < 2:
            raise _GenerationRetry
        x0 = rng.randint(1, width - rw - 1)
        y0 = rng.randint(1, height - rh - 1)
        rect = (x0, y0, x0 + rw - 1, y0 + rh - 1)
        if any(_overlaps(rect, r) for r in rooms):
            continue
        rooms.append(rect)
        _carve_rect(grid, rect)
    for fx, fy in ((1, 1), (width - 3, 1), (1, height - 3), (width - 3, height - 3)):
        if len(rooms) >= min_rooms:
            break
        if fx < 1 or fy < 1 or fx + 1 >= width or fy + 1 >= height:
            continue
        rect = (fx, fy, fx + 1, fy + 1)
        if any(_overlaps(rect, r) for r in rooms):
            continue
        rooms.append(rect)
        _carve_rect(grid, rect)
    if not rooms:
        raise _GenerationRetry

    # 2. Corridors: chain room centres in a deterministic order → connected.
    order = sorted(range(len(rooms)), key=lambda i: (rooms[i][1], rooms[i][0]))
    centers = [_rect_center(rooms[i]) for i in order]
    corridor_tiles: set[Point] = set()
    for ia, ib in itertools.pairwise(order):
        _carve_corridor(grid, _rect_center(rooms[ia]), _rect_center(rooms[ib]), rng, corridor_tiles)
    if len(order) >= 3:
        # Loop corridor (last room ↔ first room): a cycle topology leaves
        # fewer 1-tile chokepoints for hostile tokens to seal.
        _carve_corridor(grid, _rect_center(rooms[order[-1]]), _rect_center(rooms[order[0]]), rng, corridor_tiles)

    # 3. Party spawn: centre of the largest room (tie → top-left-most).
    spawn_room = min(rooms, key=lambda r: (-(r[2] - r[0] + 1) * (r[3] - r[1] + 1), r[1], r[0]))
    spawn0 = _rect_center(spawn_room)
    grid.set_kind(*spawn0, "floor")
    visit_order = _bfs_order(grid, spawn0)
    spawns: list[Point] = [spawn0]
    for p in visit_order:
        if len(spawns) >= party_size:
            break
        if p != spawn0 and grid.tile_at(*p).walkable:
            spawns.append(p)
    if len(spawns) < min(party_size, 2) and len(visit_order) < 2:
        raise _GenerationRetry  # degenerate layout

    # 4. Water: room-interior tiles only, with a connectivity guard so water
    #    can never seal off a room centre or flood more than 40% of the map.
    room_tiles = {
        (x, y)
        for (x0, y0, x1, y1) in rooms
        for y in range(y0, y1 + 1)
        for x in range(x0, x1 + 1)
    }
    center_set = set(centers)
    spawn_set = set(spawns)
    water_candidates = sorted(
        p for p in room_tiles if p not in center_set and p not in spawn_set
    )
    rng.shuffle(water_candidates)
    max_water = max(0, round(profile.max_water * area / 100))
    floor_total = sum(1 for t in grid.tiles if t.walkable)
    water_placed = 0
    for p in water_candidates:
        if water_placed >= max_water:
            break
        grid.set_kind(*p, "water")
        dist, _ = _bfs(grid, spawn0, width + height, blocked=set())
        reached_floor = sum(1 for q in dist if grid.tile_at(*q).kind in ("floor", "exit"))
        if center_set <= set(dist) and reached_floor >= 0.6 * floor_total:
            water_placed += 1
        else:
            grid.set_kind(*p, "floor")

    # 5. Distances from spawn for entity placement (pre-entity blocking).
    dist_spawn, _ = _bfs(grid, spawn0, width + height, blocked=set())

    # 6. Entities: enemies (distance >= 3 from spawn, room tiles preferred),
    #    then friendly NPCs. Distinct tiles; never on spawn tiles (exits are
    #    placed AFTER entities, from the entity-blocked reachable set).
    creatures = list(creature_specs) if creature_specs else list(profile.creatures)
    enemy_tiles = _place_tiles(
        grid,
        rng,
        count=enemy_count,
        min_dist=3,
        dist_spawn=dist_spawn,
        excluded=spawn_set,
        prefer_non_corridor=corridor_tiles,
    )
    for i, (spec, p) in enumerate(zip(_pick_specs(rng, creatures, enemy_count), enemy_tiles)):
        grid.add_entity(
            GridEntityRow(
                entity_id=f"ent_{seed}_{i}",
                kind="enemy",
                name=spec.name,
                pos_x=p[0],
                pos_y=p[1],
                hp_current=spec.hp,
                hp_max=spec.hp,
                armor_class=spec.armor_class,
                srd_slug=spec.srd_slug,
                sprite_id=spec.resolved_sprite_id(),
                is_hostile=spec.is_hostile,
                is_hidden=rng.random() < 0.35,
            )
        )

    npc_pool: Sequence[Any] = (
        list(npc_specs)
        if npc_specs
        else [NpcSpec(name=n, npc_id=None) for n in _DEFAULT_NPC_NAMES]
    )
    npc_tiles = _place_tiles(
        grid,
        rng,
        count=npc_count,
        min_dist=1,
        dist_spawn=dist_spawn,
        excluded=spawn_set | grid.living_entity_tiles(),
        prefer_non_corridor=corridor_tiles,
    )
    for i, (spec, p) in enumerate(zip(_pick_specs(rng, npc_pool, npc_count), npc_tiles)):
        grid.add_entity(
            GridEntityRow(
                entity_id=f"ent_{seed}_{len(enemy_tiles) + i}",
                kind="npc",
                name=spec.name,
                pos_x=p[0],
                pos_y=p[1],
                hp_current=spec.hp,
                hp_max=spec.hp,
                armor_class=spec.armor_class,
                npc_id=spec.npc_id or f"npc_{seed}_{i}",
                sprite_id=spec.sprite_id,
                is_hostile=False,
                is_hidden=False,
            )
        )

    # 7. Sealing guards: hostile tokens can seal corridors/rooms. The party
    #    must keep breathing room, and every NPC must stay reachable (stranded
    #    NPCs are relocated deterministically before anything else is placed).
    dist_blocked, _ = _bfs(grid, spawn0, width + height)
    walkable_now = sum(1 for t in grid.tiles if t.walkable)
    if len(dist_blocked) < max(8, int(0.25 * walkable_now)):
        raise _GenerationRetry  # spawn sealed off / layout too fragmented
    if not _repair_unreachable_npcs(grid, rng, spawn0, width, height):
        raise _GenerationRetry
    entity_tiles = grid.living_entity_tiles()

    # 8. Exits: 1–2 farthest floor tiles inside the entity-blocked reachable
    #    set (never on spawns/entities).
    dist_now, _ = _bfs(grid, spawn0, width + height)
    exit_candidates = [
        p
        for p in dist_now
        if grid.tile_at(*p).kind == "floor" and p not in spawn_set and p not in entity_tiles
    ]
    if not exit_candidates:
        raise _GenerationRetry
    n_exits = min(rng.randint(1, 2), len(exit_candidates))
    exit_picks = sorted(exit_candidates, key=lambda p: (-dist_now[p], p[1], p[0]))[:n_exits]
    for p in exit_picks:
        grid.set_kind(*p, "exit")
    exit_set = set(exit_picks)

    # 9. Interactables (2–4, distinct kinds where possible): placed against
    #    the final reachable set.
    n_interact = min(max(interactable_count, 1), 4)
    kind_pool: tuple[InteractableKind, ...] = ("chest", "item", "trap", "shrine")
    kinds = rng.sample(list(kind_pool), n_interact)
    rng.shuffle(kinds)
    candidates = [
        p
        for p in dist_now
        if grid.tile_at(*p).kind == "floor"
        and p not in spawn_set
        and p not in exit_set
        and p not in entity_tiles
    ]
    preferred = [p for p in candidates if dist_now[p] >= 2] or candidates
    rng.shuffle(preferred)
    chosen = preferred[:n_interact]
    if len(chosen) < n_interact:
        raise _GenerationRetry
    for k, (kind, p) in enumerate(zip(kinds, chosen)):
        names = _INTERACTABLE_NAMES[kind]
        is_trap = kind == "trap"
        grid.add_interactable(
            InteractableRow(
                interactable_id=f"obj_{seed}_{k}",
                kind=kind,
                name=rng.choice(list(names)),
                x=p[0],
                y=p[1],
                state="armed" if is_trap else "pristine",
                is_hidden=is_trap,
            )
        )

    # 10. Final verification: everything that matters reachable from spawn
    #    under the same blocking rules the mover uses.
    dist_final, _ = _bfs(grid, spawn0, width + height)
    reachable = set(dist_final)
    required = (
        exit_set
        | {(i.x, i.y) for i in grid.interactables}
        | {(e.pos_x, e.pos_y) for e in grid.entities if e.kind == "npc"}
        | spawn_set
    )
    if not required <= reachable:
        raise _GenerationRetry

    grid.spawns = spawns
    grid.exits = list(exit_picks)
    return grid


def _place_tiles(
    grid: LocationGrid,
    rng: random.Random,
    *,
    count: int,
    min_dist: int,
    dist_spawn: dict[Point, int],
    excluded: set[Point],
    prefer_non_corridor: set[Point],
) -> list[Point]:
    """Deterministic tile picker for entity placement (relaxing distance)."""
    if count <= 0:
        return []
    taken: set[Point] = set(excluded)
    out: list[Point] = []
    for threshold in (min_dist, max(min_dist - 1, 0), 0):
        candidates = [
            p
            for p, d in dist_spawn.items()
            if d >= threshold and grid.tile_at(*p).walkable and p not in taken
        ]
        rng.shuffle(candidates)
        # Prefer room tiles over corridor tiles, then farther from spawn.
        candidates.sort(key=lambda p: (p in prefer_non_corridor, -dist_spawn.get(p, 0), p[1], p[0]))
        for p in candidates:
            if len(out) >= count:
                break
            out.append(p)
            taken.add(p)
        if len(out) >= count:
            break
    return out[:count]


def _repair_unreachable_npcs(
    grid: LocationGrid,
    rng: random.Random,
    spawn0: Point,
    width: int,
    height: int,
    max_rounds: int = 4,
) -> bool:
    """Relocate NPCs stranded behind enemy-sealed chokepoints onto reachable
    floor tiles (deterministic under ``rng``). Returns True when every NPC
    ends up reachable from the party spawn."""
    for _ in range(max_rounds):
        dist, _ = _bfs(grid, spawn0, width + height)
        reachable = set(dist)
        stranded = [
            e
            for e in grid.entities
            if e.kind == "npc" and (e.pos_x, e.pos_y) not in reachable
        ]
        if not stranded:
            return True
        taken = grid.living_entity_tiles() | set(grid.spawns) | set(grid.exits)
        taken |= {(i.x, i.y) for i in grid.interactables}
        candidates = sorted(
            p
            for p in reachable
            if p not in taken and grid.tile_at(*p).kind == "floor"
        )
        if not candidates:
            return False
        for ent in stranded:
            if not candidates:
                return False
            pick = candidates.pop(rng.randrange(len(candidates)))
            ent.pos_x, ent.pos_y = pick
    dist, _ = _bfs(grid, spawn0, width + height)
    return all((e.pos_x, e.pos_y) in dist for e in grid.entities if e.kind == "npc")


def generate_location_grid(
    width: int = DEFAULT_GRID_WIDTH,
    height: int = DEFAULT_GRID_HEIGHT,
    biome: str = "dungeon",
    seed: int = 0,
    *,
    party_size: int = 4,
    enemy_count: int | None = None,
    npc_count: int | None = None,
    interactable_count: int | None = None,
    creature_specs: Sequence[CreatureSpec] | None = None,
    npc_specs: Sequence[NpcSpec] | None = None,
) -> LocationGrid:
    """Procedurally generate a location grid (plan §6.1).

    DETERMINISTIC: the same ``(width, height, biome, seed, ...)`` always
    yields the identical layout (tests use fixed seeds). Guarantees:
    reachable party spawns, >= 1 exit tile, 2–4 interactables
    (chest/item/trap/shrine; traps hidden+armed), and grid_entities
    (enemies + NPCs) on valid walkable tiles — all verified reachable from
    spawn under the mover's blocking rules before returning.

    ``enemy_count``/``npc_count``/``interactable_count`` default to seeded
    rolls (enemies 1–3, NPCs 0–1, interactables 2–4 per plan). Pass
    ``creature_specs`` (V7 worldgen: CR-matched srd_lookup) to override the
    placeholder roster.
    """
    if width < 4 or height < 4:
        raise ValueError(f"grid must be at least 4x4 to generate rooms, got {width}x{height}")
    if party_size < 1:
        raise ValueError(f"party_size must be >= 1, got {party_size}")
    if enemy_count is not None and enemy_count < 0:
        raise ValueError(f"enemy_count must be >= 0, got {enemy_count}")
    if npc_count is not None and npc_count < 0:
        raise ValueError(f"npc_count must be >= 0, got {npc_count}")

    profile = _BIOME_PROFILES.get(biome, _DEFAULT_PROFILE)
    rng_seed_base = seed
    for attempt in range(12):
        rng = random.Random(rng_seed_base * 100003 + attempt)
        try:
            return _generate_once(
                width=width,
                height=height,
                biome=biome,
                profile=profile,
                rng=rng,
                seed=seed,
                party_size=party_size,
                enemy_count=enemy_count if enemy_count is not None else rng.randint(1, 3),
                npc_count=npc_count if npc_count is not None else rng.randint(0, 1),
                interactable_count=(
                    interactable_count if interactable_count is not None else rng.randint(2, 4)
                ),
                creature_specs=creature_specs,
                npc_specs=npc_specs,
            )
        except _GenerationRetry:
            continue
    raise GridGenerationError(
        f"could not generate a valid {width}x{height} '{biome}' grid for seed={seed} "
        "after 12 attempts"
    )