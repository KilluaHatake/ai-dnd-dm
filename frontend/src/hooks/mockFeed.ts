/**
 * Mock feed for UI development without the live backend (tasks V4 + V6).
 *
 * `createMockFeed()` generates a typed ServerMessage sequence straight from the
 * FROZEN contract (frontend/src/types/protocol.ts, V0.2): auth → LOBBY beat
 * (character-builder window) → WORLD_GEN → post-worldgen snapshot → NARRATING
 * chunk stream → COLLECTING_ACTIONS + grid_update → ADJUDICATING →
 * dice_prompt → ROLLING_DICE (wide window for the Roll button) → dice_result
 * ×2 → RESOLVING → state_delta_applied → next-turn loop head.
 *
 * `createRewindSegment()` is the V6 "rewind moment": the restored-state
 * segment the hub would send after `host_override: rewind_last_turn` (plan
 * §8 Time Machine). `MockSocket`'s `splice` option delivers it causally when
 * the host screen sends that override, so flows can assert click → restore.
 *
 * `MockSocket` is a drop-in SocketLike that replays the feed on timers, so
 * `useGameSocket` exercises its real connect/auth/reconnect code paths in
 * mock mode. Mock mode is selected by `?mock=1` (URL) or VITE_MOCK_FEED=1.
 */
import type {
  ActiveLocation,
  AuthRole,
  CampaignPublicState,
  ClientMessage,
  GridSnapshot,
  PartyMemberHUD,
  Point,
  QuestPublic,
  ServerMessage,
  WorldClockPublic,
} from "../types/protocol";

export interface MockFeedMessage {
  msg: ServerMessage;
  /** pacing AFTER this message (gap until the next one), ms (scaled by stepDelayMs). */
  delayMs?: number;
}

export interface MockFeedOptions {
  role?: AuthRole;
  roomCode?: string;
  /** scales every delay; pass 0 in tests. Default 240. */
  stepDelayMs?: number;
}

const GRID_W = 8;
const GRID_H = 8;
const WALLS = new Set(["1,1", "1,2", "6,6", "2,4"]);

function gridTiles(): GridSnapshot["tiles"] {
  const tiles: GridSnapshot["tiles"] = [];
  for (let y = 0; y < GRID_H; y += 1) {
    for (let x = 0; x < GRID_W; x += 1) {
      const nearFighter = Math.abs(x - 3) + Math.abs(y - 4) <= 2;
      const nearRogue = Math.abs(x - 5) + Math.abs(y - 6) <= 2;
      tiles.push({
        x,
        y,
        walkable: !WALLS.has(`${x},${y}`),
        revealed: nearFighter || nearRogue,
      });
    }
  }
  return tiles;
}

function campaign(overrides: Partial<CampaignPublicState> & { roomCode: string }): CampaignPublicState {
  return {
    room_code: overrides.roomCode,
    title: "The Sunken Bell",
    setting_summary:
      "Brackwater, a frontier town drinking from a well that was bricked up two generations ago.",
    tone: "gritty-hopeful",
    world_day: 1,
    time_of_day: "dusk",
    weather: "clear",
    phase: "LOBBY",
    turn_number: 0,
    ...overrides,
  };
}

const LOCATION: ActiveLocation = {
  location_id: "loc_gilded_tankard",
  name: "The Gilded Tankard",
  biome: "tavern",
  mood: "calm",
  backdrop_id: "tavern_calm",
};

const PARTY: PartyMemberHUD[] = [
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
    pos_x: 3,
    pos_y: 4,
    stats: { str: 16, dex: 10, con: 14, int: 8, wis: 10, cha: 12 },
    token_color: "#dc2626",
    sprite_id: "sprite_fighter",
    portrait_id: "portrait_fighter",
    conditions: [],
    is_alive: true,
  },
  {
    character_id: "char_rogue",
    name: "Syla",
    player_name: "bob",
    race: "elf",
    char_class: "rogue",
    level: 2,
    hp_current: 16,
    hp_max: 16,
    armor_class: 14,
    pos_x: 5,
    pos_y: 6,
    stats: { str: 8, dex: 17, con: 12, int: 13, wis: 11, cha: 10 },
    token_color: "#475569",
    sprite_id: "sprite_rogue",
    portrait_id: "portrait_rogue",
    conditions: [],
    is_alive: true,
  },
];

const QUESTS: QuestPublic[] = [
  {
    quest_id: "q_sunken_bell",
    title: "The Sunken Bell",
    quest_type: "main",
    status: "active",
    current_stage_id: "stage_2",
  },
];

const CLOCKS: WorldClockPublic[] = [
  { clock_id: "clk_ritual", name: "Ritual beneath the well", segments_filled: 2, segments_total: 6, is_triggered: false },
  { clock_id: "clk_suspicion", name: "Town suspicion", segments_filled: 1, segments_total: 6, is_triggered: false },
];

/**
 * Post-worldgen grid fixture — a FRESH copy per call (the base feed and the
 * rewind segment must not share mutable structures).
 */
function buildPostWorldgenGrid(): GridSnapshot {
  return {
    tiles: gridTiles(),
    entities: [
      {
        entity_id: "ent_goblin_1",
        name: "Cellar goblin",
        kind: "enemy",
        x: 4,
        y: 3,
        hp_current: 7,
        hp_max: 7,
        sprite_id: "sprite_goblin",
        is_hostile: true,
        is_alive: true,
        is_hidden: true,
      },
      {
        // sprite_merchant has no manifest entry → exercises the assetLoader
        // procedural fallback in mock-driven UI work.
        entity_id: "ent_marla",
        name: "Marla",
        kind: "npc",
        x: 6,
        y: 2,
        hp_current: 22,
        hp_max: 22,
        sprite_id: "sprite_merchant",
        is_hostile: false,
        is_alive: true,
        is_hidden: false,
      },
    ],
    interactables: [
      { interactable_id: "int_well", name: "Old well", state: "covered", x: 4, y: 2 },
      { interactable_id: "int_cellar_door", name: "Cellar door", state: "ajar", x: 2, y: 6 },
    ],
  };
}
/**
 * The scripted turn-loop fixture. Every object is checked against the frozen
 * ServerMessage union by tsc — drift here breaks the build, not runtime.
 */
export function createMockFeed(options: MockFeedOptions = {}): MockFeedMessage[] {
  const { role = "player", roomCode = "DEMO01", stepDelayMs = 240 } = options;
  const d = (ms: number) => Math.round(ms * (stepDelayMs / 240));

  const postWorldgenGrid = buildPostWorldgenGrid();

  const narration = (turn: number, speaker: string, portraitId: string | null, text: string): MockFeedMessage => ({
    msg: {
      type: "narration_text_chunk",
      turn_number: turn,
      speaker,
      portrait_id: portraitId,
      text_delta: text,
    },
    delayMs: d(320),
  });

  const phase = (
    p: CampaignPublicState["phase"],
    turn: number,
    timer: number | null,
    /** gap AFTER this beat (delayMs semantics); widen for interaction windows. */
    delay = 200,
  ): MockFeedMessage => ({
    msg: { type: "phase_changed", phase: p, turn_number: turn, timer_seconds: timer },
    delayMs: d(delay),
  });

  const moves: Point[] = [
    { x: 3, y: 5 },
    { x: 4, y: 5 },
  ];

  return [
    // 1. auth handshake result (D3: auth in first message, no query secrets)
    {
      msg: {
        type: "auth_result",
        ok: true,
        role,
        error: null,
        character_id: role === "player" ? "char_fighter" : null,
        player_token: role === "player" ? "mock_player_token_1" : null,
      },
      delayMs: d(120),
    },
    // lobby beat: explicit LOBBY phase — the character-builder window opens here
    phase("LOBBY", 0, null),
    // 2. pre-worldgen snapshot (grid/location null, empty party)
    {
      msg: {
        type: "state_snapshot",
        campaign: campaign({ roomCode, phase: "LOBBY", turn_number: 0 }),
        location: null,
        grid: null,
        party: [],
        quests: [],
        world_clocks: [],
      },
      delayMs: d(400),
    },
    // 3. worldgen starts
    phase("WORLD_GEN", 0, null),
    // 4. worldgen done → full snapshot (authoritative resync shape)
    {
      msg: {
        type: "state_snapshot",
        campaign: campaign({ roomCode, phase: "NARRATING", turn_number: 1 }),
        location: LOCATION,
        grid: postWorldgenGrid,
        party: PARTY,
        quests: QUESTS,
        world_clocks: CLOCKS,
      },
      delayMs: d(450),
    },
    // 5. opening narration, streaming chunks
    phase("NARRATING", 1, null),
    narration(1, "GM", null, "The Gilded Tankard falls quiet as dusk settles over Brackwater."),
    narration(1, "GM", null, " Behind you, the old well-chain creaks — a sound no wind made."),
    narration(1, "GM", null, " Marla avoids your eyes across the counter, her hammer still."),
    narration(1, "GM", null, " From the cellar door comes three slow knocks."),
    narration(1, "Marla", "portrait_blacksmith", "You hear it too, then. ...Keep your coin close and your lamp closer tonight."),
    // 6. action window + grid activity
    phase("COLLECTING_ACTIONS", 1, 45),
    {
      msg: {
        type: "grid_update",
        turn_number: 1,
        token_moves: [{ entity_id: "char_fighter", path: [{ x: 3, y: 4 }, ...moves] }],
        revealed_tiles: [
          { x: 3, y: 5 },
          { x: 4, y: 5 },
          { x: 4, y: 4 },
          { x: 5, y: 5 },
          { x: 2, y: 5 },
        ],
        interactables_updated: [{ interactable_id: "int_well", new_state: "displaced" }],
        reachable_tiles: [
          { x: 3, y: 5 },
          { x: 5, y: 5 },
          { x: 4, y: 4 },
          { x: 4, y: 6 },
          { x: 2, y: 5 },
          { x: 5, y: 4 },
          { x: 6, y: 5 },
        ],
      },
      // Wide ACTION window: delayMs paces the gap AFTER grid_update, so the
      // tile-tap → action-sheet → lock-in flow has ~2.4s before ADJUDICATING.
      delayMs: d(2400),
    },
    // 7. adjudication → dice prompts → rolls → resolution
    phase("ADJUDICATING", 1, null),
    {
      msg: {
        type: "dice_prompt",
        checks: [
          {
            check_id: "chk_1",
            character_id: "char_fighter",
            skill: "Perception",
            dc: 13,
            reason: "The knocks come again — you catch the smell of wet stone beneath the floorboards.",
            modifier: 2,
          },
          {
            check_id: "chk_2",
            character_id: "char_rogue",
            skill: "Sleight of Hand",
            dc: 15,
            reason: "Lift the well cover without a sound.",
            modifier: 5,
          },
        ],
      },
      delayMs: d(400),
    },
    // Wide window ON the phase entry: delayMs paces the gap AFTER this message,
    // so the player's Roll button stays reachable for ~2.2s before the first
    // scripted dice_result (plan §11 "pulsing Roll d20 overlay").
    phase("ROLLING_DICE", 1, 20, 2200),
    {
      msg: {
        type: "dice_result",
        check_id: "chk_1",
        character_id: "char_fighter",
        natural_roll: 17,
        modifier: 2,
        total: 19,
        dc: 13,
        outcome: "success",
      },
      // Brief gap to the second result — the wide rolling window lives on the
      // ROLLING_DICE phase entry above (delayMs paces the message AFTER it).
      delayMs: d(300),
    },
    {
      msg: {
        type: "dice_result",
        check_id: "chk_2",
        character_id: "char_rogue",
        natural_roll: 4,
        modifier: 5,
        total: 9,
        dc: 15,
        outcome: "failure",
      },
      delayMs: d(300),
    },
    phase("RESOLVING", 1, null),
    {
      msg: {
        type: "state_delta_applied",
        badges: [
          { label: "-3 HP", target_x: 4, target_y: 4, source_x: 4, source_y: 3, vfx: "slash" },
          { label: "+1 Loot", target_x: 4, target_y: 4, source_x: null, source_y: null, vfx: "loot" },
        ],
      },
      delayMs: d(350),
    },
    // 8. next turn begins (loop head for V6 screens)
    phase("NARRATING", 2, null),
    narration(2, "GM", null, "The well cover slides aside. Cold air breathes up from the dark — and something breathes back."),
    phase("COLLECTING_ACTIONS", 2, 45),
  ];
}

/**
 * The "rewind moment" segment (task V6 mock feed): what the hub sends after a
 * successful `host_override: rewind_last_turn` — a fresh `state_snapshot`
 * restoring the pre-turn state (plan §8 Time Machine: the server atomically
 * restores `pre_turn_snapshot_json` and broadcasts a fresh snapshot), plus the
 * phase/narration beats that make the restoration observable in the UI.
 *
 * Delivered by `MockSocket`'s splice when the host screen sends the override
 * (see useGameSocket `mockSplice`), so e2e flows assert causality:
 * click Rewind → restored state arrives. Contract-typed like everything else.
 */
export function createRewindSegment(options: MockFeedOptions = {}): MockFeedMessage[] {
  const { roomCode = "DEMO01", stepDelayMs = 240 } = options;
  const d = (ms: number) => Math.round(ms * (stepDelayMs / 240));
  return [
    {
      msg: { type: "phase_changed", phase: "NARRATING", turn_number: 1, timer_seconds: null },
      delayMs: d(200),
    },
    {
      msg: {
        type: "state_snapshot",
        campaign: campaign({ roomCode, phase: "NARRATING", turn_number: 1 }),
        location: LOCATION,
        grid: buildPostWorldgenGrid(),
        party: PARTY,
        quests: QUESTS,
        world_clocks: CLOCKS,
      },
      delayMs: d(350),
    },
    {
      msg: {
        type: "narration_text_chunk",
        turn_number: 1,
        speaker: "GM",
        portrait_id: null,
        text_delta:
          " Time folds inward. The knocks un-ring, the well cover settles back into the stone — " +
          "the night starts over, and only the GM remembers how it ended.",
      },
      delayMs: d(320),
    },
  ];
}

// ---------------------------------------------------------------------------
// MockSocket — SocketLike replaying a feed on timers
// ---------------------------------------------------------------------------

/** Minimal WebSocket surface `useGameSocket` relies on (real WS fits structurally). */
export interface SocketLike {
  send(data: string): void;
  close(code?: number, reason?: string): void;
  addEventListener(type: "open" | "message" | "close" | "error", listener: (ev: unknown) => void): void;
  removeEventListener(type: "open" | "message" | "close" | "error", listener: (ev: unknown) => void): void;
  readonly readyState: number;
}

export interface MockSocketOptions {
  /** ms between open and the first message; also the default per-message pace. */
  stepDelayMs?: number;
  /** false → caller drives with pumpAll() (deterministic tests). Default true. */
  autostart?: boolean;
  /**
   * Causal mock responses: called with every client frame while OPEN; the
   * returned messages are appended to the replay queue (played after any
   * pending base-feed remainder). Used for the rewind moment — the host's
   * `host_override: rewind_last_turn` splices in the restored snapshot.
   */
  splice?: (msg: ClientMessage) => MockFeedMessage[];
}

export class MockSocket implements SocketLike {
  readyState = 0; // CONNECTING (WebSocket semantics)
  /** every send() payload, in order (auth frame first). */
  readonly sent: string[] = [];

  private listeners: Record<"open" | "message" | "close" | "error", Set<(ev: unknown) => void>> = {
    open: new Set(),
    message: new Set(),
    close: new Set(),
    error: new Set(),
  };
  private queue: MockFeedMessage[];
  private timer: ReturnType<typeof setTimeout> | null = null;
  private stepDelayMs: number;
  private started = false;
  private splice: ((msg: ClientMessage) => MockFeedMessage[]) | undefined;

  constructor(feed: MockFeedMessage[], options: MockSocketOptions = {}) {
    this.queue = [...feed];
    this.stepDelayMs = options.stepDelayMs ?? 240;
    if (options.autostart !== false) this.start();
    this.splice = options.splice;
  }

  private start(): void {
    if (this.started) return;
    this.started = true;
    this.timer = setTimeout(() => {
      this.timer = null;
      if (this.readyState !== 0) return;
      this.readyState = 1; // OPEN
      this.emit("open", {});
      this.deliverNext();
    }, Math.max(0, this.stepDelayMs));
  }

  private deliverNext(): void {
    if (this.readyState !== 1) return;
    const next = this.queue.shift();
    if (!next) return; // feed exhausted → stay open, idle (timer stays null so splices can reschedule)
    this.emit("message", { data: JSON.stringify(next.msg) });
    this.timer = setTimeout(() => {
      this.timer = null;
      this.deliverNext();
    }, Math.max(0, next.delayMs ?? this.stepDelayMs));
  }

  /** Synchronously deliver open + all pending messages (deterministic tests). */
  pumpAll(): void {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    if (this.readyState === 0) {
      this.readyState = 1;
      this.emit("open", {});
    }
    while (this.queue.length > 0 && this.readyState === 1) {
      const next = this.queue.shift();
      if (!next) break;
      this.emit("message", { data: JSON.stringify(next.msg) });
    }
  }

  /** Deliver an arbitrary raw frame (e.g. malformed JSON) to message listeners. */
  emitRaw(data: string): void {
    this.emit("message", { data });
  }

  /** Simulate an unexpected server-side close (drives reconnect logic). */
  simulateClose(code: number, reason = ""): void {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    if (this.readyState === 3) return;
    this.readyState = 3;
    this.emit("close", { code, reason });
  }

  send(data: string): void {
    this.sent.push(data);
    // Causal mock responses: a splice may append messages to the replay queue
    // (e.g. the host's rewind_last_turn → restored state_snapshot). Never let
    // a bad frame or a throwing splice break send().
    if (!this.splice || this.readyState !== 1) return;
    let msg: ClientMessage;
    try {
      msg = JSON.parse(data) as ClientMessage;
    } catch {
      return;
    }
    let extra: MockFeedMessage[];
    try {
      extra = this.splice(msg) ?? [];
    } catch {
      return;
    }
    if (extra.length === 0) return;
    this.queue.push(...extra);
    if (this.timer === null) {
      this.timer = setTimeout(() => {
        this.timer = null;
        this.deliverNext();
      }, Math.max(0, extra[0].delayMs ?? this.stepDelayMs));
    }
  }

  close(code = 1000, reason = ""): void {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    if (this.readyState === 3) return;
    this.readyState = 3;
    this.emit("close", { code, reason });
  }

  addEventListener(type: "open" | "message" | "close" | "error", listener: (ev: unknown) => void): void {
    this.listeners[type].add(listener);
  }

  removeEventListener(type: "open" | "message" | "close" | "error", listener: (ev: unknown) => void): void {
    this.listeners[type].delete(listener);
  }

  private emit(type: "open" | "message" | "close" | "error", ev: unknown): void {
    for (const listener of [...this.listeners[type]]) listener(ev);
  }
}

// ---------------------------------------------------------------------------
// Mock-mode selection (URL param or Vite flag)
// ---------------------------------------------------------------------------

/**
 * Mock feed is on when `?mock=1` (or `?mock=true`) is in the URL, or when
 * VITE_MOCK_FEED=1/true at build/dev time. Everything else → real socket.
 */
export function isMockFeedEnabled(
  search?: string,
  env: Record<string, string | undefined> = import.meta.env,
): boolean {
  const query = search ?? (typeof window !== "undefined" ? window.location.search : "");
  const value = new URLSearchParams(query).get("mock");
  if (value === "1" || value === "true") return true;
  const flag = env.VITE_MOCK_FEED;
  return flag === "1" || flag === "true";
}