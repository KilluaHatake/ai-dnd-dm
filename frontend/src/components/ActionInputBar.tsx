/**
 * ActionInputBar — freeform action text + quick-action chips + whisper toggle
 * (plan §11 mobile controller: "speak/type custom intent").
 *
 * Pure collector: everything lands in the useActionDraft store; submission
 * happens via LockInTurnButton (ONE confirm_action per lock-in). Disabled
 * outside COLLECTING_ACTIONS — the GM narrates until the window opens.
 *
 * SAFETY: text renders as plain values/text nodes only; no HTML anywhere.
 */
import type { GamePhase } from "../types/protocol";

/**
 * Quick-action chips (contract: `quick_action` is a free string — slugs keep
 * them stable for the V5+ adjudicator; labels are display-only).
 */
export const QUICK_ACTIONS = [
  { id: "look_around", label: "Look around" },
  { id: "search_area", label: "Search the area" },
  { id: "help_ally", label: "Help an ally" },
  { id: "stand_ready", label: "Stand ready" },
  { id: "hide", label: "Hide" },
] as const;

export interface ActionInputBarProps {
  text: string;
  quickAction: string | null;
  isWhisper: boolean;
  phase: GamePhase | null;
  onTextChange: (text: string) => void;
  onQuickAction: (id: string | null) => void;
  onWhisperChange: (isWhisper: boolean) => void;
}

export function ActionInputBar({
  text,
  quickAction,
  isWhisper,
  phase,
  onTextChange,
  onQuickAction,
  onWhisperChange,
}: ActionInputBarProps) {
  const open = phase === "COLLECTING_ACTIONS";

  return (
    <section aria-label="Action input" data-testid="action-input-bar" className="space-y-2">
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Quick actions">
        {QUICK_ACTIONS.map((qa) => {
          const active = quickAction === qa.id;
          return (
            <button
              key={qa.id}
              type="button"
              aria-pressed={active}
              disabled={!open}
              data-testid={`quick-${qa.id}`}
              onClick={() => onQuickAction(active ? null : qa.id)}
              className={`min-h-11 rounded-full border px-3 text-xs font-semibold focus:outline-none focus-visible:ring-2 focus-visible:ring-amber-300 disabled:cursor-not-allowed disabled:opacity-40 ${
                active
                  ? "border-amber-400 bg-amber-500/20 text-amber-200"
                  : "border-zinc-700 bg-zinc-900 text-zinc-300"
              }`}
            >
              {qa.label}
            </button>
          );
        })}
      </div>

      <div className="flex items-stretch gap-1.5">
        <input
          type="text"
          value={text}
          disabled={!open}
          aria-label="Action text"
          data-testid="action-text-input"
          placeholder={open ? "Say or do something… (freeform intent)" : "Action window closed"}
          onChange={(e) => onTextChange(e.target.value)}
          className="h-11 min-w-0 flex-1 rounded border border-zinc-700 bg-zinc-950 px-3 text-sm placeholder:text-zinc-600 focus:border-amber-400 focus:outline-none disabled:opacity-40"
        />
        <button
          type="button"
          role="switch"
          aria-checked={isWhisper}
          disabled={!open}
          data-testid="whisper-toggle"
          onClick={() => onWhisperChange(!isWhisper)}
          title="Whisper: send this action as a private aside to the GM"
          className={`min-h-11 rounded border px-3 text-xs font-semibold focus:outline-none focus-visible:ring-2 focus-visible:ring-amber-300 disabled:cursor-not-allowed disabled:opacity-40 ${
            isWhisper
              ? "border-violet-400 bg-violet-500/20 text-violet-200"
              : "border-zinc-700 bg-zinc-900 text-zinc-400"
          }`}
        >
          🤫 Whisper
        </button>
      </div>

      {!open && (
        <p className="text-[11px] text-zinc-500" role="status" data-testid="input-closed-hint">
          Input opens during COLLECTING_ACTIONS — the GM narrates until then.
        </p>
      )}
    </section>
  );
}
