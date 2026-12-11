/**
 * mockFeed tests (task V6): the scripted session must cover the full flow
 * (lobby → worldgen → narration → grid_update → adjudicating → dice_prompt →
 * dice_result → deltas → next turn), and the rewind moment must splice in
 * causally when the host sends `host_override: rewind_last_turn`. Every
 * message object is checked against the frozen ServerMessage union by tsc.
 */
import { describe, it, expect } from "vitest";
import { createMockFeed, createRewindSegment, MockSocket, type MockFeedMessage } from "./mockFeed";
import { gameReducer, initialGameState, type GameState } from "./useGameSocket";
import type { ServerMessage } from "../types/protocol";

const tick = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));

function collect(sock: MockSocket): ServerMessage[] {
  const received: ServerMessage[] = [];
  sock.addEventListener("message", (ev) => {
    received.push(JSON.parse((ev as { data: string }).data) as ServerMessage);
  });
  return received;
}

describe("createMockFeed — scripted session (V6)", () => {
  it("covers lobby → worldgen → narration → grid_update → dice → deltas → next turn", () => {
    const feed = createMockFeed({ role: "player", roomCode: "DEMO01" });
    const types = feed.map((entry) => entry.msg.type);
    expect(types).toContain("auth_result");
    // two snapshots: the LOBBY beat and the post-worldgen resync
    expect(types.filter((t) => t === "state_snapshot")).toHaveLength(2);
    // explicit LOBBY phase beat — the character-builder window opens here
    expect(
      feed.some((entry) => entry.msg.type === "phase_changed" && entry.msg.phase === "LOBBY"),
    ).toBe(true);
    for (const t of [
      "phase_changed",
      "narration_text_chunk",
      "grid_update",
      "dice_prompt",
      "dice_result",
      "state_delta_applied",
    ]) {
      expect(types).toContain(t);
    }
    // ends on the next turn's action window (loop head for the V6 screens)
    expect(feed[feed.length - 1].msg).toMatchObject({
      type: "phase_changed",
      phase: "COLLECTING_ACTIONS",
      turn_number: 2,
    });
  });

  it("keeps a wide ROLLING_DICE window so the Roll button is reachable in flows", () => {
    const feed = createMockFeed({ role: "player", stepDelayMs: 240 });
    const idx = feed.findIndex(
      (entry) => entry.msg.type === "phase_changed" && entry.msg.phase === "ROLLING_DICE",
    );
    expect(idx).toBeGreaterThan(0);
    // delayMs paces the message AFTER it: the window opens at ROLLING_DICE and
    // the first dice_result must stay far enough away for a touch Roll click.
    expect(feed[idx].delayMs ?? 0).toBeGreaterThanOrEqual(2000);
  });

  it("keeps a wide COLLECTING_ACTIONS window so tile taps + lock-in are reachable", () => {
    const feed = createMockFeed({ role: "player", stepDelayMs: 240 });
    const idx = feed.findIndex(
      (entry) => entry.msg.type === "phase_changed" && entry.msg.phase === "COLLECTING_ACTIONS",
    );
    expect(idx).toBeGreaterThan(0);
    expect(feed[idx + 1].msg.type).toBe("grid_update");
    // window = COLLECTING_ACTIONS→grid_update gap + grid_update→ADJUDICATING gap
    expect((feed[idx].delayMs ?? 0) + (feed[idx + 1].delayMs ?? 0)).toBeGreaterThanOrEqual(2000);
  });

  it("drives the full scripted session through the pure reducer", () => {
    const feed = createMockFeed({ role: "player", roomCode: "DEMO01", stepDelayMs: 0 });
    let s: GameState = initialGameState;
    for (const entry of feed) s = gameReducer(s, entry.msg);
    expect(s.phase).toBe("COLLECTING_ACTIONS");
    expect(s.turnNumber).toBe(2);
    expect(s.characterId).toBe("char_fighter");
    expect(s.narration).toHaveLength(3);
    expect(s.diceResults.map((r) => r.outcome)).toEqual(["success", "failure"]);
    expect(s.badges.map((b) => b.label)).toEqual(["-3 HP", "+1 Loot"]);
    const fighter = s.party.find((p) => p.character_id === "char_fighter");
    expect(fighter?.pos_x).toBe(4); // moved during turn 1
    expect(s.reachableTiles).toHaveLength(7);
  });
});

describe("createRewindSegment — the rewind moment", () => {
  it("restores the pre-turn state (fresh snapshot, turn 1, NARRATING)", () => {
    // play the base session forward first, then apply the rewind segment
    const base = createMockFeed({ role: "player", roomCode: "RW01", stepDelayMs: 0 });
    let s: GameState = initialGameState;
    for (const entry of base) s = gameReducer(s, entry.msg);
    expect(s.turnNumber).toBe(2);

    const segment = createRewindSegment({ roomCode: "RW01", stepDelayMs: 0 });
    expect(segment.map((entry) => entry.msg.type)).toEqual([
      "phase_changed",
      "state_snapshot",
      "narration_text_chunk",
    ]);
    for (const entry of segment) s = gameReducer(s, entry.msg);

    expect(s.phase).toBe("NARRATING");
    expect(s.turnNumber).toBe(1);
    const fighter = s.party.find((p) => p.character_id === "char_fighter");
    expect(fighter?.pos_x).toBe(3); // restored to the post-worldgen position
    expect(fighter?.pos_y).toBe(4);
    expect(s.worldClocks).toHaveLength(2);
    expect(s.narration[s.narration.length - 1].text).toContain("Time folds inward");
  });
});

describe("MockSocket splice — causal mock responses", () => {
  it("host_override rewind_last_turn splices in the restored segment after the feed drains", async () => {
    const feed = createMockFeed({ role: "host", roomCode: "RW01", stepDelayMs: 0 });
    const sock = new MockSocket(feed, {
      autostart: false,
      stepDelayMs: 0,
      splice: (msg) =>
        msg.type === "host_override" && msg.action === "rewind_last_turn"
          ? createRewindSegment({ roomCode: "RW01", stepDelayMs: 0 })
          : [],
    });
    const received = collect(sock);
    sock.pumpAll(); // open + drain the scripted session synchronously
    expect(received).toHaveLength(feed.length);

    sock.send(JSON.stringify({ type: "host_override", action: "rewind_last_turn" }));
    await tick();
    const restored = received.slice(feed.length);
    expect(restored.map((m) => m.type)).toEqual([
      "phase_changed",
      "state_snapshot",
      "narration_text_chunk",
    ]);
    const snap = restored[1] as Extract<ServerMessage, { type: "state_snapshot" }>;
    expect(snap.campaign.turn_number).toBe(1);
    expect(snap.campaign.phase).toBe("NARRATING");
  });

  it("spliced messages queue after a pending base-feed remainder", async () => {
    // autostart paces deliveries; a rewind mid-flight must NOT cut the queue —
    // the pending remainder plays first, then the spliced segment.
    const feed: MockFeedMessage[] = [
      { msg: { type: "phase_changed", phase: "NARRATING", turn_number: 1, timer_seconds: null }, delayMs: 60 },
      {
        msg: { type: "phase_changed", phase: "COLLECTING_ACTIONS", turn_number: 1, timer_seconds: 45 },
        delayMs: 60,
      },
    ];
    const sock = new MockSocket(feed, {
      stepDelayMs: 20,
      splice: (msg) =>
        msg.type === "host_override" && msg.action === "rewind_last_turn"
          ? createRewindSegment({ stepDelayMs: 0 })
          : [],
    });
    const received = collect(sock);
    await tick(40); // open + first message delivered; second message still pending
    expect(received.map((m) => m.type)).toEqual(["phase_changed"]);

    sock.send(JSON.stringify({ type: "host_override", action: "pause" })); // no segment for pause
    expect(received).toHaveLength(1);

    sock.send(JSON.stringify({ type: "host_override", action: "rewind_last_turn" }));
    await tick(300); // pending remainder + spliced segment all delivered
    const types = received.map((m) => m.type);
    expect(types[0]).toBe("phase_changed"); // base remainder played first
    expect(types[1]).toBe("phase_changed");
    expect(types.slice(2)).toEqual(["phase_changed", "state_snapshot", "narration_text_chunk"]);
  });

  it("malformed frames and throwing splices never break send()", () => {
    const sock = new MockSocket([], {
      autostart: false,
      stepDelayMs: 0,
      splice: () => {
        throw new Error("splice boom");
      },
    });
    const received = collect(sock);
    sock.pumpAll(); // open with an empty feed
    expect(() => sock.send("{not json")).not.toThrow();
    expect(() =>
      sock.send(JSON.stringify({ type: "host_override", action: "pause" })),
    ).not.toThrow();
    expect(received).toHaveLength(0);
    expect(sock.sent).toHaveLength(2); // both frames recorded despite the splice failing
  });
});
