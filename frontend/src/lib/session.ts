/**
 * Per-tab session storage for the credentials the REST lobby hands out
 * (lib/api.ts). sessionStorage — NOT localStorage — so a host token lives
 * only in the tab that created the campaign and never leaks to other tabs
 * on a shared machine. A page reload keeps the session; a new tab does not
 * (the screens surface a "session missing" state instead of failing auth).
 *
 * The host token never rotates (the hub compares its SHA-256 hash). The
 * PLAYER token rotates on every character-path auth (frozen D3 step 4):
 * GameScreen persists each rotated token back here via savePlayerToken so
 * a reload reconnects with the CURRENT credential instead of a dead one
 * (the superseded token would earn a terminal 4402 close).
 *
 * Storage can throw (private mode / quota): every access degrades quietly
 * to a null session — the UI then shows the session-missing guidance.
 */

export interface HostSession {
  roomCode: string;
  /** Shown once by POST /api/campaigns — only its hash is stored server-side. */
  hostToken: string;
  title: string;
}

export interface PlayerSession {
  roomCode: string;
  playerName: string;
  /** Latest credential: join ticket pre-creation, rotated token afterwards. */
  playerToken: string | null;
}

const HOST_KEY = "ai-dnd-dm.host-session";
const playerKey = (roomCode: string): string => `ai-dnd-dm.player-session.${roomCode}`;

function hasStorage(): boolean {
  return typeof window !== "undefined" && typeof window.sessionStorage !== "undefined";
}

function readJson<T>(key: string): T | null {
  if (!hasStorage()) return null;
  try {
    const raw = window.sessionStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : null;
  } catch {
    return null;
  }
}

function writeJson(key: string, value: unknown): void {
  if (!hasStorage()) return;
  try {
    window.sessionStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* storage unavailable — session stays memory-only for this tab */
  }
}

export function saveHostSession(session: HostSession): void {
  writeJson(HOST_KEY, session);
}

export function loadHostSession(): HostSession | null {
  const session = readJson<HostSession>(HOST_KEY);
  if (!session || typeof session.roomCode !== "string" || typeof session.hostToken !== "string") {
    return null;
  }
  return session;
}

export function savePlayerSession(session: PlayerSession): void {
  writeJson(playerKey(session.roomCode), session);
}

export function loadPlayerSession(roomCode: string): PlayerSession | null {
  const session = readJson<PlayerSession>(playerKey(roomCode));
  if (!session || typeof session.roomCode !== "string" || typeof session.playerName !== "string") {
    return null;
  }
  return session;
}

/** D3 rotation: remember the freshest player token across reloads. */
export function savePlayerToken(roomCode: string, playerToken: string): void {
  const session = loadPlayerSession(roomCode);
  if (session) {
    writeJson(playerKey(roomCode), { ...session, playerToken });
  }
}

export function clearPlayerSession(roomCode: string): void {
  if (!hasStorage()) return;
  try {
    window.sessionStorage.removeItem(playerKey(roomCode));
  } catch {
    /* ignore */
  }
}
