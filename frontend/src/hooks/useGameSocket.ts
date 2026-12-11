/**
 * useGameSocket — reconnecting WebSocket hook + minimal game-state store
 * speaking the FROZEN v0.2 contract (frontend/src/types/protocol.ts).
 *
 * Transport (docs/contract-freeze.md D3): connect to the room's WS route —
 * `resolveSocketUrl(roomCode)` (same-origin `/ws/{room_code}` by default,
 * wss when the page is https; VITE_WS_URL / VITE_API_BASE overrides for a
 * direct backend). Path param only, NO query-string secrets. The first frame
 * on every (re)connect is `auth` (role + token); the hub answers
 * `auth_result` and, on success, pushes a fresh `state_snapshot` (reconnect
 * catch-up). Player tokens ROTATE: a successful player auth carries a new
 * `player_token`, which this hook remembers (state.playerToken) and uses for
 * the next reconnect — consumers persist it across reloads (lib/session.ts).
 *
 * Close codes: 4401 auth_required, 4402 auth_failed, 4408 auth_timeout,
 * 4409 replaced. 4402/4409 are terminal (no reconnect; the close details
 * land in `state.terminalClose` for the error banner); everything else
 * retries with capped exponential backoff + jitter.
 *
 * Mock mode (`?mock=1` / VITE_MOCK_FEED=1, see hooks/mockFeed.ts) replays a
 * contract-shaped fixture through the same code paths — no backend needed.
 *
 * Rendering obligation for consumers (V6): GM text arrives as plain strings —
 * render with text nodes only, never dangerouslySetInnerHTML.
 */
import { useCallback, useEffect, useReducer, useRef } from "react";
import type {
  ActiveLocation,
  AuthErrorCode,
  AuthMessage,
  AuthRole,
  CampaignPublicState,
  ClientMessage,
  DiceCheck,
  DiceResultMessage,
  DeltaBadge,
  GamePhase,
  GridSnapshot,
  NarrationTextChunkMessage,
  PartyMemberHUD,
  Point,
  QuestPublic,
  ServerMessage,
  WorldClockPublic,
} from "../types/protocol";
import {
  createMockFeed,
  isMockFeedEnabled,
  MockSocket,
  type MockFeedMessage,
  type SocketLike,
} from "./mockFeed";

// ---------------------------------------------------------------------------
// Close codes (frozen in backend/app/ws/protocol.py; mirrored here for the
// client's reconnect policy — the parity test owns the Python side).
// ---------------------------------------------------------------------------

export const WS_CLOSE = {
  AUTH_REQUIRED: 4401,
  AUTH_FAILED: 4402,
  AUTH_TIMEOUT: 4408,
  REPLACED: 4409,
} as const;

/** Terminal closes: reconnecting would just get rejected again. */
const FATAL_CLOSE_CODES = new Set<number>([WS_CLOSE.AUTH_FAILED, WS_CLOSE.REPLACED]);

// ---------------------------------------------------------------------------
// Game state store
// ---------------------------------------------------------------------------

export interface NarrationLine {
  turn_number: number;
  /** "GM" or an NPC name per the frozen contract. */
  speaker: string;
  portrait_id: string | null;
  /** concatenated text_delta chunks for this speaker turn. */
  text: string;
}

export interface GameState {
  connection: "idle" | "connecting" | "open" | "reconnecting" | "closed" | "error";
  /** Details of the terminal close that produced connection === "error". */
  terminalClose: { code: number; reason: string } | null;
  role: AuthRole | null;
  authError: AuthErrorCode | null;
  characterId: string | null;
  /** latest rotated player token (auth_result), memory-only. */
  playerToken: string | null;
  campaign: CampaignPublicState | null;
  location: ActiveLocation | null;
  grid: GridSnapshot | null;
  party: PartyMemberHUD[];
  quests: QuestPublic[];
  worldClocks: WorldClockPublic[];
  phase: GamePhase | null;
  turnNumber: number;
  timerSeconds: number | null;
  /** bounded narration buffer (oldest lines trimmed). */
  narration: NarrationLine[];
  dicePrompts: DiceCheck[];
  diceResults: DiceResultMessage[];
  badges: DeltaBadge[];
  reachableTiles: Point[];
  lastPlayerReady: {
    character_id: string;
    character_name: string;
    ready_count: number;
    total_count: number;
  } | null;
  /** count of successfully applied server messages (debug/telemetry). */
  messageCount: number;
}

const NARRATION_MAX_LINES = 120;
const NARRATION_MAX_LINE_CHARS = 4000;
const DICE_RESULTS_MAX = 50;

export const initialGameState: GameState = {
  connection: "idle",
  terminalClose: null,
  role: null,
  authError: null,
  characterId: null,
  playerToken: null,
  campaign: null,
  location: null,
  grid: null,
  party: [],
  quests: [],
  worldClocks: [],
  phase: null,
  turnNumber: 0,
  timerSeconds: null,
  narration: [],
  dicePrompts: [],
  diceResults: [],
  badges: [],
  reachableTiles: [],
  lastPlayerReady: null,
  messageCount: 0,
};

function applyNarrationChunk(state: GameState, msg: NarrationTextChunkMessage): GameState {
  const narration = [...state.narration];
  const last = narration[narration.length - 1];
  if (last && last.turn_number === msg.turn_number && last.speaker === msg.speaker) {
    narration[narration.length - 1] = {
      ...last,
      text: (last.text + msg.text_delta).slice(0, NARRATION_MAX_LINE_CHARS),
    };
  } else {
    narration.push({
      turn_number: msg.turn_number,
      speaker: msg.speaker,
      portrait_id: msg.portrait_id,
      text: msg.text_delta.slice(0, NARRATION_MAX_LINE_CHARS),
    });
  }
  const trimmed = narration.length > NARRATION_MAX_LINES ? narration.slice(-NARRATION_MAX_LINES) : narration;
  return { ...state, narration: trimmed };
}

function applyGridUpdate(state: GameState, msg: Extract<ServerMessage, { type: "grid_update" }>): GameState {
  if (!state.grid) {
    // grid-less (pre-worldgen or filtered player copy): keep reachables only.
    return { ...state, reachableTiles: msg.reachable_tiles, turnNumber: msg.turn_number };
  }
  const grid: GridSnapshot = {
    tiles: state.grid.tiles.map((tile) => {
      const revealed = msg.revealed_tiles.some((p) => p.x === tile.x && p.y === tile.y);
      return revealed && !tile.revealed ? { ...tile, revealed: true } : tile;
    }),
    entities: state.grid.entities.map((entity) => {
      const move = msg.token_moves.find((m) => m.entity_id === entity.entity_id);
      if (!move || move.path.length === 0) return entity;
      const end = move.path[move.path.length - 1];
      return { ...entity, x: end.x, y: end.y };
    }),
    interactables: state.grid.interactables.map((item) => {
      const update = msg.interactables_updated.find((u) => u.interactable_id === item.interactable_id);
      return update ? { ...item, state: update.new_state } : item;
    }),
  };
  const party = state.party.map((member) => {
    const move = msg.token_moves.find((m) => m.entity_id === member.character_id);
    if (!move || move.path.length === 0) return member;
    const end = move.path[move.path.length - 1];
    return { ...member, pos_x: end.x, pos_y: end.y };
  });
  return { ...state, grid, party, reachableTiles: msg.reachable_tiles, turnNumber: msg.turn_number };
}

/**
 * Pure protocol reducer (frozen ServerMessage → GameState). Exported for unit
 * tests; the hook wraps it with connection-lifecycle actions.
 */
export function gameReducer(state: GameState, msg: ServerMessage): GameState {
  switch (msg.type) {
    case "auth_result": {
      if (!msg.ok) {
        return { ...state, authError: msg.error, role: msg.role ?? state.role };
      }
      return {
        ...state,
        role: msg.role,
        authError: null,
        characterId: msg.character_id,
        // D3 rotation: prefer the freshly issued token, keep the old one otherwise.
        playerToken: msg.player_token ?? state.playerToken,
      };
    }
    case "state_snapshot": {
      // Authoritative resync (also sent by the hub after every successful reauth).
      return {
        ...state,
        campaign: msg.campaign,
        location: msg.location,
        grid: msg.grid,
        party: msg.party,
        quests: msg.quests,
        worldClocks: msg.world_clocks,
        phase: msg.campaign.phase,
        turnNumber: msg.campaign.turn_number,
      };
    }
    case "phase_changed":
      return { ...state, phase: msg.phase, turnNumber: msg.turn_number, timerSeconds: msg.timer_seconds };
    case "grid_update":
      return applyGridUpdate(state, msg);
    case "narration_text_chunk":
      return applyNarrationChunk(state, msg);
    case "dice_prompt":
      return { ...state, dicePrompts: msg.checks };
    case "dice_result":
      return {
        ...state,
        diceResults: [...state.diceResults, msg].slice(-DICE_RESULTS_MAX),
        dicePrompts: state.dicePrompts.filter((c) => c.check_id !== msg.check_id),
      };
    case "state_delta_applied":
      return { ...state, badges: msg.badges };
    case "player_ready":
      return {
        ...state,
        lastPlayerReady: {
          character_id: msg.character_id,
          character_name: msg.character_name,
          ready_count: msg.ready_count,
          total_count: msg.total_count,
        },
      };
    default:
      return state;
  }
}

/** Store action: protocol message OR connection lifecycle (never on the wire). */
type GameAction =
  | { type: "apply"; msg: ServerMessage }
  | { type: "connection"; connection: GameState["connection"] }
  | { type: "terminal"; close: { code: number; reason: string } | null };

function gameStoreReducer(state: GameState, action: GameAction): GameState {
  if (action.type === "connection") {
    return { ...state, connection: action.connection };
  }
  if (action.type === "terminal") {
    return { ...state, terminalClose: action.close };
  }
  const next = gameReducer(state, action.msg);
  // unknown message types fall through gameReducer unchanged — don't count them
  return next === state ? state : { ...next, messageCount: state.messageCount + 1 };
}

// ---------------------------------------------------------------------------
// URL helpers
// ---------------------------------------------------------------------------

/** `wss://<hostname>:8000/ws/{room_code}` (ws: for http pages). No query secrets.
 * Direct-backend fallback (documented); `resolveSocketUrl` is the default. */
export function defaultSocketUrl(
  roomCode: string,
  loc: { protocol: string; hostname: string } =
    typeof window !== "undefined"
      ? window.location
      : { protocol: "http:", hostname: "localhost" },
): string {
  const scheme = loc.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${loc.hostname}:8000/ws/${encodeURIComponent(roomCode)}`;
}

/**
 * Real-mode WS URL resolution (V6b), in priority order:
 *  1. `VITE_WS_URL` — explicit base WITHOUT the room code (e.g.
 *     "ws://127.0.0.1:8123/ws"); the code is appended as the path param.
 *  2. `VITE_API_BASE` — derive ws/wss from the REST origin (http→ws,
 *     https→wss, host:port preserved).
 *  3. Same-origin (default): `${ws|wss}://{location.host}/ws/{room_code}`.
 *     The Vite dev/preview proxy (vite.config.ts, BACKEND_ORIGIN) forwards
 *     /ws to the backend with ws:true, and a single-process deployment
 *     serves the route natively — so the browser never needs CORS and the
 *     scheme always follows the page (wss on https, per D3).
 */
export function resolveSocketUrl(roomCode: string): string {
  const env = import.meta.env;
  const explicit = env.VITE_WS_URL;
  if (typeof explicit === "string" && explicit.length > 0) {
    return `${explicit.replace(/\/+$/, "")}/${encodeURIComponent(roomCode)}`;
  }
  const apiBase = env.VITE_API_BASE;
  if (typeof apiBase === "string" && apiBase.length > 0) {
    try {
      const u = new URL(apiBase);
      const scheme = u.protocol === "https:" ? "wss" : "ws";
      return `${scheme}://${u.host}/ws/${encodeURIComponent(roomCode)}`;
    } catch {
      /* malformed override — fall through to same-origin */
    }
  }
  const loc =
    typeof window !== "undefined"
      ? window.location
      : { protocol: "http:", host: "localhost" };
  const scheme = loc.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${loc.host}/ws/${encodeURIComponent(roomCode)}`;
}

// ---------------------------------------------------------------------------
// Hook
// ---------------------------------------------------------------------------

export interface UseGameSocketOptions {
  roomCode: string;
  role: AuthRole;
  /** host token (static, delivered out-of-band at campaign creation). */
  hostToken?: string | null;
  /** player token for first auth; rotated tokens are tracked internally. */
  playerToken?: string | null;
  /** full ws url; default defaultSocketUrl(roomCode). */
  url?: string;
  /** mock feed mode; default isMockFeedEnabled() (?mock=1 / VITE_MOCK_FEED). */
  mock?: boolean;
  /** set false to keep the hook mounted but disconnected. Default true. */
  enabled?: boolean;
  /** custom fixture (tests); default createMockFeed(). */
  feed?: MockFeedMessage[];
  /**
   * Mock-mode causal responses: called with every C2S frame; the returned
   * messages are spliced into the mock replay (see MockSocketOptions.splice).
   * Host screens use it for the rewind moment (host_override → restored
   * snapshot); player-safe state never sees host-scoped data this way.
   */
  mockSplice?: (msg: ClientMessage) => MockFeedMessage[];
  /** mock pacing in ms (tests: 0). */
  stepDelayMs?: number;
  /** reconnect backoff tuning (tests shrink these). */
  reconnectBaseMs?: number;
  reconnectMaxMs?: number;
  reconnectJitterMs?: number;
  /** advanced: supply your own socket (tests). Takes precedence over mock. */
  socketFactory?: () => SocketLike;
  /** observe every applied server message. */
  onMessage?: (msg: ServerMessage) => void;
  onError?: (err: unknown) => void;
}

export interface UseGameSocketResult {
  state: GameState;
  /** queue a C2S message (buffered until the socket is open). */
  send: (msg: ClientMessage) => void;
  /** manual reconnect (resets backoff). */
  reconnect: () => void;
  /** tear down permanently (effect cleanup does this automatically). */
  disconnect: () => void;
}

const OUTBOX_MAX = 50;

export function useGameSocket(options: UseGameSocketOptions): UseGameSocketResult {
  const [state, dispatch] = useReducer(gameStoreReducer, initialGameState);

  const optsRef = useRef(options);
  optsRef.current = options;
  const stateRef = useRef(state);
  stateRef.current = state;

  const sockRef = useRef<SocketLike | null>(null);
  const connectRef = useRef<() => void>(() => {});
  const attemptRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const outboxRef = useRef<ClientMessage[]>([]);
  const disposedRef = useRef(false);

  const handleMessage = useCallback((sock: SocketLike, ev: unknown) => {
    if (sockRef.current !== sock || disposedRef.current) return;
    const data = (ev as { data?: unknown } | null)?.data;
    if (typeof data !== "string") return;
    let msg: ServerMessage;
    try {
      msg = JSON.parse(data) as ServerMessage;
    } catch {
      return; // malformed frame — ignore, stay connected
    }
    if (typeof msg !== "object" || msg === null || typeof (msg as { type?: unknown }).type !== "string") {
      return;
    }
    dispatch({ type: "apply", msg });
    optsRef.current.onMessage?.(msg);
  }, []);

  const scheduleReconnect = useCallback(() => {
    if (disposedRef.current) return;
    attemptRef.current += 1;
    const opts = optsRef.current;
    const base = opts.reconnectBaseMs ?? 500;
    const max = opts.reconnectMaxMs ?? 8000;
    const jitter = opts.reconnectJitterMs ?? 200;
    const delay = Math.min(max, base * 2 ** (attemptRef.current - 1)) + Math.random() * jitter;
    dispatch({ type: "connection", connection: "reconnecting" });
    if (timerRef.current !== null) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => {
      timerRef.current = null;
      connectRef.current();
    }, delay);
  }, []);

  const handleClose = useCallback(
    (sock: SocketLike, ev: unknown) => {
      if (sockRef.current !== sock || disposedRef.current) return;
      const code = (ev as { code?: number } | null)?.code ?? 1006;
      if (FATAL_CLOSE_CODES.has(code)) {
        // 4402 (auth rejected) / 4409 (replaced elsewhere): record the close
        // for the error banner, then stop — reconnecting would just be refused.
        const reason = (ev as { reason?: string } | null)?.reason ?? "";
        dispatch({ type: "terminal", close: { code, reason } });
        dispatch({ type: "connection", connection: "error" });
        return;
      }
      dispatch({ type: "terminal", close: null });
      scheduleReconnect();
    },
    [scheduleReconnect],
  );

  const handleOpen = useCallback((sock: SocketLike) => {
    if (sockRef.current !== sock || disposedRef.current) return;
    attemptRef.current = 0;
    dispatch({ type: "terminal", close: null }); // fresh attempt — stale terminal is history
    const opts = optsRef.current;
    // D3: auth is ALWAYS the first frame — role + token, never query-string secrets.
    const auth: AuthMessage = {
      type: "auth",
      role: opts.role,
      host_token: opts.role === "host" ? (opts.hostToken ?? null) : null,
      player_token:
        opts.role === "player" ? (stateRef.current.playerToken ?? opts.playerToken ?? null) : null,
    };
    sock.send(JSON.stringify(auth));
    // flush anything queued while connecting
    const queued = outboxRef.current.splice(0, OUTBOX_MAX);
    for (const queuedMsg of queued) sock.send(JSON.stringify(queuedMsg));
    dispatch({ type: "connection", connection: "open" });
  }, []);

  const connect = useCallback(() => {
    if (disposedRef.current) return;
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    const opts = optsRef.current;
    const sock: SocketLike = opts.socketFactory
      ? opts.socketFactory()
      : (opts.mock ?? isMockFeedEnabled())
        ? new MockSocket(
            opts.feed ??
              createMockFeed({ role: opts.role, roomCode: opts.roomCode, stepDelayMs: opts.stepDelayMs ?? 240 }),
            { stepDelayMs: opts.stepDelayMs ?? 240, splice: opts.mockSplice },
          )
        : new WebSocket(opts.url ?? resolveSocketUrl(opts.roomCode));
    sockRef.current = sock;
    if (sock instanceof MockSocket && typeof window !== "undefined") {
      // Mock-mode-only debug handle: e2e contract assertions read the exact
      // C2S frames the UI sent (window.__mockSocket.sent). Real sockets never
      // set this, and it carries no state the store doesn't already have.
      (globalThis as unknown as { __mockSocket?: MockSocket }).__mockSocket = sock;
    }
    sock.addEventListener("open", () => handleOpen(sock));
    sock.addEventListener("message", (ev) => handleMessage(sock, ev));
    sock.addEventListener("close", (ev) => handleClose(sock, ev));
    sock.addEventListener("error", (ev) => optsRef.current.onError?.(ev));
    dispatch({ type: "connection", connection: attemptRef.current === 0 ? "connecting" : "reconnecting" });
  }, [handleOpen, handleMessage, handleClose]);
  connectRef.current = connect;

  const send = useCallback((msg: ClientMessage) => {
    const sock = sockRef.current;
    if (sock && sock.readyState === 1) {
      sock.send(JSON.stringify(msg));
      return;
    }
    outboxRef.current.push(msg);
    if (outboxRef.current.length > OUTBOX_MAX) outboxRef.current.shift();
  }, []);

  const reconnect = useCallback(() => {
    attemptRef.current = 0;
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    const old = sockRef.current;
    sockRef.current = null;
    old?.close();
    connectRef.current();
  }, []);

  const disconnect = useCallback(() => {
    disposedRef.current = true;
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    const sock = sockRef.current;
    sockRef.current = null;
    sock?.close();
    dispatch({ type: "connection", connection: "closed" });
  }, []);

  useEffect(() => {
    if (options.enabled === false) {
      dispatch({ type: "connection", connection: "idle" });
      return;
    }
    disposedRef.current = false;
    attemptRef.current = 0;
    connect();
    return () => {
      disposedRef.current = true;
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
      const sock = sockRef.current;
      sockRef.current = null;
      sock?.close();
    };
  }, [options.roomCode, options.role, options.mock, options.url, options.enabled, connect]);

  return { state, send, reconnect, disconnect };
}