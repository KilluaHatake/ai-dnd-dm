/**
 * lib/api tests — request shapes, friendly error mapping, base-URL policy.
 * fetch is stubbed (jsdom has no REST backend here; the real stack is the
 * Playwright integration spec's job).
 */
import { describe, it, expect, afterEach, vi } from "vitest";
import { ApiError, apiBase, createCampaign, fetchBootstrap, joinCampaign } from "./api";

const realFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = realFetch;
  vi.restoreAllMocks();
});

function stubFetch(impl: (url: string, init?: RequestInit) => Promise<Response>): void {
  globalThis.fetch = vi.fn(impl as unknown as typeof fetch) as unknown as typeof fetch;
}

function jsonResponse(status: number, body: unknown): Response {
  return { ok: status >= 200 && status < 300, status, json: async () => body } as unknown as Response;
}

describe("apiBase", () => {
  it("defaults to same-origin (the vite proxy forwards /api)", () => {
    expect(apiBase()).toBe("");
  });
});

describe("createCampaign", () => {
  it("POSTs the title and returns the one-shot host token", async () => {
    const result = {
      campaign_id: "c1",
      room_code: "K7M2QD",
      host_token: "HOST-TOK",
      ws_path: "/ws/K7M2QD",
      phase: "LOBBY",
    };
    stubFetch(async (url, init) => {
      expect(url).toBe("/api/campaigns");
      expect(init?.method).toBe("POST");
      expect(JSON.parse(String(init?.body))).toEqual({ title: "The Sunken Bell" });
      return jsonResponse(201, result);
    });
    await expect(createCampaign("The Sunken Bell")).resolves.toEqual(result);
  });

  it("maps unknown_room 404s to a friendly join message", async () => {
    stubFetch(async () => jsonResponse(404, { detail: "unknown_room" }));
    const err = await joinCampaign("NOPE12", "Beda").catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(404);
    expect(err.message).toMatch(/No campaign with that room code/);
  });

  it("maps network failures to status 0 with a reachability hint", async () => {
    stubFetch(async () => {
      throw new TypeError("Failed to fetch");
    });
    const err = await createCampaign("X").catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(0);
    expect(err.message).toMatch(/Cannot reach the game server/);
  });

  it("maps 422s and 500s distinctly", async () => {
    stubFetch(async () => jsonResponse(422, { detail: [{ loc: ["body", "title"], msg: "field required" }] }));
    await expect(createCampaign("")).rejects.toMatchObject({ status: 422, message: expect.stringContaining("rejected") });

    stubFetch(async () => jsonResponse(500, { detail: "boom" }));
    await expect(createCampaign("X")).rejects.toMatchObject({ status: 500, message: expect.stringContaining("errored") });
  });
});

describe("joinCampaign / fetchBootstrap", () => {
  it("join POSTs the player name to the room-scoped endpoint", async () => {
    stubFetch(async (url, init) => {
      expect(url).toBe("/api/campaigns/K7M2QD/join");
      expect(init?.method).toBe("POST");
      expect(JSON.parse(String(init?.body))).toEqual({ player_name: "Beda" });
      return jsonResponse(200, { room_code: "K7M2QD", player_name: "Beda", player_token: "TICKET" });
    });
    await expect(joinCampaign("K7M2QD", "Beda")).resolves.toMatchObject({ player_token: "TICKET" });
  });

  it("bootstrap GETs the player-safe snapshot", async () => {
    stubFetch(async (url, init) => {
      expect(url).toBe("/api/campaigns/K7M2QD/bootstrap");
      expect(init?.method).toBe("GET");
      return jsonResponse(200, { protocol_version: "0.2", snapshot: { type: "state_snapshot" } });
    });
    await expect(fetchBootstrap("K7M2QD")).resolves.toMatchObject({ protocol_version: "0.2" });
  });
});
