/**
 * REST client for the campaign lifecycle (backend/app/api/campaigns.py,
 * V5/M4) — the lobby entry that precedes the frozen WS contract.
 *
 * Endpoints (REST-only; the WS envelope contract in types/protocol.ts is
 * untouched by this module):
 *   POST /api/campaigns                → room code + host token (shown once)
 *   POST /api/campaigns/{code}/join    → OQ2 join ticket (player token)
 *   GET  /api/campaigns/{code}/bootstrap → player-safe initial snapshot
 *
 * Base URL: same-origin by default (""), so the Vite dev/preview proxy
 * (vite.config.ts) forwards /api to the backend without CORS. Set
 * VITE_API_BASE (e.g. "http://localhost:8000") for a direct backend origin.
 *
 * The host/player tokens returned here are credentials: they live in
 * sessionStorage (lib/session.ts, per-tab) and are NEVER logged.
 */

export interface CreateCampaignResult {
  campaign_id: string;
  room_code: string;
  /** Shown ONCE at creation — only its SHA-256 hash is stored server-side. */
  host_token: string;
  /** Frozen D3: connect here, path param only, auth = first WS frame. */
  ws_path: string;
  phase: string;
}

export interface JoinCampaignResult {
  room_code: string;
  player_name: string;
  /** OQ2 join ticket — validated by the hub's player auth handshake. */
  player_token: string;
}

export interface BootstrapResult {
  /** Frozen wire: int (``PROTOCOL_VERSION`` in the frozen protocol.py +
   *  docs/protocol-manifest.json — V9 triage; was wrongly typed string). */
  protocol_version: number;
  /** StateSnapshotMessage shape (player-filtered); kept opaque here. */
  snapshot: unknown;
}

/** Any REST failure: network (status 0), HTTP error, or bad payload. */
export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(message: string, status = 0, detail = "") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

/** Same-origin ("") unless VITE_API_BASE names a direct backend origin. */
export function apiBase(): string {
  const base = import.meta.env.VITE_API_BASE;
  return typeof base === "string" ? base.replace(/\/+$/, "") : "";
}

function friendlyMessage(status: number, detail: string): string {
  if (status === 0) return "Cannot reach the game server — is the backend running?";
  if (status === 404 && detail === "unknown_room") return "No campaign with that room code.";
  if (status === 422) return "The server rejected the request — check the inputs.";
  if (status >= 500) return "The game server errored — try again.";
  return detail ? `Request failed (HTTP ${status}): ${detail}` : `Request failed (HTTP ${status}).`;
}

async function requestJson<T>(path: string, init: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${apiBase()}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...(init.headers ?? {}) },
    });
  } catch {
    throw new ApiError(friendlyMessage(0, ""), 0);
  }
  if (!res.ok) {
    let detail = "";
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      /* non-JSON error body — status speaks for itself */
    }
    throw new ApiError(friendlyMessage(res.status, detail), res.status, detail);
  }
  try {
    return (await res.json()) as T;
  } catch {
    throw new ApiError("The server returned an unreadable response.", res.status);
  }
}

/** Host creates a campaign → room code + host token (persisted once, here). */
export function createCampaign(title: string): Promise<CreateCampaignResult> {
  return requestJson<CreateCampaignResult>("/api/campaigns", {
    method: "POST",
    body: JSON.stringify({ title }),
  });
}

/** Player joins by room code → OQ2 ticket (player token, shown once). */
export function joinCampaign(roomCode: string, playerName: string): Promise<JoinCampaignResult> {
  return requestJson<JoinCampaignResult>(
    `/api/campaigns/${encodeURIComponent(roomCode)}/join`,
    { method: "POST", body: JSON.stringify({ player_name: playerName }) },
  );
}

/** Player-safe bootstrap snapshot (GET; useful before/instead of WS connect). */
export function fetchBootstrap(roomCode: string): Promise<BootstrapResult> {
  return requestJson<BootstrapResult>(
    `/api/campaigns/${encodeURIComponent(roomCode)}/bootstrap`,
    { method: "GET" },
  );
}
