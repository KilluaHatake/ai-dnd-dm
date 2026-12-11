/** router.ts — pushState navigation, subscriber updates, popstate support. */
import { describe, it, expect, beforeEach } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { navigate, useRoute } from "./router";

beforeEach(() => window.history.replaceState({}, "", "/"));

describe("router", () => {
  it("reads path + search from the current location", () => {
    window.history.replaceState({}, "", "/play/AB12?mock=1");
    const { result } = renderHook(() => useRoute());
    expect(result.current.path).toBe("/play/AB12");
    expect(result.current.search.get("mock")).toBe("1");
  });

  it("navigate() pushes state and notifies subscribers", () => {
    const { result } = renderHook(() => useRoute());
    act(() => {
      navigate("/host/XY45");
    });
    expect(result.current.path).toBe("/host/XY45");
    expect(window.location.pathname).toBe("/host/XY45");
  });

  it("reacts to popstate (browser back)", async () => {
    const { result } = renderHook(() => useRoute());
    act(() => {
      navigate("/play/Z9");
    });
    await act(async () => {
      window.history.back();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(result.current.path).toBe("/");
  });
});