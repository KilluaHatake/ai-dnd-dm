/**
 * DirectorDrawer tests (task V6): host-only controls emit frozen-shape frames;
 * the GM secret plot renders ONLY from the host-scoped boundary fixture.
 */
import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { DirectorDrawer } from "./DirectorDrawer";
import { createHostScopedPlotFixture } from "../lib/hostScoped";
import type { HostOverrideAction, WorldClockPublic } from "../types/protocol";

const CLOCKS: WorldClockPublic[] = [
  { clock_id: "clk_ritual", name: "Ritual beneath the well", segments_filled: 2, segments_total: 6, is_triggered: false },
  { clock_id: "clk_suspicion", name: "Town suspicion", segments_filled: 6, segments_total: 6, is_triggered: true },
];

function renderDrawer(overrides: {
  plot?: ReturnType<typeof createHostScopedPlotFixture> | null;
  clocks?: WorldClockPublic[];
  sentNote?: string | null;
} = {}) {
  const onOverride = vi.fn<(action: HostOverrideAction) => void>();
  const onNote = vi.fn<(note: string) => void>();
  render(
    <DirectorDrawer
      onOverride={onOverride}
      onNote={onNote}
      plot={overrides.plot === undefined ? createHostScopedPlotFixture("DEMO01") : overrides.plot}
      clocks={overrides.clocks ?? CLOCKS}
      sentNote={overrides.sentNote ?? null}
    />,
  );
  return { onOverride, onNote };
}

describe("DirectorDrawer", () => {
  it("keeps the drawer shell (V4 contract: testid + summary label)", () => {
    renderDrawer();
    expect(screen.getByTestId("director-drawer")).toBeTruthy();
    expect(screen.getByText("Host director ▸")).toBeTruthy();
  });

  it("emits each director override in the frozen HostOverrideAction shape", () => {
    const { onOverride } = renderDrawer();
    fireEvent.click(screen.getByTestId("override-rewind"));
    fireEvent.click(screen.getByTestId("override-regenerate"));
    fireEvent.click(screen.getByTestId("override-long-rest"));
    expect(onOverride.mock.calls.map(([action]) => action)).toEqual([
      "rewind_last_turn",
      "regenerate_last_turn",
      "trigger_long_rest",
    ]);
  });

  it("OOC note: Send emits the note and clears the input; empty input is rejected", () => {
    const { onNote } = renderDrawer();
    const send = screen.getByTestId("note-send") as HTMLButtonElement;
    expect(send.disabled).toBe(true); // empty → no frame

    const input = screen.getByTestId("note-input") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "  Watch the third knock.  " } });
    expect((screen.getByTestId("note-send") as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByTestId("note-send"));
    expect(onNote).toHaveBeenCalledWith("Watch the third knock."); // trimmed
    expect(input.value).toBe("");
    expect(onNote).toHaveBeenCalledTimes(1);
  });

  it("shows the local echo chip for the last sent note", () => {
    renderDrawer({ sentNote: "Watch the third knock." });
    expect(screen.getByTestId("note-sent").textContent).toContain("Watch the third knock.");
  });

  it("renders the GM secret plot from the host-scoped fixture with its source badge", () => {
    renderDrawer();
    const panel = screen.getByTestId("gm-secret-plot");
    expect(panel.textContent).toContain("GM secret plot");
    expect(panel.textContent).toContain("fixture"); // provenance badge
    expect(panel.textContent).toContain("Sunken Bell");
    expect(screen.queryByTestId("gm-secret-plot-pending")).toBeNull();
  });

  it("without a host-scoped channel shows the V8 placeholder, never a fake plot", () => {
    renderDrawer({ plot: null });
    expect(screen.queryByTestId("gm-secret-plot")).toBeNull();
    expect(screen.getByTestId("gm-secret-plot-pending").textContent).toContain("V8");
  });

  it("renders the clock readout with segment counts and TRIGGERED state", () => {
    renderDrawer();
    const clocks = screen.getByTestId("director-clocks");
    expect(clocks.textContent).toContain("Ritual beneath the well");
    expect(clocks.textContent).toContain("2/6");
    expect(clocks.textContent).toContain("TRIGGERED");
  });

  it("keeps director touch targets at ≥44px", () => {
    renderDrawer();
    for (const testId of ["override-rewind", "override-regenerate", "override-long-rest", "note-send"]) {
      const el = screen.getByTestId(testId) as HTMLElement;
      expect(el.style.minHeight).toBe("44px");
    }
  });
});
