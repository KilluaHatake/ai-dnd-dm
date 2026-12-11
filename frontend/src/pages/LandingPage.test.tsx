/**
 * LandingPage tests (task V6b) — REAL REST create/join (stubbed fetch),
 * mock-mode invariance (?mock=1 keeps the V4 local-code behavior, zero REST
 * calls), validation, and error toasts. The real stack is the Playwright
 * integration spec's job.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { LandingPage } from "./LandingPage";
import { loadHostSession, loadPlayerSession } from "../lib/session";

const realFetch = globalThis.fetch;

function setUrl(url: string): void {
  window.history.replaceState({}, "", url);
}

function stubFetch(impl: (url: string, init?: RequestInit) => Promise<Response>): ReturnType<typeof vi.fn> {
  const fn = vi.fn(impl as unknown as typeof fetch);
  globalThis.fetch = fn as unknown as typeof fetch;
  return fn;
}

function jsonResponse(status: number, body: unknown): Response {
  return { ok: status >= 200 && status < 300, status, json: async () => body } as unknown as Response;
}

beforeEach(() => {
  setUrl("/");
  window.sessionStorage.clear();
});

afterEach(() => {
  globalThis.fetch = realFetch;
  vi.restoreAllMocks();
});

describe("LandingPage — shell + validation", () => {
  it("renders the create / join / demo controls", () => {
    render(<LandingPage />);
    expect(screen.getByRole("heading", { name: /AI D&D DM/i })).toBeTruthy();
    expect(screen.getByLabelText(/Start a new campaign/i)).toBeTruthy();
    expect(screen.getByLabelText(/Your name/i)).toBeTruthy();
    expect(screen.getByLabelText(/Join with a room code/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Create campaign/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Join session/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Watch the demo/i })).toBeTruthy();
  });

  it("rejects an empty campaign name without any REST call", () => {
    const fetchMock = stubFetch(async () => jsonResponse(201, {}));
    render(<LandingPage />);
    fireEvent.click(screen.getByRole("button", { name: /Create campaign/i }));
    expect(screen.getByRole("alert").textContent).toMatch(/name first/i);
    expect(window.location.pathname).toBe("/");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("join validates short codes before touching the network", () => {
    const fetchMock = stubFetch(async () => jsonResponse(200, {}));
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Join with a room code/i), { target: { value: "ab" } });
    fireEvent.click(screen.getByRole("button", { name: /Join session/i }));
    expect(screen.getByRole("alert").textContent).toMatch(/4–8/);
    expect(window.location.pathname).toBe("/");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("real-mode join requires a player name (the OQ2 ticket carries it)", () => {
    const fetchMock = stubFetch(async () => jsonResponse(200, {}));
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Join with a room code/i), { target: { value: "k7m2qd" } });
    fireEvent.click(screen.getByRole("button", { name: /Join session/i }));
    expect(screen.getByRole("alert").textContent).toMatch(/your name/i);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("LandingPage — REAL mode (REST)", () => {
  it("create POSTs the title, stores the host session, navigates to /host/:code", async () => {
    const fetchMock = stubFetch(async (url, init) => {
      expect(url).toBe("/api/campaigns");
      expect(init?.method).toBe("POST");
      expect(JSON.parse(String(init?.body))).toEqual({ title: "The Sunken Bell" });
      return jsonResponse(201, {
        campaign_id: "c1",
        room_code: "K7M2QD",
        host_token: "HOST-TOK",
        ws_path: "/ws/K7M2QD",
        phase: "LOBBY",
      });
    });
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Start a new campaign/i), {
      target: { value: "The Sunken Bell" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Create campaign/i }));

    await waitFor(() => expect(window.location.pathname).toBe("/host/K7M2QD"));
    expect(new URLSearchParams(window.location.search).get("title")).toBe("The Sunken Bell");
    // the one-shot host token is persisted for the host session (this tab)
    expect(loadHostSession()).toEqual({
      roomCode: "K7M2QD",
      hostToken: "HOST-TOK",
      title: "The Sunken Bell",
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("create failure surfaces a toast and never navigates", async () => {
    stubFetch(async () => jsonResponse(500, { detail: "boom" }));
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Start a new campaign/i), { target: { value: "X" } });
    fireEvent.click(screen.getByRole("button", { name: /Create campaign/i }));
    await waitFor(() => expect(screen.getByTestId("landing-error")).toBeTruthy());
    expect(screen.getByRole("alert").textContent).toMatch(/errored/i);
    expect(window.location.pathname).toBe("/");
  });

  it("join POSTs name+code, stores the player session, navigates (normalized)", async () => {
    const fetchMock = stubFetch(async (url, init) => {
      expect(url).toBe("/api/campaigns/K7M2QD/join");
      expect(JSON.parse(String(init?.body))).toEqual({ player_name: "Beda" });
      return jsonResponse(200, { room_code: "K7M2QD", player_name: "Beda", player_token: "TICKET" });
    });
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Your name/i), { target: { value: "Beda" } });
    // lowercase + separators exercise normalization before the REST call
    fireEvent.change(screen.getByLabelText(/Join with a room code/i), { target: { value: " k7-m2qd " } });
    fireEvent.click(screen.getByRole("button", { name: /Join session/i }));

    await waitFor(() => expect(window.location.pathname).toBe("/play/K7M2QD"));
    expect(loadPlayerSession("K7M2QD")).toEqual({
      roomCode: "K7M2QD",
      playerName: "Beda",
      playerToken: "TICKET",
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("unknown room code surfaces the friendly 404 message", async () => {
    stubFetch(async () => jsonResponse(404, { detail: "unknown_room" }));
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Your name/i), { target: { value: "Beda" } });
    fireEvent.change(screen.getByLabelText(/Join with a room code/i), { target: { value: "NOPE12" } });
    fireEvent.click(screen.getByRole("button", { name: /Join session/i }));
    await waitFor(() => expect(screen.getByTestId("landing-error")).toBeTruthy());
    expect(screen.getByRole("alert").textContent).toMatch(/No campaign with that room code/);
    expect(window.location.pathname).toBe("/");
  });
});

describe("LandingPage — MOCK mode (?mock=1 unchanged)", () => {
  beforeEach(() => setUrl("/?mock=1"));

  it("create keeps the local room code and makes NO REST calls", () => {
    const fetchMock = stubFetch(async () => jsonResponse(201, {}));
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Start a new campaign/i), {
      target: { value: "The Sunken Bell" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Create campaign/i }));
    // alphabet excludes 0/O/1/I
    expect(window.location.pathname).toMatch(/^\/host\/[A-HJ-NP-Z2-9]{6}$/);
    expect(new URLSearchParams(window.location.search).get("title")).toBe("The Sunken Bell");
    expect(new URLSearchParams(window.location.search).get("mock")).toBe("1");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(loadHostSession()).toBeNull(); // no host token exists in mock mode
  });

  it("join navigates with the normalized code and no REST calls", () => {
    const fetchMock = stubFetch(async () => jsonResponse(200, {}));
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Join with a room code/i), { target: { value: "k7m2qd" } });
    fireEvent.click(screen.getByRole("button", { name: /Join session/i }));
    expect(window.location.pathname).toBe("/play/K7M2QD");
    expect(new URLSearchParams(window.location.search).get("mock")).toBe("1");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("demo button enters mock-feed mode directly", () => {
    render(<LandingPage />);
    fireEvent.click(screen.getByRole("button", { name: /Watch the demo/i }));
    expect(window.location.pathname).toBe("/play/DEMO01");
    expect(window.location.search).toBe("?mock=1");
  });
});
