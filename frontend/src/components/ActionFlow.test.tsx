/**
 * ActionInputBar + LockInTurnButton + useActionDraft tests (task V6):
 * the player's turn-draft collector and its single confirm_action submission.
 */
import { describe, it, expect, vi } from "vitest";
import { act, fireEvent, render, renderHook, screen } from "@testing-library/react";
import { ActionInputBar, QUICK_ACTIONS } from "./ActionInputBar";
import { LockInTurnButton, draftSummary } from "./LockInTurnButton";
import { buildConfirmAction, EMPTY_DRAFT, useActionDraft, type ActionDraft } from "../hooks/useActionDraft";
import type { GamePhase } from "../types/protocol";

// ---------------------------------------------------------------------------
// ActionInputBar
// ---------------------------------------------------------------------------

function renderBar(overrides: {
  phase?: GamePhase | null;
  text?: string;
  quickAction?: string | null;
  isWhisper?: boolean;
} = {}) {
  const props = {
    text: overrides.text ?? "",
    quickAction: overrides.quickAction ?? null,
    isWhisper: overrides.isWhisper ?? false,
    phase: overrides.phase ?? ("COLLECTING_ACTIONS" as GamePhase),
    onTextChange: vi.fn<(t: string) => void>(),
    onQuickAction: vi.fn<(id: string | null) => void>(),
    onWhisperChange: vi.fn<(w: boolean) => void>(),
  };
  render(<ActionInputBar {...props} />);
  return props;
}

describe("ActionInputBar", () => {
  it("disables everything outside COLLECTING_ACTIONS with a visible hint", () => {
    renderBar({ phase: "NARRATING" });
    expect((screen.getByTestId("action-text-input") as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByTestId("whisper-toggle") as HTMLButtonElement).disabled).toBe(true);
    for (const qa of QUICK_ACTIONS) {
      expect((screen.getByTestId(`quick-${qa.id}`) as HTMLButtonElement).disabled).toBe(true);
    }
    expect(screen.getByTestId("input-closed-hint").textContent).toContain("COLLECTING_ACTIONS");
  });

  it("collects freeform text", () => {
    const bar = renderBar();
    fireEvent.change(screen.getByTestId("action-text-input"), { target: { value: "I pry the cover" } });
    expect(bar.onTextChange).toHaveBeenCalledWith("I pry the cover");
  });

  it("quick-action chips select", () => {
    const bar = renderBar();
    fireEvent.click(screen.getByTestId("quick-search_area"));
    expect(bar.onQuickAction).toHaveBeenCalledWith("search_area");
  });

  it("an already-active chip toggles OFF (null), not re-selects", () => {
    const activeBar = renderBar({ quickAction: "hide" });
    const hideChip = screen.getByTestId("quick-hide") as HTMLButtonElement;
    expect(hideChip.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(hideChip);
    expect(activeBar.onQuickAction).toHaveBeenCalledWith(null);
  });

  it("whisper switch toggles", () => {
    const bar = renderBar();
    fireEvent.click(screen.getByTestId("whisper-toggle"));
    expect(bar.onWhisperChange).toHaveBeenCalledWith(true);
  });

  it("reflects the whisper switch state", () => {
    renderBar({ isWhisper: true });
    expect(screen.getByTestId("whisper-toggle").getAttribute("aria-checked")).toBe("true");
  });
});

// ---------------------------------------------------------------------------
// LockInTurnButton + draftSummary
// ---------------------------------------------------------------------------

const MOVE_DRAFT: ActionDraft = { ...EMPTY_DRAFT, moveTo: { x: 3, y: 5 } };

function renderLockIn(overrides: {
  draft?: ActionDraft;
  phase?: GamePhase | null;
  turnNumber?: number;
  lockedInTurn?: number | null;
} = {}) {
  const onLockIn = vi.fn();
  render(
    <LockInTurnButton
      draft={overrides.draft ?? MOVE_DRAFT}
      phase={overrides.phase ?? "COLLECTING_ACTIONS"}
      turnNumber={overrides.turnNumber ?? 1}
      lockedInTurn={overrides.lockedInTurn ?? null}
      onLockIn={onLockIn}
    />,
  );
  return onLockIn;
}

describe("LockInTurnButton", () => {
  it("stays disabled outside COLLECTING_ACTIONS", () => {
    renderLockIn({ phase: "NARRATING" });
    const btn = screen.getByTestId("lock-in-button") as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(screen.getByTestId("lock-in-hint").textContent).toContain("COLLECTING_ACTIONS");
  });

  it("stays disabled when the draft is empty", () => {
    renderLockIn({ draft: EMPTY_DRAFT });
    expect((screen.getByTestId("lock-in-button") as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByTestId("lock-in-summary")).toBeNull();
  });

  it("enables with content and submits the exact frozen ConfirmActionMessage", () => {
    const draft: ActionDraft = {
      ...MOVE_DRAFT,
      targetKind: "entity",
      targetId: "ent_goblin_1",
      targetLabel: "Cellar goblin",
      quickAction: "search_area",
      text: "I listen",
      isWhisper: true,
    };
    const onLockIn = renderLockIn({ draft });
    const btn = screen.getByTestId("lock-in-button") as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
    fireEvent.click(btn);
    expect(onLockIn).toHaveBeenCalledTimes(1);
    expect(onLockIn).toHaveBeenCalledWith(buildConfirmAction(draft));
    // exact frozen shape — every key present, snake_case, nulls included
    expect(onLockIn.mock.calls[0][0]).toEqual({
      type: "confirm_action",
      move_to: { x: 3, y: 5 },
      target_kind: "entity",
      target_id: "ent_goblin_1",
      quick_action: "search_area",
      text: "I listen",
      is_whisper: true,
    });
  });

  it("locks out after lock-in for the same turn and shows the collected chips", () => {
    renderLockIn({ lockedInTurn: 1 });
    const btn = screen.getByTestId("lock-in-button");
    expect(btn.textContent).toContain("Locked in ✓");
    expect((btn as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByTestId("lock-in-hint").textContent).toContain("Waiting for the GM");
    // summary chips render what the draft carried
    expect(screen.getByTestId("lock-in-summary").textContent).toContain("Move → (3, 5)");
  });

  it("draftSummary lists move, target, quick action, text, and whisper", () => {
    const parts = draftSummary({
      ...MOVE_DRAFT,
      targetKind: "interactable",
      targetId: "int_well",
      targetLabel: "Old well",
      quickAction: "look_around",
      text: "  I peek in  ",
      isWhisper: true,
    });
    expect(parts).toContain("Move → (3, 5)");
    expect(parts).toContain("Interact: Old well");
    expect(parts).toContain("Look around");
    expect(parts).toContain('Say: "I peek in"');
    expect(parts).toContain("Whisper");
  });
});

// ---------------------------------------------------------------------------
// useActionDraft
// ---------------------------------------------------------------------------

describe("useActionDraft", () => {
  it("accumulates every draft field and reports hasContent", () => {
    const { result } = renderHook(() => useActionDraft());
    expect(result.current.hasContent).toBe(false);

    act(() => result.current.setMove({ x: 1, y: 2 }));
    expect(result.current.draft.moveTo).toEqual({ x: 1, y: 2 });
    expect(result.current.hasContent).toBe(true);

    act(() => result.current.setTarget("interactable", "int_well", "Old well"));
    expect(result.current.draft).toMatchObject({ targetKind: "interactable", targetId: "int_well", targetLabel: "Old well" });

    act(() => result.current.setQuickAction("hide"));
    act(() => result.current.setText("shh"));
    act(() => result.current.setWhisper(true));
    expect(result.current.draft).toMatchObject({ quickAction: "hide", text: "shh", isWhisper: true });

    act(() => result.current.clear());
    expect(result.current.draft).toEqual(EMPTY_DRAFT);
    expect(result.current.hasContent).toBe(false);
  });

  it("whitespace-only text does not count as content", () => {
    const { result } = renderHook(() => useActionDraft());
    act(() => result.current.setText("   "));
    expect(result.current.hasContent).toBe(false);
  });

  it("buildConfirmAction always emits the full frozen shape (nulls included)", () => {
    const msg = buildConfirmAction(EMPTY_DRAFT);
    expect(msg).toEqual({
      type: "confirm_action",
      move_to: null,
      target_kind: null,
      target_id: null,
      quick_action: null,
      text: "",
      is_whisper: false,
    });
  });

  it("toMessage mirrors buildConfirmAction for the current draft", () => {
    const { result } = renderHook(() => useActionDraft());
    act(() => result.current.setText("look up"));
    expect(result.current.toMessage()).toEqual(buildConfirmAction(result.current.draft));
  });
});
