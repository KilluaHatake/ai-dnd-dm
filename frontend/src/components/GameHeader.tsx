/**
 * GameHeader — shared status strip for the Host/Player screens (plan §11
 * top status strip: phase, turn, timer, location, day/time/weather, room code,
 * connection state). Extracted from the V4 GameScreen shell; display-only.
 */
import type { GameState } from "../hooks/useGameSocket";
import type { AuthRole } from "../types/protocol";

const CONNECTION_LABEL: Record<GameState["connection"], string> = {
  idle: "Idle",
  connecting: "Connecting…",
  open: "Connected",
  reconnecting: "Reconnecting…",
  closed: "Disconnected",
  error: "Connection error",
};

const CONNECTION_DOT: Record<GameState["connection"], string> = {
  idle: "bg-zinc-500",
  connecting: "animate-pulse bg-amber-400",
  open: "bg-emerald-500",
  reconnecting: "animate-pulse bg-amber-400",
  closed: "bg-zinc-500",
  error: "bg-red-500",
};

export interface GameHeaderProps {
  state: GameState;
  /** campaign title, with the landing-page `?title=` fallback already applied. */
  title: string;
  roomCode: string;
  role: AuthRole;
}

export function GameHeader({ state, title, roomCode, role }: GameHeaderProps) {
  return (
    <header className="sticky top-0 z-10 border-b border-zinc-800 bg-zinc-950/85 backdrop-blur">
      <div className="mx-auto flex max-w-3xl items-center gap-2 px-3 py-2">
        <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${CONNECTION_DOT[state.connection]}`} aria-hidden />
        <h1 className="truncate text-sm font-bold" data-testid="campaign-title">
          {title}
        </h1>
        <span className="ml-auto rounded bg-zinc-800 px-2 py-0.5 font-mono text-xs text-amber-300" data-testid="room-code">
          {roomCode}
        </span>
        <span className="rounded bg-zinc-800 px-2 py-0.5 text-xs uppercase text-zinc-300">{role}</span>
      </div>
      <div className="mx-auto flex max-w-3xl flex-wrap items-center gap-x-3 gap-y-1 px-3 pb-2 text-xs text-zinc-300">
        <span
          data-testid="phase-badge"
          className="rounded border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 font-semibold text-amber-300"
        >
          {state.phase ?? "—"}
        </span>
        <span data-testid="turn-number">Turn {state.turnNumber}</span>
        {state.timerSeconds !== null && (
          <span data-testid="turn-timer" className="text-amber-200">
            ⏳ {state.timerSeconds}s
          </span>
        )}
        {state.location && (
          <span data-testid="location-strip">
            📍 {state.location.name} · {state.location.biome}/{state.location.mood}
          </span>
        )}
        {state.campaign && (
          <span>
            Day {state.campaign.world_day} · {state.campaign.time_of_day} · {state.campaign.weather}
          </span>
        )}
        {state.authError && <span className="font-semibold text-red-400">auth: {state.authError}</span>}
        <span className="sr-only" role="status">
          {CONNECTION_LABEL[state.connection]}
        </span>
      </div>
    </header>
  );
}
