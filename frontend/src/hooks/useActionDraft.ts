/**
 * useActionDraft — the player's collected turn actions (task V6).
 *
 * The draft accumulates everything a `confirm_action` can carry (move target,
 * interact/attack target, quick action, freeform text, whisper flag) and is
 * submitted by LockInTurnButton as ONE frozen-shape ConfirmActionMessage.
 * Pure client state — nothing goes on the wire until lock-in.
 */
import { useCallback, useMemo, useState } from "react";
import type { ConfirmActionMessage, Point } from "../types/protocol";

export interface ActionDraft {
  moveTo: Point | null;
  /** "interactable" | "entity" (free string per the frozen contract). */
  targetKind: string | null;
  targetId: string | null;
  /** UI-only label for the target — NOT part of the wire contract. */
  targetLabel: string | null;
  quickAction: string | null;
  text: string;
  isWhisper: boolean;
}

export const EMPTY_DRAFT: ActionDraft = {
  moveTo: null,
  targetKind: null,
  targetId: null,
  targetLabel: null,
  quickAction: null,
  text: "",
  isWhisper: false,
};

/** Build the exact frozen ConfirmActionMessage for a draft (all keys present). */
export function buildConfirmAction(draft: ActionDraft): ConfirmActionMessage {
  return {
    type: "confirm_action",
    move_to: draft.moveTo,
    target_kind: draft.targetKind,
    target_id: draft.targetId,
    quick_action: draft.quickAction,
    text: draft.text,
    is_whisper: draft.isWhisper,
  };
}

export function useActionDraft() {
  const [draft, setDraft] = useState<ActionDraft>(EMPTY_DRAFT);

  const setMove = useCallback((point: Point | null) => {
    setDraft((d) => ({ ...d, moveTo: point }));
  }, []);

  const setTarget = useCallback((kind: string | null, id: string | null, label: string | null) => {
    setDraft((d) => ({ ...d, targetKind: kind, targetId: id, targetLabel: label }));
  }, []);

  const setQuickAction = useCallback((id: string | null) => {
    setDraft((d) => ({ ...d, quickAction: id }));
  }, []);

  const setText = useCallback((text: string) => {
    setDraft((d) => ({ ...d, text }));
  }, []);

  const setWhisper = useCallback((isWhisper: boolean) => {
    setDraft((d) => ({ ...d, isWhisper }));
  }, []);

  const clear = useCallback(() => setDraft(EMPTY_DRAFT), []);

  const hasContent = useMemo(
    () => Boolean(draft.moveTo || draft.targetId || draft.quickAction || draft.text.trim()),
    [draft],
  );

  const toMessage = useCallback((): ConfirmActionMessage => buildConfirmAction(draft), [draft]);

  return { draft, setMove, setTarget, setQuickAction, setText, setWhisper, clear, hasContent, toMessage };
}

export type ActionDraftApi = ReturnType<typeof useActionDraft>;
