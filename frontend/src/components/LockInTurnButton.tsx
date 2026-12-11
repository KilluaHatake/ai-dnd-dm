/**
 * LockInTurnButton — submits the collected draft as ONE frozen-shape
 * ConfirmActionMessage (plan §11 "Lock In Turn").
 *
 * Disabled unless: the action window is open (COLLECTING_ACTIONS), the draft
 * has content, and this turn isn't locked in yet. The server's phase_changed
 * → ADJUDICATING is the visible confirmation that the lock-in landed.
 */
import type { ActionDraft } from "../hooks/useActionDraft";
import { buildConfirmAction } from "../hooks/useActionDraft";
import type { ConfirmActionMessage, GamePhase } from "../types/protocol";
import { QUICK_ACTIONS } from "./ActionInputBar";

export interface LockInTurnButtonProps {
  draft: ActionDraft;
  phase: GamePhase | null;
  turnNumber: number;
  /** turn number already locked in this session (null → nothing locked). */
  lockedInTurn: number | null;
  onLockIn: (msg: ConfirmActionMessage) => void;
}

/** Human-readable chips for what the draft will submit (display only). */
export function draftSummary(draft: ActionDraft): string[] {
  const parts: string[] = [];
  if (draft.moveTo) parts.push(`Move → (${draft.moveTo.x}, ${draft.moveTo.y})`);
  if (draft.targetId && draft.targetLabel) {
    parts.push(`${draft.targetKind === "entity" ? "Attack" : "Interact"}: ${draft.targetLabel}`);
  }
  if (draft.quickAction) {
    const label = QUICK_ACTIONS.find((qa) => qa.id === draft.quickAction)?.label ?? draft.quickAction;
    parts.push(label);
  }
  if (draft.text.trim()) parts.push(`Say: "${draft.text.trim()}"`);
  if (draft.isWhisper) parts.push("Whisper");
  return parts;
}

export function LockInTurnButton({ draft, phase, turnNumber, lockedInTurn, onLockIn }: LockInTurnButtonProps) {
  const open = phase === "COLLECTING_ACTIONS";
  const locked = lockedInTurn === turnNumber;
  const hasContent = Boolean(
    draft.moveTo || draft.targetId || draft.quickAction || draft.text.trim(),
  );
  const enabled = open && hasContent && !locked;
  const summary = draftSummary(draft);

  return (
    <section aria-label="Lock in turn" data-testid="lock-in" className="space-y-1.5">
      {summary.length > 0 && (
        <ul data-testid="lock-in-summary" className="flex flex-wrap gap-1" aria-label="Collected actions">
          {summary.map((part) => (
            <li key={part} className="rounded bg-zinc-800 px-2 py-0.5 text-[11px] text-zinc-200">
              {part}
            </li>
          ))}
        </ul>
      )}

      <button
        type="button"
        data-testid="lock-in-button"
        disabled={!enabled}
        onClick={() => onLockIn(buildConfirmAction(draft))}
        className="w-full rounded bg-amber-500 px-4 font-bold text-zinc-950 hover:bg-amber-400 focus:outline-none focus-visible:ring-2 focus-visible:ring-amber-300 disabled:cursor-not-allowed disabled:bg-zinc-700 disabled:text-zinc-400"
        style={{ minHeight: 48 }}
      >
        {locked ? `Locked in ✓ (turn ${turnNumber})` : "Lock in turn"}
      </button>

      <p className="text-[11px] text-zinc-500" role="status" data-testid="lock-in-hint">
        {locked
          ? "Waiting for the GM — the phase advances when every player is in."
          : open
            ? "Collect a move, target, quick action, or text — then lock in."
            : "Lock-in opens during COLLECTING_ACTIONS."}
      </p>
    </section>
  );
}
