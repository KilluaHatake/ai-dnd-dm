/**
 * DirectorDrawer — Host-only control drawer (plan §11; wired in task V6).
 *
 * GameScreen renders this ONLY for role === "host". The GM secret-plot panel
 * reads the HOST-SCOPED boundary (lib/hostScoped.ts) — never the player-safe
 * GameState — mirroring the server's R3 exclusion (decision D7). In mock mode
 * the plot comes from a local fixture and `rewind_last_turn` causally splices
 * the restored snapshot (mockFeed.createRewindSegment via useGameSocket's
 * mockSplice); the real backend delivers overrides/director notes over the
 * host socket (frozen host_override / host_director_note frames). V8 still
 * owes a host-authenticated channel for the GM secret PLOT itself (no wire
 * field carries it — R3).
 *
 * V6b (scope 4/5): the LOBBY "Start campaign" control emits the frozen
 * start_campaign frame (theme_prompt optional); the hub backgrounds worldgen
 * and phase frames cover the wait. Override buttons gate on the machine's
 * real preconditions (a turn receipt must exist for rewind/regenerate; long
 * rest only while the party is idle) so the host never fires a frame the
 * state machine would silently reject (OQ3 has no error channel).
 *
 * SAFETY: notes/plot render as plain text nodes only — never HTML.
 */
import { useState, type FormEvent } from "react";
import type { HostScopedPlot } from "../lib/hostScoped";
import type { GamePhase, HostOverrideAction, WorldClockPublic } from "../types/protocol";

const OVERRIDES: { label: string; hint: string; action: HostOverrideAction; testId: string }[] = [
  {
    label: "Rewind scene",
    hint: "Step the campaign back one turn",
    action: "rewind_last_turn",
    testId: "override-rewind",
  },
  {
    label: "Regenerate narration",
    hint: "Re-roll the GM's last passage",
    action: "regenerate_last_turn",
    testId: "override-regenerate",
  },
  {
    label: "Long rest",
    hint: "Advance the day, reset HP",
    action: "trigger_long_rest",
    testId: "override-long-rest",
  },
];

export interface DirectorDrawerProps {
  onOverride: (action: HostOverrideAction) => void;
  onNote: (note: string) => void;
  /** Host-scoped GM secret plot (mock fixture or null → V8 placeholder). */
  plot: HostScopedPlot | null;
  clocks: WorldClockPublic[];
  /** Local echo of the last sent OOC note (the frozen contract has no ack). */
  sentNote?: string | null;
  /** Current campaign phase (gates start/long-rest; undefined → ungated). */
  phase?: GamePhase | null;
  /** Current turn number (gates the time machine; undefined → ungated). */
  turnNumber?: number;
  /** Emit start_campaign (theme prompt); section renders in LOBBY only. */
  onStartCampaign?: (themePrompt: string) => void;
}

/** Machine preconditions for each override (state_machine.py semantics).
 *  Undefined inputs (mock/legacy renders) stay ungated. */
function overrideGate(
  action: HostOverrideAction,
  phase: GamePhase | null | undefined,
  turnNumber: number | undefined,
): { disabled: boolean; reason?: string } {
  if (
    turnNumber !== undefined &&
    turnNumber < 1 &&
    (action === "rewind_last_turn" || action === "regenerate_last_turn")
  ) {
    return { disabled: true, reason: "No adjudicated turn yet — the time machine needs one resolved turn." };
  }
  if (
    phase !== undefined &&
    phase !== null &&
    action === "trigger_long_rest" &&
    phase !== "COLLECTING_ACTIONS" &&
    phase !== "NARRATING"
  ) {
    return { disabled: true, reason: "Long rest only works while the party is idle (COLLECTING_ACTIONS / NARRATING)." };
  }
  return { disabled: false };
}

export function DirectorDrawer({
  onOverride,
  onNote,
  plot,
  clocks,
  sentNote,
  phase,
  turnNumber,
  onStartCampaign,
}: DirectorDrawerProps) {
  const [note, setNote] = useState("");
  const [theme, setTheme] = useState("");

  const submitNote = (event: FormEvent) => {
    event.preventDefault();
    const trimmed = note.trim();
    if (!trimmed) return;
    onNote(trimmed);
    setNote("");
  };

  const submitStart = (event: FormEvent) => {
    event.preventDefault();
    onStartCampaign?.(theme.trim());
  };

  return (
    <details className="rounded-md border border-zinc-800 bg-zinc-950/80" data-testid="director-drawer">
      <summary className="min-h-11 cursor-pointer list-none p-3 text-sm font-semibold text-amber-300">
        Host director ▸
      </summary>
      <div className="space-y-3 p-2 pt-0">
        {onStartCampaign && phase === "LOBBY" && (
          // V6b scope 4/5: the frozen start_campaign frame — the hub runs
          // worldgen as a background task; phase frames cover the wait.
          <form
            onSubmit={submitStart}
            data-testid="start-campaign-section"
            className="space-y-1.5 rounded border border-emerald-500/40 bg-emerald-500/10 p-2"
          >
            <label htmlFor="theme-prompt" className="block text-[11px] font-semibold uppercase tracking-wide text-emerald-300">
              Start the campaign
            </label>
            <input
              id="theme-prompt"
              type="text"
              value={theme}
              data-testid="theme-input"
              onChange={(e) => setTheme(e.target.value)}
              placeholder="Theme prompt (optional) — e.g. a drowned kingdom under an eclipse"
              className="h-11 w-full rounded border border-zinc-700 bg-zinc-950 px-2 text-sm placeholder:text-zinc-600 focus:border-emerald-400 focus:outline-none"
            />
            <button
              type="submit"
              data-testid="start-campaign"
              className="h-11 w-full rounded bg-emerald-500 text-sm font-bold text-zinc-950 hover:bg-emerald-400 focus:outline-none focus:ring-2 focus:ring-emerald-300"
            >
              Generate world &amp; open the session
            </button>
            <p className="text-[10px] text-zinc-400">
              World generation runs in the background — progress streams as phase frames, then the
              opening narration and the first action window.
            </p>
          </form>
        )}

        <div className="space-y-1.5">
          {OVERRIDES.map((control) => {
            const gate = overrideGate(control.action, phase, turnNumber);
            return (
              <button
                key={control.action}
                type="button"
                data-testid={control.testId}
                title={gate.reason ?? control.hint}
                disabled={gate.disabled}
                onClick={() => onOverride(control.action)}
                className={`w-full rounded border border-zinc-700 bg-zinc-900 px-3 py-2 text-left text-sm hover:border-amber-400/60 focus:outline-none focus-visible:ring-2 focus-visible:ring-amber-300 ${
                  gate.disabled ? "cursor-not-allowed text-zinc-500 opacity-50" : "text-zinc-200"
                }`}
                style={{ minHeight: 44 }}
              >
                {control.label}
                <span className="block text-[10px] text-zinc-500">{gate.reason ?? control.hint}</span>
              </button>
            );
          })}
        </div>

        <form onSubmit={submitNote} className="space-y-1.5">
          <label htmlFor="director-note" className="block text-[11px] font-semibold uppercase tracking-wide text-zinc-400">
            OOC note
          </label>
          <div className="flex gap-1.5">
            <input
              id="director-note"
              type="text"
              value={note}
              data-testid="note-input"
              onChange={(e) => setNote(e.target.value)}
              placeholder="Pin an out-of-character note…"
              className="h-11 min-w-0 flex-1 rounded border border-zinc-700 bg-zinc-950 px-2 text-sm placeholder:text-zinc-600 focus:border-amber-400 focus:outline-none"
            />
            <button
              type="submit"
              data-testid="note-send"
              disabled={!note.trim()}
              className="min-h-11 rounded border border-amber-500/60 bg-zinc-950 px-3 text-xs font-bold text-amber-300 hover:bg-amber-500/10 disabled:cursor-not-allowed disabled:opacity-40"
              style={{ minHeight: 44 }}
            >
              Send
            </button>
          </div>
          {sentNote && (
            <p className="text-[10px] text-zinc-500" role="status" data-testid="note-sent">
              OOC note sent: “{sentNote}”
            </p>
          )}
        </form>

        <section aria-label="Director clocks" data-testid="director-clocks" className="space-y-1">
          <h3 className="text-[11px] font-semibold uppercase tracking-wide text-zinc-400">Clocks</h3>
          {clocks.length === 0 ? (
            <p className="text-xs text-zinc-500">None yet.</p>
          ) : (
            <ul className="space-y-0.5">
              {clocks.map((clock) => (
                <li key={clock.clock_id} className="flex items-center gap-2 text-xs text-zinc-300">
                  <span className="min-w-0 flex-1 truncate">{clock.name}</span>
                  {clock.is_triggered && (
                    <span className="rounded bg-red-500/15 px-1 py-0.5 text-[9px] font-bold text-red-400">TRIGGERED</span>
                  )}
                  <span className="text-zinc-500">
                    {clock.segments_filled}/{clock.segments_total}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>

        {/* GM secret plot — HOST-SCOPED boundary only (lib/hostScoped.ts, D7/R3). */}
        {plot ? (
          <section
            aria-label="GM secret plot"
            data-testid="gm-secret-plot"
            className="rounded border border-violet-500/40 bg-violet-500/10 p-2"
          >
            <h3 className="text-[11px] font-bold uppercase tracking-wide text-violet-300">
              GM secret plot{" "}
              <span className="ml-1 rounded bg-zinc-900 px-1 py-0.5 text-[9px] font-normal text-zinc-400">{plot.source}</span>
            </h3>
            <p className="mt-1 text-xs leading-relaxed text-zinc-200">{plot.summary}</p>
          </section>
        ) : (
          <p className="text-[10px] text-zinc-500" data-testid="gm-secret-plot-pending">
            GM secret plot arrives with the host-scoped backend channel (V8).
          </p>
        )}
      </div>
    </details>
  );
}
