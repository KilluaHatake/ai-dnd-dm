/**
 * lib/session tests — per-tab credential storage + rotation persistence.
 */
import { describe, it, expect, beforeEach } from "vitest";
import {
  clearPlayerSession,
  loadHostSession,
  loadPlayerSession,
  saveHostSession,
  savePlayerSession,
  savePlayerToken,
} from "./session";

beforeEach(() => {
  window.sessionStorage.clear();
});

describe("host session", () => {
  it("round-trips the one-shot host token", () => {
    saveHostSession({ roomCode: "K7M2QD", hostToken: "HOST-TOK", title: "The Sunken Bell" });
    expect(loadHostSession()).toEqual({
      roomCode: "K7M2QD",
      hostToken: "HOST-TOK",
      title: "The Sunken Bell",
    });
  });

  it("rejects malformed entries instead of handing back junk", () => {
    window.sessionStorage.setItem("ai-dnd-dm.host-session", JSON.stringify({ roomCode: "K7M2QD" }));
    expect(loadHostSession()).toBeNull();
    window.sessionStorage.setItem("ai-dnd-dm.host-session", "{not json");
    expect(loadHostSession()).toBeNull();
  });
});

describe("player session", () => {
  it("is scoped per room code", () => {
    savePlayerSession({ roomCode: "ROOM01", playerName: "Beda", playerToken: "T1" });
    savePlayerSession({ roomCode: "ROOM02", playerName: "Corvin", playerToken: "T2" });
    expect(loadPlayerSession("ROOM01")?.playerName).toBe("Beda");
    expect(loadPlayerSession("ROOM02")?.playerName).toBe("Corvin");
    expect(loadPlayerSession("ROOM03")).toBeNull();
  });

  it("savePlayerToken persists the rotated credential (D3 step 4)", () => {
    savePlayerSession({ roomCode: "ROOM01", playerName: "Beda", playerToken: "TICKET" });
    savePlayerToken("ROOM01", "ROTATED-1");
    expect(loadPlayerSession("ROOM01")).toEqual({
      roomCode: "ROOM01",
      playerName: "Beda",
      playerToken: "ROTATED-1",
    });
    // rotation without a prior session is a no-op (nothing to update)
    savePlayerToken("GHOST", "X");
    expect(loadPlayerSession("GHOST")).toBeNull();
  });

  it("clear removes the session", () => {
    savePlayerSession({ roomCode: "ROOM01", playerName: "Beda", playerToken: null });
    clearPlayerSession("ROOM01");
    expect(loadPlayerSession("ROOM01")).toBeNull();
  });
});
