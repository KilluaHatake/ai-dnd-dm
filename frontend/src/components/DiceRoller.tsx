/**
 * DiceRoller — server-driven dice UI (task V6, plan §11 "Roll d20").
 *
 * Renders the server's `dice_prompt` checks and emits `submit_dice_roll` per
 * check. Every number the UI shows (natural roll, modifier, total, outcome)
 * comes from the server's `dice_result` — the client NEVER performs roll math
 * or fakes outcomes. Roll buttons enable during ROLLING_DICE (the server
 * validates on receipt regardless); `readOnly` (host TV view) shows the
 * prompt without a Roll button — players roll on their own devices.
 *
 * SAFETY: skill/reason text renders as plain text nodes only.
 */
import type { DiceCheck, GamePhase } from "../types/protocol";

export interface DiceRollerProps {
  /** Unresolved checks from the latest dice_prompt (server-driven). */
  prompts: DiceCheck[];
  phase: GamePhase | null;
  /** Emit submit_dice_roll for a check (wired to the socket in GameScreen). */
  onRoll: (checkId: string) => void;
  /** Host/TV view: show prompts read-only (players roll on their devices). */
  readOnly?: boolean;
}

export function DiceRoller({ prompts, phase, onRoll, readOnly = false }: DiceRollerProps) {
  if (prompts.length === 0) return null;
  const rolling = phase === "ROLLING_DICE";

  return (
    <section
      aria-label="Dice prompts"
      data-testid="dice-prompts"
      className="rounded-md border border-amber-500/40 bg-amber-500/10 p-2"
    >
      <h2 className="text-xs font-bold uppercase tracking-wide text-amber-300">Roll required</h2>
      <ul className="mt-1 space-y-2">
        {prompts.map((check) => (
          <li key={check.check_id} data-testid={`dice-prompt-${check.check_id}`} className="text-sm text-zinc-100">
            <span className="font-semibold">{check.skill}</span> check — DC {check.dc} (+{check.modifier})
            <span className="block text-xs text-zinc-400">{check.reason}</span>
            {!readOnly && (
              <button
                type="button"
                data-testid={`roll-button-${check.check_id}`}
                disabled={!rolling}
                onClick={() => onRoll(check.check_id)}
                aria-label={`Roll d20 for ${check.skill} check`}
                className="mt-1 min-h-11 w-full rounded bg-amber-500 px-3 text-sm font-bold text-zinc-950 hover:bg-amber-400 focus:outline-none focus-visible:ring-2 focus-visible:ring-amber-300 disabled:cursor-not-allowed disabled:bg-zinc-700 disabled:text-zinc-400 sm:w-auto"
              >
                🎲 Roll d20
              </button>
            )}
          </li>
        ))}
      </ul>
      <p className="mt-1 text-[10px] text-zinc-500" role="status" data-testid="dice-window-hint">
        {readOnly
          ? "Players roll on their devices — results stream back as dice_result."
          : rolling
            ? "The server rolls for you — results arrive as dice_result."
            : "Dice open during ROLLING_DICE."}
      </p>
    </section>
  );
}
