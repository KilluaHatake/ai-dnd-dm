/**
 * useGameSocket tests — the mock feed must drive the state store through the
 * real connect/auth/reconnect code paths (task V4), plus pure-reducer unit
 * checks for the frozen protocol semantics (resync, narration merging, dice).
 */
import { describe, it, expect, afterEach, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import {
  defaultSocketUrl,
  gameReducer,
  initialGameState,
  resolveSocketUrl,
  useGameSocket,
  WS_CLOSE,
  type GameState,
} from "./useGameSocket";
import { createMockFeed, isMockFeedEnabled, MockSocket } from "./mockFeed";
import type { ServerMessage, StateSnapshotMessage } from "../types/protocol";

/** Advance real timers a bit inside act (reconnect backoff in tests is ~1ms). */
async function settle(ms = 25): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}

function chunk(turn: number, speaker: string, text: string): ServerMessage {
  return { type: "narration_text_chunk", turn_number: turn, speaker, portrait_id: null, text_delta: text };
}

describe("useGameSocket + mock feed (task V4 scripted state)", () => {
  it("drives the full scripted turn loop into the store", () => {
    const feed = createMockFeed({ role: "player", roomCode: "TEST01" });
    const sockets: MockSocket[] = [];
    const { result } = renderHook(() =>
      useGameSocket({
        roomCode: "TEST01",
        role: "player",
        socketFactory: () => {
          const s = new MockSocket(feed, { autostart: false });
          sockets.push(s);
          return s;
        },
      }),
    );

    act(() => {
      sockets[0].pumpAll();
    });

    const s = result.current.state;
    // connection + auth (D3: auth frame first, no query secrets)
    expect(s.connection).toBe("open");
    expect(s.role).toBe("player");
    expect(s.characterId).toBe("char_fighter");
    expect(s.playerToken).toBe("mock_player_token_1");
    expect(sockets[0].sent).toHaveLength(1);
    expect(JSON.parse(sockets[0].sent[0])).toMatchObject({ type: "auth", role: "player", player_token: null });

    // snapshots → phase loop ends on the next turn's action window
    expect(s.campaign?.title).toBe("The Sunken Bell");
    expect(s.campaign?.room_code).toBe("TEST01");
    expect(s.phase).toBe("COLLECTING_ACTIONS");
    expect(s.turnNumber).toBe(2);
    expect(s.timerSeconds).toBe(45);
    expect(s.location?.backdrop_id).toBe("tavern_calm");
    expect(s.grid?.tiles).toHaveLength(64);
    expect(s.party).toHaveLength(2);
    expect(s.quests[0].title).toBe("The Sunken Bell");
    expect(s.worldClocks).toHaveLength(2);

    // narration: 4 GM chunks merged into one line + Marla line + turn-2 GM line
    expect(s.narration).toHaveLength(3);
    expect(s.narration[0].speaker).toBe("GM");
    expect(s.narration[0].text.startsWith("The Gilded Tankard falls quiet")).toBe(true);
    expect(s.narration[0].text).toContain("three slow knocks");
    expect(s.narration[1].speaker).toBe("Marla");
    expect(s.narration[1].portrait_id).toBe("portrait_blacksmith");
    expect(s.narration[2].turn_number).toBe(2);

    // grid_update applied: move endpoint, revealed tiles, interactable state, reachables
    const fighter = s.party.find((p) => p.character_id === "char_fighter");
    expect(fighter?.pos_x).toBe(4);
    expect(fighter?.pos_y).toBe(5);
    const tile = s.grid?.tiles.find((t) => t.x === 4 && t.y === 5);
    expect(tile?.revealed).toBe(true);
    const well = s.grid?.interactables.find((i) => i.interactable_id === "int_well");
    expect(well?.state).toBe("displaced");
    expect(s.reachableTiles).toHaveLength(7);

    // dice lifecycle: prompts resolved into results
    expect(s.diceResults.map((r) => r.outcome)).toEqual(["success", "failure"]);
    expect(s.dicePrompts).toHaveLength(0);

    // delta badges + telemetry
    expect(s.badges.map((b) => b.label)).toEqual(["-3 HP", "+1 Loot"]);
    expect(s.messageCount).toBe(feed.length);
  });

  it("buffers send() until open, flushing after the auth frame", () => {
    const sock = new MockSocket([], { autostart: false });
    const { result } = renderHook(() =>
      useGameSocket({ roomCode: "R", role: "player", socketFactory: () => sock }),
    );

    act(() => {
      result.current.send({ type: "submit_dice_roll", check_id: "chk_x" });
    });
    expect(sock.sent).toHaveLength(0); // not open yet → buffered

    act(() => {
      sock.pumpAll(); // opens with an empty feed
    });
    expect(sock.sent).toHaveLength(2);
    expect(JSON.parse(sock.sent[0]).type).toBe("auth");
    expect(JSON.parse(sock.sent[1])).toMatchObject({ type: "submit_dice_roll", check_id: "chk_x" });
  });

  it("sends host tokens for role=host and never a player token", () => {
    const sock = new MockSocket([], { autostart: false });
    renderHook(() =>
      useGameSocket({
        roomCode: "R",
        role: "host",
        hostToken: "HOST-TOK",
        playerToken: "SHOULD-NOT-SEND",
        socketFactory: () => sock,
      }),
    );
    act(() => {
      sock.pumpAll();
    });
    expect(JSON.parse(sock.sent[0])).toMatchObject({ type: "auth", role: "host", host_token: "HOST-TOK", player_token: null });
  });

  it("reconnects on non-fatal close and re-auths with the rotated player token", async () => {
    const feed = createMockFeed({ role: "player" });
    const sockets: MockSocket[] = [];
    const { result } = renderHook(() =>
      useGameSocket({
        roomCode: "R",
        role: "player",
        playerToken: "TOK_OLD",
        reconnectBaseMs: 1,
        reconnectMaxMs: 2,
        reconnectJitterMs: 0,
        socketFactory: () => {
          const s = new MockSocket(feed, { autostart: false });
          sockets.push(s);
          return s;
        },
      }),
    );

    act(() => {
      sockets[0].pumpAll();
    });
    expect(result.current.state.playerToken).toBe("mock_player_token_1"); // rotated by auth_result

    act(() => {
      sockets[0].simulateClose(1006); // abnormal closure → reconnectable
    });
    expect(result.current.state.connection).toBe("reconnecting");

    await settle();
    expect(sockets).toHaveLength(2);
    act(() => {
      sockets[1].pumpAll();
    });
    expect(result.current.state.connection).toBe("open");
    expect(JSON.parse(sockets[1].sent[0])).toMatchObject({
      type: "auth",
      role: "player",
      player_token: "mock_player_token_1", // rotation carried across reconnect
    });
  });

  it("does NOT reconnect on terminal close codes (4402/4409)", async () => {
    for (const code of [WS_CLOSE.AUTH_FAILED, WS_CLOSE.REPLACED]) {
      const feed = createMockFeed({ role: "player" });
      const sockets: MockSocket[] = [];
      const { result } = renderHook(() =>
        useGameSocket({
          roomCode: "R",
          role: "player",
          reconnectBaseMs: 1,
          reconnectJitterMs: 0,
          socketFactory: () => {
            const s = new MockSocket(feed, { autostart: false });
            sockets.push(s);
            return s;
          },
        }),
      );
      act(() => {
        sockets[0].pumpAll();
      });
      act(() => {
        sockets[0].simulateClose(code);
      });
      expect(result.current.state.connection).toBe("error");
      await settle();
      expect(sockets).toHaveLength(1);
      expect(result.current.state.connection).toBe("error");
    }
  });

  it("records terminal close details for the error banner", () => {
    const feed = createMockFeed({ role: "player" });
    const sockets: MockSocket[] = [];
    const { result } = renderHook(() =>
      useGameSocket({
        roomCode: "R",
        role: "player",
        reconnectBaseMs: 1,
        reconnectJitterMs: 0,
        socketFactory: () => {
          const s = new MockSocket(feed, { autostart: false });
          sockets.push(s);
          return s;
        },
      }),
    );
    act(() => {
      sockets[0].pumpAll();
    });
    expect(result.current.state.terminalClose).toBeNull();

    // terminal: close code + reason reach the store for the UI banner
    act(() => {
      sockets[0].simulateClose(WS_CLOSE.REPLACED, "replaced");
    });
    expect(result.current.state.connection).toBe("error");
    expect(result.current.state.terminalClose).toEqual({ code: 4409, reason: "replaced" });
  });

  it("ignores malformed / unknown frames without breaking the connection", () => {
    const sock = new MockSocket([], { autostart: false });
    const { result } = renderHook(() =>
      useGameSocket({ roomCode: "R", role: "player", socketFactory: () => sock }),
    );
    act(() => {
      sock.pumpAll();
    });
    const before = result.current.state.messageCount;
    act(() => {
      sock.emitRaw("{not json");
      sock.emitRaw(JSON.stringify({ type: "message_from_the_future" }));
      sock.emitRaw('"just a string"');
      sock.emitRaw("42");
    });
    expect(result.current.state.messageCount).toBe(before);
    expect(result.current.state.connection).toBe("open");
  });

  it("stays idle when enabled=false and closes the socket on unmount", () => {
    const sock = new MockSocket(createMockFeed(), { autostart: false });
    const { result } = renderHook(() =>
      useGameSocket({ roomCode: "R", role: "player", enabled: false, socketFactory: () => sock }),
    );
    expect(result.current.state.connection).toBe("idle");
    expect(sock.readyState).toBe(0); // never connected

    const sock2 = new MockSocket([], { autostart: false });
    const second = renderHook(() =>
      useGameSocket({ roomCode: "R", role: "player", socketFactory: () => sock2 }),
    );
    second.unmount();
    expect(sock2.readyState).toBe(3); // cleanup closed it
    expect(second.result.current.state.connection).not.toBe("open");
  });
});

describe("gameReducer (pure protocol semantics)", () => {
  it("merges same-speaker chunks, splits on speaker/turn change", () => {
    let s = initialGameState;
    s = gameReducer(s, chunk(1, "GM", "Hello"));
    s = gameReducer(s, chunk(1, "GM", " world"));
    expect(s.narration).toHaveLength(1);
    expect(s.narration[0].text).toBe("Hello world");
    s = gameReducer(s, chunk(1, "Marla", "Hi."));
    expect(s.narration).toHaveLength(2);
    s = gameReducer(s, chunk(2, "GM", "Next turn."));
    expect(s.narration).toHaveLength(3);
    expect(s.narration[2].turn_number).toBe(2);
  });

  it("bounds the narration buffer (oldest lines trimmed)", () => {
    let s = initialGameState;
    for (let i = 0; i < 150; i += 1) {
      s = gameReducer(s, chunk(1, i % 2 === 0 ? "GM" : "Marla", `line${i};`));
    }
    expect(s.narration).toHaveLength(120);
    expect(s.narration[0].text).toBe("line30;"); // 150 - 120 = 30 dropped
    expect(s.narration[119].text).toBe("line149;");
  });

  it("state_snapshot is an authoritative resync (replaces grid/party)", () => {
    let s: GameState = initialGameState;
    const snapA: StateSnapshotMessage = {
      type: "state_snapshot",
      campaign: {
        room_code: "R", title: "T", setting_summary: "s", tone: "t", world_day: 1,
        time_of_day: "dusk", weather: "clear", phase: "NARRATING", turn_number: 3,
      },
      location: null,
      grid: {
        tiles: [{ x: 0, y: 0, walkable: true, revealed: true }],
        entities: [],
        interactables: [],
      },
      party: [],
      quests: [],
      world_clocks: [],
    };
    s = gameReducer(s, snapA);
    expect(s.grid?.tiles).toHaveLength(1);
    const snapB: ServerMessage = { ...snapA, campaign: { ...snapA.campaign, phase: "LOBBY", turn_number: 0 }, grid: null };
    s = gameReducer(s, snapB);
    expect(s.grid).toBeNull();
    expect(s.phase).toBe("LOBBY");
    expect(s.turnNumber).toBe(0);
  });

  it("grid_update without a grid still records reachables (no crash)", () => {
    const s = gameReducer(initialGameState, {
      type: "grid_update",
      turn_number: 1,
      token_moves: [],
      revealed_tiles: [],
      interactables_updated: [],
      reachable_tiles: [{ x: 1, y: 1 }],
    });
    expect(s.reachableTiles).toEqual([{ x: 1, y: 1 }]);
    expect(s.grid).toBeNull();
  });

  it("dice_result clears its check from pending prompts", () => {
    let s = gameReducer(initialGameState, {
      type: "dice_prompt",
      checks: [
        { check_id: "c1", character_id: "ch", skill: "Perception", dc: 13, reason: "r", modifier: 2 },
        { check_id: "c2", character_id: "ch", skill: "Stealth", dc: 12, reason: "r", modifier: 5 },
      ],
    });
    expect(s.dicePrompts).toHaveLength(2);
    s = gameReducer(s, {
      type: "dice_result", check_id: "c1", character_id: "ch", natural_roll: 20,
      modifier: 2, total: 22, dc: 13, outcome: "critical_success",
    });
    expect(s.dicePrompts.map((c) => c.check_id)).toEqual(["c2"]);
    expect(s.diceResults).toHaveLength(1);
  });

  it("failed auth_result records the error code", () => {
    const s = gameReducer(initialGameState, {
      type: "auth_result", ok: false, role: "player", error: "invalid_token",
      character_id: null, player_token: null,
    });
    expect(s.authError).toBe("invalid_token");
    expect(s.playerToken).toBeNull();
  });

  it("player_ready tracks the last ready report", () => {
    const s = gameReducer(initialGameState, {
      type: "player_ready", character_id: "ch1", character_name: "Aldric",
      planned_move: { x: 1, y: 2 }, ready_count: 2, total_count: 3,
    });
    expect(s.lastPlayerReady).toMatchObject({ character_name: "Aldric", ready_count: 2, total_count: 3 });
  });
});

describe("mock-mode selection + URL helper", () => {
  it("isMockFeedEnabled: ?mock=1/true, VITE_MOCK_FEED, else off", () => {
    expect(isMockFeedEnabled("?mock=1", {})).toBe(true);
    expect(isMockFeedEnabled("?mock=true", {})).toBe(true);
    expect(isMockFeedEnabled("?mock=0", {})).toBe(false);
    expect(isMockFeedEnabled("", {})).toBe(false);
    expect(isMockFeedEnabled("", { VITE_MOCK_FEED: "1" })).toBe(true);
    expect(isMockFeedEnabled("", { VITE_MOCK_FEED: "true" })).toBe(true);
    expect(isMockFeedEnabled("", { VITE_MOCK_FEED: "0" })).toBe(false);
  });

  it("defaultSocketUrl builds wss/ws URLs without query secrets", () => {
    expect(defaultSocketUrl("AB12", { protocol: "https:", hostname: "192.168.1.5" })).toBe(
      "wss://192.168.1.5:8000/ws/AB12",
    );
    expect(defaultSocketUrl("a b", { protocol: "http:", hostname: "localhost" })).toBe(
      "ws://localhost:8000/ws/a%20b",
    );
  });
});

describe("resolveSocketUrl (V6b real-mode resolution)", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("defaults to same-origin /ws/{code} following the page scheme", () => {
    // jsdom runs on http → ws; the path is the only secret-free route part.
    expect(resolveSocketUrl("AB12")).toBe(`ws://${window.location.host}/ws/AB12`);
  });

  it("VITE_WS_URL override wins (base without the room code, trailing slashes stripped)", () => {
    vi.stubEnv("VITE_WS_URL", "ws://127.0.0.1:8123/ws/");
    expect(resolveSocketUrl("K7M2QD")).toBe("ws://127.0.0.1:8123/ws/K7M2QD");
  });

  it("VITE_API_BASE derives ws/wss from the REST origin", () => {
    vi.stubEnv("VITE_API_BASE", "http://localhost:8000");
    expect(resolveSocketUrl("AB12")).toBe("ws://localhost:8000/ws/AB12");
    vi.stubEnv("VITE_API_BASE", "https://dm.example.org");
    expect(resolveSocketUrl("AB12")).toBe("wss://dm.example.org/ws/AB12");
  });
});