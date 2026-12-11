/**
 * NarrationLog — GM/NPC stream renderer (plan §11 subtitles).
 *
 * SAFETY: narration text is rendered exclusively as React text nodes. The GM
 * stream is untrusted input — never use dangerouslySetInnerHTML here (or
 * anywhere else) for narration content.
 */
import type { NarrationLine } from "../hooks/useGameSocket";
import type { AssetLoader } from "../visual/assetLoader";

/** Speaker → color class (GM = gold parchment, NPC = arcane violet). */
export function speakerClass(speaker: string): string {
  return speaker.trim().toUpperCase() === "GM" ? "text-amber-300" : "text-violet-300";
}

export interface PortraitChipProps {
  loader: AssetLoader;
  portraitId: string | null;
  /** alt text / tooltip; falls back to the portrait id. */
  name?: string;
  className?: string;
}

/** Portrait image when the manifest resolves it, initials chip otherwise. */
export function PortraitChip({ loader, portraitId, name, className = "h-8 w-8" }: PortraitChipProps) {
  if (!portraitId) return null;
  const resolved = loader.loadPortrait(portraitId);
  if (resolved.src) {
    return (
      <img
        src={resolved.src}
        alt={name ?? portraitId}
        className={`${className} rounded-full border border-zinc-600 bg-zinc-800 object-cover`}
        loading="lazy"
      />
    );
  }
  return (
    <span
      aria-hidden
      className={`${className} flex items-center justify-center rounded-full text-xs font-bold text-zinc-900`}
      style={{ backgroundColor: resolved.fallback.color ?? "#94a3b8" }}
    >
      {resolved.fallback.initials ?? "?"}
    </span>
  );
}

export interface NarrationLogProps {
  lines: NarrationLine[];
  loader: AssetLoader;
  className?: string;
}

export function NarrationLog({ lines, loader, className = "" }: NarrationLogProps) {
  if (lines.length === 0) {
    return (
      <p className="rounded-md border border-dashed border-zinc-700 p-3 text-sm text-zinc-500" role="status">
        The tale begins…
      </p>
    );
  }
  return (
    <ol className={`space-y-2 ${className}`} role="log" aria-live="polite" aria-label="Narration">
      {lines.map((line, index) => (
        <li
          key={`${line.turn_number}:${line.speaker}:${index}`}
          className="rounded-md border border-zinc-800 bg-zinc-950/70 p-2"
        >
          <div className="mb-1 flex items-center gap-2">
            <PortraitChip loader={loader} portraitId={line.portrait_id} name={line.speaker} className="h-6 w-6" />
            <span className={`text-xs font-bold uppercase tracking-wide ${speakerClass(line.speaker)}`}>
              {line.speaker}
            </span>
            <span className="text-[10px] text-zinc-500">turn {line.turn_number}</span>
          </div>
          {/* Plain text node — never HTML (see module header). */}
          <p className="whitespace-pre-wrap text-sm leading-relaxed text-zinc-100">{line.text}</p>
        </li>
      ))}
    </ol>
  );
}