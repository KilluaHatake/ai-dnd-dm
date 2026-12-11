"""V2 gate tests — tactical & exploration grid engine (plan §6, REVIEW §4bis T2).

Covers the REVIEW §4 acceptance gate: wall blocking, BFS move range, FoW
radius reveal, hidden-trap early stop — plus spawn/exit reachability,
entity/interactable placement validity, spatial-digest sanity, seed
determinism, occupancy/target validation and persistence row shapes
(plan §4A: locations.grid_tiles_json / interactables_json / state_flags_json,
grid_entities).

Pure-engine scope: no DB, no LLM, no WS (V1 owns persistence, V5 the hub).
"""

from __future__ import annotations

import itertools
import json

import pytest

from app.engine.grid import (
    DEFAULT_VISION_RADIUS,
    DIGEST_CHAR_BUDGET,
    FoWState,
    GridEntityRow,
    InteractableRow,
    LocationGrid,
    MovementOrder,
    TileKind,
    build_spatial_digest,
    entity_to_protocol,
    find_path,
    generate_location_grid,
    get_reachable_tiles,
    has_line_of_sight,
    interactable_to_protocol,
    resolve_player_movement,
    tile_to_protocol,
)
from app.ws.protocol import GridSnapshot

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_grid(w: int = 7, h: int = 5, fill: TileKind = "floor") -> LocationGrid:
    """Hand-built open (or fill-kind) grid for deterministic unit tests."""
    return LocationGrid(width=w, height=h, biome="test", seed=0, fill=fill)


def add_enemy(
    grid: LocationGrid,
    x: int,
    y: int,
    *,
    entity_id: str = "e1",
    hostile: bool = True,
    hidden: bool = False,
    alive: bool = True,
    hp: int = 7,
) -> GridEntityRow:
    row = GridEntityRow(
        entity_id=entity_id,
        kind="enemy",
        name="Test Goblin",
        pos_x=x,
        pos_y=y,
        hp_current=hp if alive else 0,
        hp_max=hp,
        is_hostile=hostile,
        is_hidden=hidden,
        is_alive=alive,
    )
    grid.add_entity(row)
    return row


def add_trap(grid: LocationGrid, x: int, y: int, trap_id: str = "trap_1") -> InteractableRow:
    row = InteractableRow(
        interactable_id=trap_id, kind="trap", name="Poisoned Needle", x=x, y=y, state="armed", is_hidden=True
    )
    grid.add_interactable(row)
    return row


def order(cid: str, x: int, y: int, **kwargs) -> MovementOrder:
    return MovementOrder(character_id=cid, name=cid.upper(), x=x, y=y, **kwargs)


def wall_column(grid: LocationGrid, x: int, kind: TileKind = "wall") -> None:
    for y in range(grid.height):
        grid.set_kind(x, y, kind)


# ---------------------------------------------------------------------------
# Generation: determinism, reachability, placement validity
# ---------------------------------------------------------------------------


def test_generation_deterministic_same_seed() -> None:
    a = generate_location_grid(seed=42)
    b = generate_location_grid(seed=42)
    assert json.dumps(a.persistence_bundle(), sort_keys=True) == json.dumps(
        b.persistence_bundle(), sort_keys=True
    )


def test_generation_varies_across_seeds() -> None:
    for s1, s2 in [(1, 2), (3, 4), (5, 6)]:
        b1 = json.dumps(generate_location_grid(seed=s1).persistence_bundle(), sort_keys=True)
        b2 = json.dumps(generate_location_grid(seed=s2).persistence_bundle(), sort_keys=True)
        assert b1 != b2, f"seeds {s1} and {s2} produced identical layouts"


def test_invalid_grid_size_rejected() -> None:
    with pytest.raises(ValueError):
        generate_location_grid(width=2, height=10)


@pytest.mark.parametrize("seed", range(8))
def test_spawn_exit_interactable_reachability(seed: int) -> None:
    """Gate + §6.1: everything that matters is reachable from the party spawn."""
    grid = generate_location_grid(seed=seed)
    reach = get_reachable_tiles(grid, grid.spawns[0], grid.width + grid.height)
    assert grid.exits, "generation must place at least one exit"
    for ex in grid.exits:
        assert ex in reach, f"exit {ex} unreachable from spawn"
    for it in grid.interactables:
        assert (it.x, it.y) in reach, f"interactable {it.interactable_id} unreachable"
    for sp in grid.spawns:
        assert sp in reach
        assert grid.is_walkable(*sp)


@pytest.mark.parametrize("seed", range(6))
def test_spawns_valid_and_party_size_honored(seed: int) -> None:
    grid = generate_location_grid(seed=seed, party_size=4)
    assert len(grid.spawns) == 4
    assert len(set(grid.spawns)) == 4
    for sp in grid.spawns:
        assert grid.in_bounds(*sp)
        assert grid.is_walkable(*sp)
    assert len(generate_location_grid(seed=seed, party_size=1).spawns) == 1


@pytest.mark.parametrize("seed", range(6))
def test_entity_placement_valid(seed: int) -> None:
    grid = generate_location_grid(seed=seed)
    seen_tiles: set[tuple[int, int]] = set()
    spawn_set = set(grid.spawns)
    assert grid.entities, "generation must place at least one entity"
    for ent in grid.entities:
        assert grid.in_bounds(ent.pos_x, ent.pos_y)
        assert grid.is_walkable(ent.pos_x, ent.pos_y), f"{ent.entity_id} on non-walkable tile"
        assert ent.hp_max > 0 and ent.hp_current == ent.hp_max
        assert ent.is_alive
        pos = (ent.pos_x, ent.pos_y)
        assert pos not in seen_tiles, f"duplicate entity tile {pos}"
        seen_tiles.add(pos)
        if ent.kind == "enemy":
            assert pos not in spawn_set, "enemy spawned on party spawn"
            assert ent.is_hostile
        else:
            assert ent.kind == "npc"
            assert not ent.is_hostile


@pytest.mark.parametrize("seed", range(8))
def test_interactables_count_kinds_and_trap_link(seed: int) -> None:
    """§6.1: 2–4 interactables; traps hidden/armed and linked from their tile."""
    grid = generate_location_grid(seed=seed)
    n = len(grid.interactables)
    assert 2 <= n <= 4
    kinds = {it.kind for it in grid.interactables}
    assert kinds <= {"chest", "item", "trap", "shrine"}
    tiles: set[tuple[int, int]] = set()
    spawn_set = set(grid.spawns)
    exit_set = set(grid.exits)
    for it in grid.interactables:
        assert grid.in_bounds(it.x, it.y)
        assert grid.is_walkable(it.x, it.y)
        assert (it.x, it.y) not in spawn_set and (it.x, it.y) not in exit_set
        assert (it.x, it.y) not in tiles, "interactables must not stack"
        tiles.add((it.x, it.y))
        if it.kind == "trap":
            assert it.is_hidden and it.state == "armed"
            tile = grid.tile_at(it.x, it.y)
            assert tile.hidden_trap_id == it.interactable_id
        else:
            assert it.state == "pristine"


def test_grid_dimensions_and_tile_indexing() -> None:
    grid = generate_location_grid(width=12, height=8, seed=1)
    assert (grid.width, grid.height) == (12, 8)
    assert len(grid.tiles) == 96
    for y in range(8):
        for x in range(12):
            tile = grid.tile_at(x, y)
            assert (tile.x, tile.y) == (x, y)
    with pytest.raises(IndexError):
        grid.tile_at(12, 0)


@pytest.mark.parametrize("seed", range(4))
def test_exit_tiles_marked_walkable(seed: int) -> None:
    grid = generate_location_grid(seed=seed)
    assert len(grid.exits) >= 1
    for ex in grid.exits:
        tile = grid.tile_at(*ex)
        assert tile.kind == "exit"
        assert tile.walkable
        assert ex not in set(grid.spawns)


# ---------------------------------------------------------------------------
# BFS: wall/water blocking, move range, hostile tokens, paths
# ---------------------------------------------------------------------------


def test_bfs_blocks_walls() -> None:
    """Gate: walls block BFS."""
    grid = make_grid(7, 5)
    wall_column(grid, 3)
    reach = get_reachable_tiles(grid, (1, 2), 6)
    assert (2, 2) in reach
    assert (4, 2) not in reach
    assert (6, 0) not in reach
    assert len(reach) == 15  # columns x=0..2 fully open


def test_bfs_blocks_water() -> None:
    grid = make_grid(7, 5)
    wall_column(grid, 3, kind="water")
    reach = get_reachable_tiles(grid, (1, 2), 6)
    assert (4, 2) not in reach
    assert len(reach) == 15


def test_bfs_move_range_limits() -> None:
    """Gate: BFS respects move_range exactly (Manhattan diamond)."""
    grid = make_grid(9, 9)
    reach = get_reachable_tiles(grid, (4, 4), 2)
    expected = {(x, y) for x in range(9) for y in range(9) if abs(x - 4) + abs(y - 4) <= 2}
    assert reach == expected
    assert len(reach) == 13
    assert get_reachable_tiles(grid, (4, 4), 0) == {(4, 4)}


def test_bfs_blocks_hostile_tokens_only() -> None:
    """§6.2: walls/water AND hostile tokens block; dead or friendly tokens don't."""
    grid = make_grid(5, 3)
    for x in range(5):
        grid.set_kind(x, 0, "wall")
        grid.set_kind(x, 2, "wall")

    def corridor_reach() -> set[tuple[int, int]]:
        return get_reachable_tiles(grid, (0, 1), 6)

    add_enemy(grid, 2, 1, hostile=True, alive=True)
    assert corridor_reach() == {(0, 1), (1, 1)}  # sealed by the hostile token

    grid.entities.clear()
    add_enemy(grid, 2, 1, hostile=True, alive=False)
    assert len(corridor_reach()) == 5  # dead token: no collision (plan §9 rules)

    grid.entities.clear()
    add_enemy(grid, 2, 1, hostile=False, alive=True)
    assert len(corridor_reach()) == 5  # friendly tokens don't block per §6.2


def test_find_path_contiguous_and_walkable() -> None:
    grid = make_grid(7, 5)
    path = find_path(grid, (0, 0), (6, 4), 20)
    assert path is not None
    assert path[0] == (0, 0) and path[-1] == (6, 4)
    assert len(path) == 11  # Manhattan distance 10
    for a, b in itertools.pairwise(path):
        assert abs(a[0] - b[0]) + abs(a[1] - b[1]) == 1
        assert grid.is_walkable(*b)

    assert find_path(grid, (0, 0), (6, 0), 3) is None  # out of range
    assert find_path(grid, (0, 0), (0, 0), 5) == [(0, 0)]

    wall_column(grid, 3)
    assert find_path(grid, (1, 2), (5, 2), 20) is None


def test_line_of_sight() -> None:
    grid = make_grid(7, 5)
    assert has_line_of_sight(grid, (2, 2), (2, 2))
    assert has_line_of_sight(grid, (0, 0), (6, 4))
    grid.set_kind(3, 2, "wall")
    assert not has_line_of_sight(grid, (0, 2), (6, 2))
    assert not has_line_of_sight(grid, (-1, 0), (2, 0))


# ---------------------------------------------------------------------------
# Fog of War
# ---------------------------------------------------------------------------


def test_fow_radius_reveal_and_per_player_isolation() -> None:
    """Gate: FoW radius reveal (DEFAULT_VISION_RADIUS=2, euclidean disc)."""
    grid = make_grid(9, 7)
    assert DEFAULT_VISION_RADIUS == 2
    newly = grid.reveal_around("p1", 4, 3)
    assert len(newly) == 13  # disc of radius 2
    for p in [(4, 3), (6, 3), (2, 3), (4, 5), (4, 1), (5, 4), (3, 2)]:
        assert grid.fow.is_revealed("p1", p), f"{p} should be revealed"
    for p in [(7, 3), (4, 6), (1, 3)]:
        assert not grid.fow.is_revealed("p1", p), f"{p} should stay fogged"
    # Per-player isolation: another character sees nothing.
    assert not grid.fow.is_revealed("p2", (4, 3))


def test_fow_reveal_updates_tile_rows() -> None:
    grid = make_grid(9, 7)
    grid.reveal_around("p1", 4, 3)
    assert grid.tile_at(4, 3).revealed is True
    assert grid.tile_at(7, 3).revealed is False


def test_fow_state_flags_roundtrip() -> None:
    grid = make_grid(9, 7)
    grid.reveal_around("p1", 4, 3)
    grid.reveal_around("p2", 0, 0)
    flags = grid.fow.to_state_flags()
    restored = FoWState.from_state_flags(flags)
    assert restored.revealed["p1"] == grid.fow.revealed["p1"]
    assert restored.revealed["p2"] == grid.fow.revealed["p2"]
    assert all(isinstance(s, str) and "," in s for s in flags["fow_revealed"]["p1"])


# ---------------------------------------------------------------------------
# resolve_player_movement: walking, FoW along path, trap/ambush interruption
# ---------------------------------------------------------------------------


def test_movement_walks_path_and_reveals_fog() -> None:
    grid = make_grid(9, 5)
    results = resolve_player_movement(grid, [order("p1", 0, 2, move_range=6, move_to=(6, 2))])
    (res,) = results
    assert res.status == "moved"
    assert (res.final_x, res.final_y) == (6, 2)
    assert len(res.path) == 7
    assert res.distance == 6
    assert grid.fow.is_revealed("p1", (3, 2))  # revealed mid-path
    assert grid.fow.is_revealed("p1", (8, 2))  # revealed around final tile


def test_movement_hidden_trap_early_stop() -> None:
    """Gate: movement halts early on a hidden-trap tile."""
    grid = make_grid(7, 1)
    trap = add_trap(grid, 3, 0)
    results = resolve_player_movement(grid, [order("p1", 0, 0, move_range=6, move_to=(5, 0))])
    (res,) = results
    assert res.status == "halted_trap"
    assert (res.final_x, res.final_y) == (3, 0)  # stepped ONTO the trap, then halted
    assert res.path == [(0, 0), (1, 0), (2, 0), (3, 0)]
    assert res.distance == 3
    assert res.triggered_trap_id == "trap_1"
    assert trap.state == "triggered"
    assert trap.is_hidden is False
    # The trap tile + surroundings are revealed after the trigger.
    assert grid.fow.is_revealed("p1", (3, 0))


def test_movement_ambush_line_of_sight() -> None:
    """§6.3: movement halts when a HIDDEN hostile gains line-of-sight in vision."""
    grid = make_grid(9, 3)
    # Ambusher hides OFF the walking row: the path stays walkable, but stepping
    # within vision radius + LOS of the hidden hostile halts the party.
    amb = add_enemy(grid, 5, 2, entity_id="amb1", hidden=True)
    results = resolve_player_movement(
        grid, [order("p1", 0, 1, move_range=8, move_to=(8, 1))], vision_radius=2
    )
    (res,) = results
    assert res.status == "ambush"
    assert (res.final_x, res.final_y) == (4, 1)  # 2 tiles from the ambusher, clear LOS
    assert res.ambush_entity_id == "amb1"
    assert amb.is_hidden is False  # spotted
    assert grid.fow.is_revealed("p1", (5, 2))


def test_movement_out_of_range_rejected() -> None:
    grid = make_grid(9, 1)
    results = resolve_player_movement(grid, [order("p1", 0, 0, move_range=3, move_to=(8, 0))])
    (res,) = results
    assert res.status == "rejected_no_path"
    assert (res.final_x, res.final_y) == (0, 0)
    assert res.path == [(0, 0)] and res.distance == 0


def test_movement_target_validation() -> None:
    """§6.3: adjacency/range validation against targeted entities/interactables."""
    grid = make_grid(11, 1)
    add_enemy(grid, 6, 0, entity_id="e1", hidden=False)
    chest = InteractableRow(
        interactable_id="obj1", kind="chest", name="Old Chest", x=3, y=0, state="pristine"
    )
    grid.add_interactable(chest)

    results = resolve_player_movement(
        grid,
        [
            # Enemy 5 tiles away, move_range 3 → unreachable.
            order("a", 0, 0, move_range=3, target_kind="entity", target_id="e1"),
            # Same target with enough range → move adjacent (never onto the enemy).
            order("b", 0, 0, move_range=6, target_kind="entity", target_id="e1"),
            # Chest target → closest valid tile (adjacent preferred over standing on).
            order("c", 0, 0, move_range=6, target_kind="interactable", target_id="obj1"),
            # Explicit move_to NOT adjacent to target → rejected, no movement.
            order("d", 0, 0, move_range=4, move_to=(1, 0), target_kind="interactable", target_id="obj1"),
        ],
    )
    a, b, c, d = results
    assert a.status == "rejected_target_unreachable" and (a.final_x, a.final_y) == (0, 0)
    assert b.status == "moved" and (b.final_x, b.final_y) == (5, 0)
    assert c.status == "moved" and (c.final_x, c.final_y) == (2, 0)
    assert d.status == "rejected_target_out_of_range" and (d.final_x, d.final_y) == (0, 0)


def test_movement_rejects_occupied_destination() -> None:
    grid = make_grid(7, 3)
    results = resolve_player_movement(
        grid,
        [
            order("p1", 1, 0, move_range=4, move_to=(3, 0)),
            order("p2", 0, 2, move_range=4, move_to=(3, 0)),  # p1 ends here
        ],
    )
    p1, p2 = results
    assert p1.status == "moved" and (p1.final_x, p1.final_y) == (3, 0)
    assert p2.status == "rejected_occupied"
    assert (p2.final_x, p2.final_y) == (0, 2)


def test_movement_no_move_still_reveals() -> None:
    grid = make_grid(7, 5)
    results = resolve_player_movement(grid, [order("p1", 2, 2)])
    (res,) = results
    assert res.status == "no_move"
    assert res.path == [(2, 2)] and res.distance == 0
    assert len(res.newly_revealed) == 13
    assert grid.fow.is_revealed("p1", (4, 2))
    assert not grid.fow.is_revealed("p1", (5, 2))


def test_movement_deterministic() -> None:
    def run():
        grid = generate_location_grid(seed=7)
        sp = grid.spawns[0]
        reach = get_reachable_tiles(grid, sp, 4)
        dest = sorted(p for p in reach if p != sp)[2]
        return resolve_player_movement(grid, [order("p1", sp[0], sp[1], move_range=4, move_to=dest)])

    first, second = run(), run()
    assert first == second


# ---------------------------------------------------------------------------
# Spatial Digest
# ---------------------------------------------------------------------------


def test_digest_sanity() -> None:
    grid = generate_location_grid(seed=11, party_size=2)
    orders = []
    for i, sp in enumerate(grid.spawns[:2]):
        reach = get_reachable_tiles(grid, sp, 4)
        far = sorted((p for p in reach if p != sp), key=lambda p: (abs(p[0] - sp[0]) + abs(p[1] - sp[1]), p))
        dest = far[min(2, len(far) - 1)]
        orders.append(order(f"hero{i + 1}", sp[0], sp[1], move_range=4, move_to=dest))
    results = resolve_player_movement(grid, orders)
    digest = build_spatial_digest(grid, results, turn_number=1)

    assert 100 < len(digest) <= DIGEST_CHAR_BUDGET
    assert "HERO1" in digest and "HERO2" in digest  # names via order.name
    assert "moved" in digest
    assert "FOG:" in digest
    assert any(ent.name in digest for ent in grid.entities)
    assert digest.startswith("SPATIAL DIGEST")


def test_digest_respects_char_budget_under_load() -> None:
    grid = generate_location_grid(
        width=24, height=24, seed=3, party_size=8, enemy_count=10, npc_count=4, interactable_count=4
    )
    orders = [order(f"c{i}", sp[0], sp[1]) for i, sp in enumerate(grid.spawns)]
    results = resolve_player_movement(grid, orders)
    digest = build_spatial_digest(grid, results)
    assert len(digest) <= DIGEST_CHAR_BUDGET


# ---------------------------------------------------------------------------
# Persistence row shapes (plan §4A) + frozen-protocol compatibility
# ---------------------------------------------------------------------------


def test_persistence_bundle_json_shape() -> None:
    grid = generate_location_grid(seed=5)
    grid.reveal_around("c1", *grid.spawns[0])
    bundle = grid.persistence_bundle()

    assert set(bundle) >= {
        "grid_width",
        "grid_height",
        "biome",
        "seed",
        "grid_tiles_json",
        "interactables_json",
        "grid_entities",
        "state_flags_json",
        "spawns",
        "exits",
        "discovered",
    }
    # locations.grid_tiles_json row shape (superset of the frozen GridTile fields).
    assert len(bundle["grid_tiles_json"]) == grid.width * grid.height
    assert set(bundle["grid_tiles_json"][0]) >= {"x", "y", "kind", "walkable", "revealed"}
    # grid_entities rows mirror the §4A DDL columns (campaign/location stamped by V1).
    ent = bundle["grid_entities"][0]
    assert set(ent) >= {
        "entity_id",
        "kind",
        "srd_slug",
        "npc_id",
        "name",
        "sprite_id",
        "pos_x",
        "pos_y",
        "hp_current",
        "hp_max",
        "armor_class",
        "is_hostile",
        "is_hidden",
        "is_alive",
        "conditions",
    }
    # locations.interactables_json rows.
    assert set(bundle["interactables_json"][0]) >= {
        "interactable_id",
        "kind",
        "name",
        "state",
        "x",
        "y",
        "is_hidden",
    }
    # Whole bundle must be JSON-serializable for the repositories.
    json.dumps(bundle)


def test_protocol_projections_build_frozen_snapshot() -> None:
    """Read-only reuse of the FROZEN contract: projections must construct valid models."""
    grid = generate_location_grid(seed=9)
    grid.reveal_around("c1", *grid.spawns[0])
    snapshot = GridSnapshot(
        tiles=[tile_to_protocol(t) for t in grid.tiles],
        entities=[entity_to_protocol(e) for e in grid.entities],
        interactables=[interactable_to_protocol(i) for i in grid.interactables],
    )
    assert len(snapshot.tiles) == grid.width * grid.height
    assert len(snapshot.entities) == len(grid.entities)
    json.loads(snapshot.model_dump_json())
    # Projections carry exactly the frozen fields (no secret surface).
    tile = snapshot.tiles[0]
    assert set(tile.model_dump()) == {"x", "y", "walkable", "revealed"}