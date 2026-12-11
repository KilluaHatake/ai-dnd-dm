/**
 * GameScreen — shared Host/Player screen (V4 foundation of plan §11).
 *
 * Renders the frozen-protocol state from useGameSocket: crossfading backdrop
 * layer (assetLoader; CSS gradient fallback), status strip (phase/turn/timer/
 * location/day-weather), narration subtitles (safe text nodes), DOM grid
 * preview with FoW + reachable highlights, party/quest/clock rails, dice
 * prompts + recent rolls, and (host only) the director drawer placeholder.
 *
 * Interaction (TileActionSheet, ActionInputBar, Lock In Turn, character
 * builder, tabs) lands in V6 — this screen proves the full data path against
 * the mock feed or the live backend.
 */
import { useEffect, useMemo, useState } from "react";
import { DirectorDrawer } from "../components/DirectorDrawer";
import { GridPreview } from "../components/GridPreview";
import { NarrationLog } from "../components/NarrationLog";
import { PartyRail } from "../components/PartyRail";
import { QuestClockRails } from "../components/QuestClockRails";
import { useGameSocket, type GameState } from "../hooks/useGameSocket";
import { useRoute } from "../router";
import { AssetLoader, EMPTY_MANIFEST, loadManifest } from "../visual/assetLoader";

export interface GameScreenProps {
  role: "host" | "player";
  roomCode: string;
  /** Mock pacing override (ms) — tests use 0. */
  mockStepDelayMs?: number;
}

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

export function GameScreen({ role, roomCode, mockStepDelayMs }: GameScreenProps) {
  const { state } = useGameSocket({ roomCode, role, stepDelayMs: mockStepDelayMs });
  const route = useRoute();
  const titleParam = route.search.get("title");

  const [manifest, setManifest] = useState(EMPTY_MANIFEST);
  useEffect(() => {
    let live = true;
    loadManifest().then((m) => {
      if (live) setManifest(m);
    });
    return () => {
      live = false;
    };
  }, []);
  const loader = useMemo(() => new AssetLoader(manifest), [manifest]);

  const backdrop = state.location ? loader.loadBackdrop(state.location.biome, state.location.mood) : null;
  const title = state.campaign?.title ?? titleParam ?? "Untitled campaign";

  return (
    <div className="relative min-h-dvh bg-zinc-950 text-zinc-100">
      {/* Backdrop layer: procedural gradient always; manifest image on top when resolved */}
      <div
        aria-hidden
        className="pointer-events-none fixed inset-0 -z-20"
        style={backdrop ? { background: backdrop.fallback.gradientCss } : undefined}
      />
      {backdrop?.src && (
        <img
          aria-hidden
          src={backdrop.src}
          alt=""
          data-testid="backdrop-image"
          className="pointer-events-none fixed inset-0 -z-10 h-full w-full object-cover opacity-50"
          onError={(e) => {
            e.currentTarget.style.display = "none";
          }}
        />
      )}
      <div aria-hidden className="pointer-events-none fixed inset-0 -z-10 bg-zinc-950/70" />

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

      <main className="mx-auto grid max-w-3xl gap-3 px-3 py-3 md:grid-cols-[minmax(0,1fr)_17rem]">
        <section className="min-w-0 space-y-3">
          <NarrationLog lines={state.narration} loader={loader} />

          {state.dicePrompts.length > 0 && (
            <section
              aria-label="Dice prompts"
              data-testid="dice-prompts"
              className="rounded-md border border-amber-500/40 bg-amber-500/10 p-2"
            >
              <h2 className="text-xs font-bold uppercase tracking-wide text-amber-300">Roll required</h2>
              <ul className="mt-1 space-y-1 text-sm text-zinc-100">
                {state.dicePrompts.map((check) => (
                  <li key={check.check_id}>
                    <span className="font-semibold">{check.skill}</span> check — DC {check.dc} (+{check.modifier})
                    <span className="block text-xs text-zinc-400">{check.reason}</span>
                  </li>
                ))}
              </ul>
              <p className="mt-1 text-[10px] text-zinc-500">Dice input lands in V6 (DiceRoller + submit_dice_roll).</p>
            </section>
          )}

          <GridPreview
            grid={state.grid}
            party={state.party}
            reachableTiles={state.reachableTiles}
            badges={state.badges}
          />
        </section>

        <aside className="min-w-0 space-y-3">
          {role === "host" && <DirectorDrawer />}
          <PartyRail party={state.party} loader={loader} />
          <QuestClockRails quests={state.quests} clocks={state.worldClocks} />

          {state.diceResults.length > 0 && (
            <section aria-label="Recent rolls" className="rounded-md border border-zinc-800 bg-zinc-950/70 p-2 text-sm">
              <h2 className="text-xs font-bold uppercase tracking-wide text-zinc-400">Recent rolls</h2>
              <ul className="mt-1 space-y-0.5">
                {state.diceResults.slice(-5).reverse().map((roll) => (
                  <li key={`${roll.check_id}:${roll.total}`}>
                    <span className={roll.outcome === "failure" ? "text-red-400" : "text-emerald-400"}>
                      {roll.outcome.replace(/_/g, " ")}
                    </span>{" "}
                    <span className="text-zinc-300">
                      — d20 {roll.natural_roll}+{roll.modifier} = {roll.total} vs DC {roll.dc}
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </aside>
      </main>
    </div>
  );
}