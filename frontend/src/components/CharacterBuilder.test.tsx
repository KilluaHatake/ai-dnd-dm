/**
 * CharacterBuilder tests (task V6b scope 3) — the frozen create_character
 * wire shape, clamping, validation, and the LOBBY-only blocked state.
 */
import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { CharacterBuilder, STAT_MAX, STAT_MIN } from "./CharacterBuilder";
import type { CreateCharacterMessage } from "../types/protocol";

function renderBuilder(onCreate = vi.fn(), playerName: string | null = "Beda", disabledReason: string | null = null) {
  render(
    <CharacterBuilder playerName={playerName} disabledReason={disabledReason} onCreate={onCreate} />,
  );
  return onCreate;
}

describe("CharacterBuilder", () => {
  it("emits the exact frozen create_character shape on submit", () => {
    const onCreate = renderBuilder();
    fireEvent.change(screen.getByTestId("char-name-input"), { target: { value: " Beda of the Ford " } });
    fireEvent.change(screen.getByTestId("char-race-select"), { target: { value: "Halfling" } });
    fireEvent.change(screen.getByTestId("char-class-select"), { target: { value: "Ranger" } });
    fireEvent.change(screen.getByTestId("stat-wis"), { target: { value: "16" } });
    fireEvent.change(screen.getByTestId("char-backstory-input"), { target: { value: " You ferried the king's last boat. " } });
    fireEvent.click(screen.getByTestId("char-create-button"));

    expect(onCreate).toHaveBeenCalledTimes(1);
    const msg = onCreate.mock.calls[0][0] as CreateCharacterMessage;
    expect(msg).toEqual({
      type: "create_character",
      name: "Beda of the Ford", // trimmed
      race: "Halfling",
      char_class: "Ranger",
      stats: { str: 10, dex: 10, con: 10, int: 10, wis: 16, cha: 10 },
      backstory: "You ferried the king's last boat.",
      sprite_id: null, // server defaults: hero_knight
      portrait_id: null, // server defaults: portrait_fighter
    });
  });

  it("clamps ability scores into the 3–20 range", () => {
    const onCreate = renderBuilder();
    fireEvent.change(screen.getByTestId("stat-str"), { target: { value: "99" } });
    fireEvent.change(screen.getByTestId("stat-dex"), { target: { value: "0" } });
    fireEvent.change(screen.getByTestId("char-name-input"), { target: { value: "X" } });
    fireEvent.click(screen.getByTestId("char-create-button"));
    const stats = (onCreate.mock.calls[0][0] as CreateCharacterMessage).stats;
    expect(stats.str).toBe(STAT_MAX);
    expect(stats.dex).toBe(STAT_MIN);
  });

  it("refuses an empty character name without emitting", () => {
    const onCreate = renderBuilder();
    fireEvent.click(screen.getByTestId("char-create-button"));
    expect(onCreate).not.toHaveBeenCalled();
    expect(screen.getByTestId("char-builder-error").textContent).toMatch(/Name your character/i);
  });

  it("shows the join name as the ticket binding", () => {
    renderBuilder(vi.fn(), "Corvin");
    expect(screen.getByText(/Joining as/).textContent).toContain("Corvin");
  });

  it("blocked state: explains the LOBBY-only gap instead of offering a dead form", () => {
    renderBuilder(vi.fn(), "Beda", "The campaign has already left the LOBBY…");
    expect(screen.getByTestId("character-builder-blocked")).toBeTruthy();
    expect(screen.queryByTestId("char-create-button")).toBeNull();
    expect(screen.getByTestId("character-builder-blocked").textContent).toMatch(/LOBBY/);
  });

  it("all touch targets are ≥44px tall", () => {
    renderBuilder();
    // h-11 = 2.75rem = 44px on every control (name, selects, stats, submit)
    const controls = [
      screen.getByTestId("char-name-input"),
      screen.getByTestId("char-race-select"),
      screen.getByTestId("char-class-select"),
      screen.getByTestId("stat-str"),
      screen.getByTestId("char-create-button"),
    ];
    for (const control of controls) {
      expect(control.className).toMatch(/h-11/);
    }
  });
});
