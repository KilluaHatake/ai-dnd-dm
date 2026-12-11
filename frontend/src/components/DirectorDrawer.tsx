/**
 * DirectorDrawer — Host-only control drawer (plan §11; wired in task V6).
 *
 * GameScreen renders this ONLY for role === "host". The GM secret-plot panel
 * reads the HOST-SCOPED boundary (lib/hostScoped.ts) — never the player-safe
 * GameState — mirroring the server's R3 exclusion (decision D7). In mock mode
 * the plot comes from a local fixture and `rewind_last_turn` causally splices
 * the restored snapshot (mockFeed.createRewindSegment via useGameSocket's
 * mockSplice); V7/V8 wires the real backend actions + host-authenticated
 * channel for the plot.
 *
 * SAFETY: notes/plot render as plain text nodes only — never HTML.
 */
import { useState, type FormEvent } from "react";
import type { HostScopedPlot } from "../lib/hostScoped";
import type { HostOverrideAction, WorldClockPublic } from "../types/protocol";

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
}

export function DirectorDrawer({ onOverride, onNote, plot, clocks, sentNote }: DirectorDrawerProps) {
  const [note, setNote] = useState("");

  const submitNote = (event: FormEvent) => {
    event.preventDefault();
    const trimmed = note.trim();
    if (!trimmed) return;
    onNote(trimmed);
    setNote("");
  };

  return (
    <details className="rounded-md border border-zinc-800 bg-zinc-950/80" data-testid="director-drawer">
      <summary className="min-h-11 cursor-pointer list-none p-3 text-sm font-semibold text-amber-300">
        Host director ▸
      </summary>
      <div className="space-y-3 p-2 pt-0">
        <div className="space-y-1.5">
          {OVERRIDES.map((control) => (
            <button
              key={control.action}
              type="button"
              data-testid={control.testId}
              title={control.hint}
              onClick={() => onOverride(control.action)}
              className="w-full rounded border border-zinc-700 bg-zinc-900 px-3 py-2 text-left text-sm text-zinc-200 hover:border-amber-400/60 focus:outline-none focus-visible:ring-2 focus-visible:ring-amber-300"
              style={{ minHeight: 44 }}
            >
              {control.label}
              <span className="block text-[10px] text-zinc-500">{control.hint}</span>
            </button>
          ))}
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
