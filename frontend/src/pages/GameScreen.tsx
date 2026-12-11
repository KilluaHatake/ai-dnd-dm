/**
 * GameScreen — shared Host/Player screen (V4 foundation of plan §11).
 *
 * Renders the frozen-protocol state from useGameSocket: crossfading backdrop
 * layer (assetLoader; CSS gradient fallback), status strip (phase/turn/timer/
 * location/day-weather), narration subtitles (safe text nodes), DOM grid
 * preview with FoW + reachable highlights, party/quest/clock rails, and
 * (host only) the director drawer: overrides, OOC notes, clocks, and the
 * GM secret plot from the host-scoped boundary (lib/hostScoped.ts, D7/R3).
 *
 * V6 interaction (player): tile tap → TileActionSheet (move/interact/attack
 * gated on reachable/adjacent state + COLLECTING_ACTIONS), ActionInputBar
 * (quick actions, freeform text, whisper), useActionDraft accumulation, and
 * Lock In Turn → ONE confirm_action. DiceRoller mirrors the server's
 * dice_prompt and emits submit_dice_roll — no client-side roll math.
 * Everything flows through the same useGameSocket code paths whether driven
 * by the mock feed (?mock=1) or the live backend.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { ActionInputBar } from "../components/ActionInputBar";
import { BackdropLayer } from "../components/BackdropLayer";
import { DiceRoller } from "../components/DiceRoller";
import { DirectorDrawer } from "../components/DirectorDrawer";
import { GameHeader } from "../components/GameHeader";
import { GridPreview } from "../components/GridPreview";
import { LockInTurnButton } from "../components/LockInTurnButton";
import { NarrationLog } from "../components/NarrationLog";
import { PartyRail } from "../components/PartyRail";
import { QuestClockRails } from "../components/QuestClockRails";
import { TileActionSheet, type TileAction } from "../components/TileActionSheet";
import { useActionDraft } from "../hooks/useActionDraft";
import { createRewindSegment, isMockFeedEnabled, type MockFeedMessage } from "../hooks/mockFeed";
import { useGameSocket } from "../hooks/useGameSocket";
import { createHostScopedPlotFixture, type HostScopedPlot } from "../lib/hostScoped";
import { useRoute } from "../router";
import type { ClientMessage, ConfirmActionMessage, HostOverrideAction, Point } from "../types/protocol";
import { AssetLoader, EMPTY_MANIFEST, loadManifest } from "../visual/assetLoader";

export interface GameScreenProps {
  role: "host" | "player";
  roomCode: string;
  /** Mock pacing override (ms) — tests use 0. */
  mockStepDelayMs?: number;
  /** Test seam: custom mock feed (default: createMockFeed inside the hook). */
  mockFeed?: MockFeedMessage[];
}

export function GameScreen({ role, roomCode, mockStepDelayMs, mockFeed }: GameScreenProps) {
  // Mock-mode causal response: the host's rewind_last_turn splices in the
  // restored-state segment (plan §8 Time Machine). Ignored by real sockets.
  const handleMockSplice = useCallback(
    (msg: ClientMessage): MockFeedMessage[] => {
      if (role !== "host") return [];
      if (msg.type === "host_override" && msg.action === "rewind_last_turn") {
        return createRewindSegment({ roomCode, stepDelayMs: mockStepDelayMs ?? 240 });
      }
      return [];
    },
    [role, roomCode, mockStepDelayMs],
  );

  const { state, send } = useGameSocket({
    roomCode,
    role,
    stepDelayMs: mockStepDelayMs,
    feed: mockFeed,
    mockSplice: handleMockSplice,
  });
  const route = useRoute();
  const titleParam = route.search.get("title");
  const isPlayer = role === "player";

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

  // ---- V6 player interaction: draft → sheet → lock-in ---------------------
  const { draft, setMove, setTarget, setQuickAction, setText, setWhisper, clear: clearDraft } = useActionDraft();
  const [selectedTile, setSelectedTile] = useState<Point | null>(null);
  const [lockedInTurn, setLockedInTurn] = useState<number | null>(null);

  const handleTileTap = useCallback((point: Point) => setSelectedTile(point), []);
  const closeSheet = useCallback(() => setSelectedTile(null), []);

  const handleTileAction = useCallback(
    (action: TileAction) => {
      if (action.kind === "move") setMove(action.point);
      else if (action.kind === "interact") setTarget("interactable", action.interactableId, action.label);
      else setTarget("entity", action.entityId, action.label);
      setSelectedTile(null);
    },
    [setMove, setTarget],
  );

  const handleLockIn = useCallback(
    (msg: ConfirmActionMessage) => {
      send(msg);
      setLockedInTurn(state.turnNumber);
      clearDraft();
    },
    [send, state.turnNumber, clearDraft],
  );

  const handleRoll = useCallback(
    (checkId: string) => send({ type: "submit_dice_roll", check_id: checkId }),
    [send],
  );

  // ---- host director: overrides, OOC notes, host-scoped secret plot -------
  const [lastNote, setLastNote] = useState<string | null>(null);
  // The GM secret plot lives ONLY on the host-scoped boundary (lib/hostScoped,
  // decision D7/R3) — mock mode seeds a local fixture; V8 wires the real
  // host-authenticated channel. Player-safe GameState never carries it.
  const hostPlot = useMemo<HostScopedPlot | null>(
    () => (isMockFeedEnabled() ? createHostScopedPlotFixture(roomCode) : null),
    [roomCode],
  );
  const handleOverride = useCallback(
    (action: HostOverrideAction) => send({ type: "host_override", action }),
    [send],
  );
  const handleNote = useCallback(
    (note: string) => {
      send({ type: "host_director_note", note });
      setLastNote(note);
    },
    [send],
  );

  const selectedTileRecord = useMemo(() => {
    if (!selectedTile || !state.grid) return null;
    return state.grid.tiles.find((t) => t.x === selectedTile.x && t.y === selectedTile.y) ?? null;
  }, [selectedTile, state.grid]);

  return (
    <div className="relative min-h-dvh bg-zinc-950 text-zinc-100">
      <BackdropLayer backdrop={backdrop} />

      <GameHeader state={state} title={title} roomCode={roomCode} role={role} />

      <main className="mx-auto grid max-w-3xl gap-3 px-3 py-3 md:grid-cols-[minmax(0,1fr)_17rem]">
        <section className="min-w-0 space-y-3">
          <NarrationLog lines={state.narration} loader={loader} />

          <DiceRoller
            prompts={state.dicePrompts}
            phase={state.phase}
            onRoll={handleRoll}
            readOnly={!isPlayer}
          />

          <GridPreview
            grid={state.grid}
            party={state.party}
            reachableTiles={state.reachableTiles}
            badges={state.badges}
            onTileTap={isPlayer ? handleTileTap : undefined}
            selectedTile={selectedTile}
          />

          {isPlayer && (
            <div className="space-y-3">
              <ActionInputBar
                text={draft.text}
                quickAction={draft.quickAction}
                isWhisper={draft.isWhisper}
                phase={state.phase}
                onTextChange={setText}
                onQuickAction={setQuickAction}
                onWhisperChange={setWhisper}
              />
              <LockInTurnButton
                draft={draft}
                phase={state.phase}
                turnNumber={state.turnNumber}
                lockedInTurn={lockedInTurn}
                onLockIn={handleLockIn}
              />
            </div>
          )}
        </section>

        <aside className="min-w-0 space-y-3">
          {role === "host" && (
            <DirectorDrawer
              onOverride={handleOverride}
              onNote={handleNote}
              plot={hostPlot}
              clocks={state.worldClocks}
              sentNote={lastNote}
            />
          )}
          <PartyRail party={state.party} loader={loader} />
          <QuestClockRails quests={state.quests} clocks={state.worldClocks} />

          {state.diceResults.length > 0 && (
            <section aria-label="Recent rolls" className="rounded-md border border-zinc-800 bg-zinc-950/70 p-2 text-sm">
              <h2 className="text-xs font-bold uppercase tracking-wide text-zinc-400">Recent rolls</h2>
              <ul className="mt-0.5 space-y-0.5">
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

      {isPlayer && (
        <TileActionSheet
          point={selectedTile}
          tile={selectedTileRecord}
          entities={state.grid?.entities ?? []}
          interactables={state.grid?.interactables ?? []}
          party={state.party}
          characterId={state.characterId}
          reachableTiles={state.reachableTiles}
          phase={state.phase}
          onChoose={handleTileAction}
          onClose={closeSheet}
        />
      )}
    </div>
  );
}
