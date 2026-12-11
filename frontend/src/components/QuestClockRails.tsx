/**
 * QuestClockRails — active quests + world clocks (Blades-style segment meters)
 * for the side rail (plan §11).
 */
import type { QuestPublic, WorldClockPublic } from "../types/protocol";

export interface QuestClockRailsProps {
  quests: QuestPublic[];
  clocks: WorldClockPublic[];
}

export function QuestClockRails({ quests, clocks }: QuestClockRailsProps) {
  return (
    <div className="space-y-3">
      <section aria-label="Quests" className="rounded-md border border-zinc-800 bg-zinc-950/70 p-2">
        <h3 className="mb-1 text-xs font-bold uppercase tracking-wide text-amber-300">Quests</h3>
        {quests.length === 0 ? (
          <p className="text-sm text-zinc-500">None yet.</p>
        ) : (
          <ul className="space-y-1">
            {quests.map((quest) => (
              <li key={quest.quest_id} className="rounded border border-zinc-800 bg-zinc-900/60 p-1.5 text-sm">
                <span className="font-medium text-zinc-100">{quest.title}</span>{" "}
                <span className="text-[10px] uppercase text-zinc-400">
                  {quest.quest_type} · {quest.status}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-label="World clocks" className="rounded-md border border-zinc-800 bg-zinc-950/70 p-2">
        <h3 className="mb-1 text-xs font-bold uppercase tracking-wide text-amber-300">World clocks</h3>
        {clocks.length === 0 ? (
          <p className="text-sm text-zinc-500">None yet.</p>
        ) : (
          <ul className="space-y-2">
            {clocks.map((clock) => (
              <li key={clock.clock_id}>
                <div className="flex items-center gap-2">
                  <p className="min-w-0 flex-1 truncate text-sm text-zinc-200">{clock.name}</p>
                  {clock.is_triggered && (
                    <span className="rounded bg-red-500/15 px-1.5 py-0.5 text-[10px] font-bold text-red-400">
                      TRIGGERED
                    </span>
                  )}
                </div>
                <div
                  className="mt-1 flex gap-0.5"
                  role="meter"
                  aria-label={`${clock.name} clock`}
                  aria-valuenow={clock.segments_filled}
                  aria-valuemin={0}
                  aria-valuemax={clock.segments_total}
                >
                  {Array.from({ length: clock.segments_total }, (_, i) => (
                    <span
                      key={i}
                      aria-hidden
                      className={`h-2.5 w-2.5 rounded-sm ${i < clock.segments_filled ? "bg-amber-400" : "bg-zinc-700"}`}
                    />
                  ))}
                </div>
                <p className="mt-0.5 text-[10px] text-zinc-500">
                  {clock.segments_filled}/{clock.segments_total} segments
                </p>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}