/**
 * NarrationLog tests — the GM stream is untrusted: it must render as plain
 * text nodes only (no HTML injection), with speaker colors + portrait chips.
 */
import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { NarrationLog } from "./NarrationLog";
import { AssetLoader, EMPTY_MANIFEST } from "../visual/assetLoader";
import type { NarrationLine } from "../hooks/useGameSocket";

const loader = new AssetLoader(EMPTY_MANIFEST);

describe("NarrationLog", () => {
  it("renders hostile markup in narration as inert text (no injection)", () => {
    const lines: NarrationLine[] = [
      {
        turn_number: 1,
        speaker: "GM",
        portrait_id: null,
        text: '<script>window.__pwned=1</script><img src=x onerror="window.__pwned=1">',
      },
    ];
    const { container } = render(<NarrationLog lines={lines} loader={loader} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect((window as unknown as Record<string, unknown>).__pwned).toBeUndefined();
    expect(container.textContent).toContain("<script>");
  });

  it("shows the empty state while the GM has not spoken", () => {
    render(<NarrationLog lines={[]} loader={loader} />);
    expect(screen.getByRole("status").textContent).toMatch(/tale begins/i);
  });

  it("colors GM vs NPC speakers and falls back to initials chips", () => {
    const lines: NarrationLine[] = [
      { turn_number: 1, speaker: "GM", portrait_id: null, text: "Once…" },
      { turn_number: 1, speaker: "Marla", portrait_id: "portrait_unknown_x", text: "Aye." },
    ];
    render(<NarrationLog lines={lines} loader={loader} />);
    expect(screen.getByText("GM").className).toContain("text-amber-300");
    expect(screen.getByText("Marla").className).toContain("text-violet-300");
    // unknown portrait id → initials chip derived from the slug ("unknown_x" → U)
    expect(screen.getByText("U").className).toContain("rounded-full");
  });

  it("exposes the log to assistive tech", () => {
    const lines: NarrationLine[] = [{ turn_number: 1, speaker: "GM", portrait_id: null, text: "Hello." }];
    render(<NarrationLog lines={lines} loader={loader} />);
    const log = screen.getByRole("log");
    expect(log.getAttribute("aria-live")).toBe("polite");
    expect(log.getAttribute("aria-label")).toBe("Narration");
  });
});