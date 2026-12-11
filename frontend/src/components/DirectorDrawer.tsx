/**
 * DirectorDrawer — Host-only control drawer (plan §11). V4 ships the layout
 * with disabled placeholders; the actions wire to backend WS in V7.
 */
const CONTROLS = [
  { label: "Rewind scene", hint: "Step the campaign back one turn — V7" },
  { label: "Regenerate narration", hint: "Re-roll the GM's last passage — V7" },
  { label: "Long rest", hint: "Advance the day, reset HP — V7" },
  { label: "OOC note", hint: "Pin an out-of-character note — V7" },
] as const;

export function DirectorDrawer() {
  return (
    <details className="rounded-md border border-zinc-800 bg-zinc-950/80" data-testid="director-drawer">
      <summary className="min-h-11 cursor-pointer list-none p-3 text-sm font-semibold text-amber-300">
        Host director ▸
      </summary>
      <div className="space-y-1.5 p-2 pt-0">
        {CONTROLS.map((control) => (
          <button
            key={control.label}
            type="button"
            disabled
            aria-disabled
            title={control.hint}
            className="w-full rounded border border-zinc-700 bg-zinc-900 px-3 py-2 text-left text-sm text-zinc-400"
            style={{ minHeight: 44 }}
          >
            {control.label}
            <span className="block text-[10px] text-zinc-500">{control.hint}</span>
          </button>
        ))}
        <p className="text-[10px] text-zinc-500">
          Director actions land with the backend in V7; placeholders in V4.
        </p>
      </div>
    </details>
  );
}