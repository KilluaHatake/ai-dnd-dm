/**
 * BackdropLayer — full-bleed atmospheric backdrop with a CSS crossfade (v1 cut
 * of plan §11 "Full-Bleed Atmospheric Backdrop").
 *
 * The newest resolved backdrop fades in over the previous one (keyframes in
 * index.css; `prefers-reduced-motion` disables the animation). No PixiJS, no
 * canvas — v1 is text-first DOM rendering; the phase-2 HostCanvasStage would
 * replace this layer. A dark scrim keeps narration/grid contrast readable.
 *
 * The `backdrop-image` test id marks only the CURRENT layer's <img>, so
 * consumers (and the e2e gate) always resolve exactly one element.
 */
import { useEffect, useState } from "react";
import type { ResolvedBackdrop } from "../visual/assetLoader";

interface BackdropLayerEntry {
  key: string;
  gradientCss: string;
  src: string | null;
}

export interface BackdropLayerProps {
  backdrop: ResolvedBackdrop | null;
}

export function BackdropLayer({ backdrop }: BackdropLayerProps) {
  const [layers, setLayers] = useState<BackdropLayerEntry[]>([]);

  useEffect(() => {
    if (!backdrop) return;
    const entry: BackdropLayerEntry = {
      key: backdrop.id,
      gradientCss: backdrop.fallback.gradientCss,
      src: backdrop.src,
    };
    setLayers((prev) => {
      const last = prev[prev.length - 1];
      if (last && last.key === entry.key) return prev; // same backdrop → no re-fade
      return [...prev, entry].slice(-2); // keep at most two layers for the crossfade
    });
  }, [backdrop]);

  if (layers.length === 0) return null;

  return (
    <>
      {layers.map((layer, index) => {
        const isCurrent = index === layers.length - 1;
        return (
          <div
            key={`${layer.key}:${index}`}
            aria-hidden
            className="pointer-events-none fixed inset-0 -z-20"
            style={{ background: layer.gradientCss }}
          >
            {layer.src && (
              <img
                src={layer.src}
                alt=""
                data-testid={isCurrent ? "backdrop-image" : undefined}
                className={`pointer-events-none fixed inset-0 -z-10 h-full w-full object-cover ${
                  isCurrent ? "backdrop-fade-in" : "opacity-50"
                }`}
                onError={(e) => {
                  e.currentTarget.style.display = "none";
                }}
              />
            )}
          </div>
        );
      })}
      <div aria-hidden className="pointer-events-none fixed inset-0 -z-10 bg-zinc-950/70" />
    </>
  );
}
