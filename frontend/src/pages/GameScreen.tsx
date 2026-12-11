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
 *
 * V6b real-mode wiring (task scope 1/3/6): credentials come from the
 * per-tab session (lib/session.ts) the REST lobby stored — host token for
 * /host/:code, OQ2 ticket + rotated character token for /play/:code. A
 * player without a character sees the CharacterBuilder (LOBBY-only on the
 * server); rotated player tokens are persisted for reload-resilient auth
 * (frozen D3 step 4). Missing sessions and terminal WS closes surface as
 * visible banners instead of silent failures.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { ActionInputBar } from "../components/ActionInputBar";
import { BackdropLayer } from "../components/BackdropLayer";
import { CharacterBuilder } from "../components/CharacterBuilder";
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
import { useGameSocket, WS_CLOSE } from "../hooks/useGameSocket";
import { createHostScopedPlotFixture, type HostScopedPlot } from "../lib/hostScoped";
import { loadHostSession, loadPlayerSession, savePlayerToken } from "../lib/session";
import { navigate, useRoute } from "../router";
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

  // ---- V6b real-mode session wiring (lib/session.ts) ------------------------
  // Host: the one-shot token from POST /api/campaigns, scoped to THIS room
  // code (a token from another campaign would earn a terminal 4402). Player:
  // the OQ2 ticket, later superseded by the rotated character token. Mock
  // mode bypasses both — the scripted feed needs no credentials.
  const isMock = isMockFeedEnabled();
  const isPlayer = role === "player";
  const hostSession = useMemo(() => {
    if (role !== "host" || isMock) return null;
    const session = loadHostSession();
    return session && session.roomCode === roomCode ? session : null;
  }, [role, isMock, roomCode]);
  const playerSession = useMemo(
    () => (isPlayer && !isMock ? loadPlayerSession(roomCode) : null),
    [isPlayer, isMock, roomCode],
  );
  const missingHostSession = role === "host" && !isMock && hostSession === null;
  const missingPlayerSession = isPlayer && !isMock && playerSession === null;

  const { state, send } = useGameSocket({
    roomCode,
    role,
    hostToken: hostSession?.hostToken ?? null,
    playerToken: playerSession?.playerToken ?? null,
    // No credential → don't even connect (auth would be refused 4402).
    enabled: !missingHostSession && !missingPlayerSession,
    stepDelayMs: mockStepDelayMs,
    feed: mockFeed,
    mockSplice: handleMockSplice,
  });
  const route = useRoute();
  const titleParam = route.search.get("title");

  // D3 step 4 rotation: persist the freshest player token so a reload
  // reconnects with the CURRENT credential (a superseded one is terminal).
  useEffect(() => {
    if (isPlayer && !isMock && state.playerToken) {
      savePlayerToken(roomCode, state.playerToken);
    }
  }, [isPlayer, isMock, roomCode, state.playerToken]);

  // The frozen contract has NO "your character_id" ack for create_character
  // (the hub's only ack is the post-add state_snapshot). Derive it by
  // matching the party's player_name against this player's join name; every
  // later (re)connect carries character_id in auth_result directly.
  const playerName = playerSession?.playerName ?? null;
  const myCharacterId = useMemo(() => {
    if (state.characterId) return state.characterId;
    if (isPlayer && playerName) {
      return state.party.find((m) => m.player_name === playerName)?.character_id ?? null;
    }
    return null;
  }, [state.characterId, isPlayer, playerName, state.party]);

  // create_character is LOBBY-only server-side; wrong-phase frames are
  // swallowed (OQ3 — no error channel), so the builder blocks + explains
  // instead of submitting a frame that would vanish. Flagged for V8.
  const showCharacterBuilder = isPlayer && !isMock && state.connection === "open" && myCharacterId === null;
  const builderBlockedReason =
    state.phase !== null && state.phase !== "LOBBY"
      ? "The campaign has already left the LOBBY, and the server only accepts create_character there (wrong-phase frames are dropped with no error channel — a backend gap flagged for V8). Start a fresh campaign from the landing page, or join this one as a spectator."
      : null;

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

  const handleTileTap = useCallback(
    (point: Point) => {
      // V6b scope 5: actions are locked outside the collection window — the
      // server rejects confirm_action in any other phase (and the hub would
      // swallow the rejection), so don't even open the sheet.
      if (state.phase !== "COLLECTING_ACTIONS") return;
      setSelectedTile(point);
    },
    [state.phase],
  );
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
  // V6b scope 4/5: the frozen start_campaign frame (LOBBY → WORLD_GEN, run
  // by the hub as a background task; phase frames cover the wait).
  const handleStartCampaign = useCallback(
    (themePrompt: string) => send({ type: "start_campaign", theme_prompt: themePrompt || null, lore_pack_id: null }),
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

      {/* V6b polish: session/connection banners (scope 6) — visible, never silent. */}
      {(missingHostSession || missingPlayerSession) && (
        <div
          role="alert"
          data-testid={missingHostSession ? "host-session-missing" : "player-session-missing"}
          className="mx-auto mt-2 max-w-3xl rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-200"
        >
          {missingHostSession ? (
            <>
              No host session for {roomCode} in this tab. The host token lives only in the tab that
              created the campaign — reopen that tab, or{" "}
              <button
                type="button"
                onClick={() => navigate("/")}
                className="font-bold text-amber-300 underline focus:outline-none focus:ring-2 focus:ring-amber-300"
              >
                create a new campaign
              </button>
              .
            </>
          ) : (
            <>
              This tab has no join session for {roomCode}.{" "}
              <button
                type="button"
                onClick={() => navigate("/")}
                className="font-bold text-amber-300 underline focus:outline-none focus:ring-2 focus:ring-amber-300"
              >
                Join from the landing page
              </button>{" "}
              (name + room code) to receive a player token.
            </>
          )}
        </div>
      )}
      {state.connection === "reconnecting" && (
        <div
          role="status"
          data-testid="reconnect-banner"
          className="mx-auto mt-2 max-w-3xl rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200"
        >
          Connection lost — reconnecting… The room state resyncs automatically (state_snapshot on
          re-auth).
        </div>
      )}
      {state.connection === "error" && (
        <div
          role="alert"
          data-testid="ws-error-banner"
          className="mx-auto mt-2 max-w-3xl rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-200"
        >
          {state.terminalClose?.code === WS_CLOSE.REPLACED ? (
            <>Signed in on another tab or device — this connection was replaced (4409). Rejoin from the landing page to take a fresh session.</>
          ) : (
            <>
              The server rejected the connection
              {state.terminalClose ? ` (${state.terminalClose.code}${state.terminalClose.reason ? `: ${state.terminalClose.reason}` : ""})` : ""}
              {state.authError ? ` — ${state.authError}` : ""}. The token may be invalid or superseded
              (server restarts invalidate pre-creation join tickets).{" "}
              <button
                type="button"
                onClick={() => navigate("/")}
                className="font-bold text-amber-300 underline focus:outline-none focus:ring-2 focus:ring-amber-300"
              >
                Back to the landing page
              </button>
              .
            </>
          )}
        </div>
      )}

      <main className="mx-auto grid max-w-3xl gap-3 px-3 py-3 md:grid-cols-[minmax(0,1fr)_17rem]">
        <section className="min-w-0 space-y-3">
          {state.phase === "WORLD_GEN" && (
            // V6b scope 5: worldgen runs in the background — the phase
            // indicator covers the wait until the opening narration streams.
            <div
              role="status"
              data-testid="worldgen-indicator"
              className="flex items-start gap-2 rounded-md border border-violet-500/40 bg-violet-500/10 px-3 py-2 text-sm text-violet-200"
            >
              <span
                aria-hidden
                className="mt-0.5 h-4 w-4 shrink-0 animate-spin rounded-full border-2 border-violet-300/30 border-t-violet-300"
              />
              <span>
                Generating the world… The GM is weaving factions, locations, quests, and clocks in
                the background. Progress streams as phase frames, then the opening narration —
                actions unlock at COLLECTING_ACTIONS.
              </span>
            </div>
          )}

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
              {showCharacterBuilder ? (
                // V6b scope 3: no character yet → the builder IS the action UI
                // (the server's only character path is create_character, LOBBY-only).
                <CharacterBuilder
                  playerName={playerName}
                  disabledReason={builderBlockedReason}
                  onCreate={(msg) => send(msg)}
                />
              ) : (
                <>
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
                </>
              )}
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
              phase={state.phase}
              turnNumber={state.turnNumber}
              onStartCampaign={handleStartCampaign}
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
          characterId={myCharacterId}
          reachableTiles={state.reachableTiles}
          phase={state.phase}
          onChoose={handleTileAction}
          onClose={closeSheet}
        />
      )}
    </div>
  );
}
