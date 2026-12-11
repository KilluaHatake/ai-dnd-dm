/**
 * DirectorDrawer tests (task V6): host-only controls emit frozen-shape frames;
 * the GM secret plot renders ONLY from the host-scoped boundary fixture.
 */
import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { DirectorDrawer } from "./DirectorDrawer";
import { createHostScopedPlotFixture } from "../lib/hostScoped";
import type { GamePhase, HostOverrideAction, WorldClockPublic } from "../types/protocol";

const CLOCKS: WorldClockPublic[] = [
  { clock_id: "clk_ritual", name: "Ritual beneath the well", segments_filled: 2, segments_total: 6, is_triggered: false },
  { clock_id: "clk_suspicion", name: "Town suspicion", segments_filled: 6, segments_total: 6, is_triggered: true },
];

function renderDrawer(overrides: {
  plot?: ReturnType<typeof createHostScopedPlotFixture> | null;
  clocks?: WorldClockPublic[];
  sentNote?: string | null;
  phase?: GamePhase | null;
  turnNumber?: number;
  onStartCampaign?: (themePrompt: string) => void;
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
      phase={overrides.phase}
      turnNumber={overrides.turnNumber}
      onStartCampaign={overrides.onStartCampaign}
    />,
  );
  return { onOverride, onNote };
}

describe("DirectorDrawer — V6b start_campaign + override gating", () => {
  it("renders the start-campaign section in LOBBY and emits the frozen frame", () => {
    const onStartCampaign = vi.fn<(theme: string) => void>();
    renderDrawer({ phase: "LOBBY", turnNumber: 0, onStartCampaign });
    fireEvent.change(screen.getByTestId("theme-input"), { target: { value: "  a drowned kingdom  " } });
    fireEvent.click(screen.getByTestId("start-campaign"));
    expect(onStartCampaign).toHaveBeenCalledWith("a drowned kingdom"); // trimmed
  });

  it("empty theme prompt sends the empty string (GameScreen maps it to null)", () => {
    const onStartCampaign = vi.fn<(theme: string) => void>();
    renderDrawer({ phase: "LOBBY", onStartCampaign });
    fireEvent.click(screen.getByTestId("start-campaign"));
    expect(onStartCampaign).toHaveBeenCalledWith("");
  });

  it("hides the start section outside LOBBY (or without the handler)", () => {
    renderDrawer({ phase: "COLLECTING_ACTIONS", turnNumber: 1, onStartCampaign: vi.fn() });
    expect(screen.queryByTestId("start-campaign-section")).toBeNull();
    renderDrawer({ phase: "LOBBY" }); // no handler → no section
    expect(screen.queryByTestId("start-campaign-section")).toBeNull();
  });

  it("time machine gates on a resolved turn (receipt must exist)", () => {
    renderDrawer({ phase: "COLLECTING_ACTIONS", turnNumber: 0 });
    expect((screen.getByTestId("override-rewind") as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByTestId("override-regenerate") as HTMLButtonElement).disabled).toBe(true);
    // long rest is idle-gated, not turn-gated — still available in collection
    expect((screen.getByTestId("override-long-rest") as HTMLButtonElement).disabled).toBe(false);

    renderDrawer({ phase: "COLLECTING_ACTIONS", turnNumber: 1 });
    // re-render: query fresh
    const buttons = screen.getAllByTestId("override-rewind");
    expect((buttons[buttons.length - 1] as HTMLButtonElement).disabled).toBe(false);
  });

  it("long rest gates on the idle phases only", () => {
    renderDrawer({ phase: "ROLLING_DICE", turnNumber: 2 });
    const buttons = screen.getAllByTestId("override-long-rest");
    expect((buttons[buttons.length - 1] as HTMLButtonElement).disabled).toBe(true);
    expect(buttons[buttons.length - 1].getAttribute("title")).toMatch(/idle/i);
  });

  it("undefined phase/turn (mock renders) keep every override live", () => {
    renderDrawer({});
    for (const id of ["override-rewind", "override-regenerate", "override-long-rest"]) {
      expect((screen.getByTestId(id) as HTMLButtonElement).disabled).toBe(false);
    }
  });
});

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
