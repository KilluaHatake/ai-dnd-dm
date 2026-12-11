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
import { BackdropLayer } from "../components/BackdropLayer";
import { DirectorDrawer } from "../components/DirectorDrawer";
import { GameHeader } from "../components/GameHeader";
import { GridPreview } from "../components/GridPreview";
import { NarrationLog } from "../components/NarrationLog";
import { PartyRail } from "../components/PartyRail";
import { QuestClockRails } from "../components/QuestClockRails";
import { useGameSocket } from "../hooks/useGameSocket";
import { useRoute } from "../router";
import { AssetLoader, EMPTY_MANIFEST, loadManifest } from "../visual/assetLoader";

export interface GameScreenProps {
  role: "host" | "player";
  roomCode: string;
  /** Mock pacing override (ms) — tests use 0. */
  mockStepDelayMs?: number;
}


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
      <BackdropLayer backdrop={backdrop} />

      <GameHeader state={state} title={title} roomCode={roomCode} role={role} />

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