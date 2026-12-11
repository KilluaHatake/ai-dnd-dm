/**
 * DiceRoller tests (task V6): the dice UI is a pure mirror of the server's
 * dice_prompt — Roll emits submit_dice_roll, never client-side roll math.
 */
import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { DiceRoller } from "./DiceRoller";
import type { DiceCheck, GamePhase } from "../types/protocol";

const CHECKS: DiceCheck[] = [
  { check_id: "chk_1", character_id: "char_fighter", skill: "Perception", dc: 13, reason: "wet stone", modifier: 2 },
  { check_id: "chk_2", character_id: "char_rogue", skill: "Sleight of Hand", dc: 15, reason: "lift the cover", modifier: 5 },
];

function renderRoller(phase: GamePhase | null, readOnly = false) {
  const onRoll = vi.fn();
  render(<DiceRoller prompts={CHECKS} phase={phase} onRoll={onRoll} readOnly={readOnly} />);
  return onRoll;
}

describe("DiceRoller", () => {
  it("renders nothing when there are no pending prompts", () => {
    const { container } = render(<DiceRoller prompts={[]} phase="ROLLING_DICE" onRoll={() => {}} />);
    expect(container.innerHTML).toBe("");
  });

  it("mirrors the server prompt: skill, DC, modifier, reason per check", () => {
    renderRoller("ADJUDICATING");
    expect(screen.getByTestId("dice-prompts")).toBeTruthy();
    expect(screen.getByTestId("dice-prompt-chk_1").textContent).toContain("Perception");
    expect(screen.getByTestId("dice-prompt-chk_1").textContent).toContain("DC 13");
    expect(screen.getByTestId("dice-prompt-chk_1").textContent).toContain("+2");
    expect(screen.getByTestId("dice-prompt-chk_1").textContent).toContain("wet stone");
    expect(screen.getByTestId("dice-prompt-chk_2").textContent).toContain("Sleight of Hand");
  });

  it("keeps Roll disabled outside ROLLING_DICE and enables it inside", () => {
    const closed = render(<DiceRoller prompts={CHECKS} phase="ADJUDICATING" onRoll={() => {}} />);
    expect((closed.getByTestId("roll-button-chk_1") as HTMLButtonElement).disabled).toBe(true);
    expect(closed.getByTestId("dice-window-hint").textContent).toContain("ROLLING_DICE");
    closed.unmount();

    const open = render(<DiceRoller prompts={CHECKS} phase="ROLLING_DICE" onRoll={() => {}} />);
    expect((open.getByTestId("roll-button-chk_2") as HTMLButtonElement).disabled).toBe(false);
  });

  it("emits onRoll(check_id) on click — submission only, no roll math", () => {
    const onRoll = renderRoller("ROLLING_DICE");
    fireEvent.click(screen.getByTestId("roll-button-chk_1"));
    expect(onRoll).toHaveBeenCalledTimes(1);
    expect(onRoll).toHaveBeenCalledWith("chk_1");
    // the component renders no outcome/total text of its own
    expect(screen.queryByText(/total|outcome|natural/i)).toBeNull();
  });

  it("readOnly (host TV view) shows the prompt without Roll buttons", () => {
    renderRoller("ROLLING_DICE", true);
    expect(screen.getByTestId("dice-prompt-chk_1")).toBeTruthy();
    expect(screen.queryByTestId("roll-button-chk_1")).toBeNull();
    expect(screen.getByTestId("dice-window-hint").textContent).toContain("Players roll");
  });
});
