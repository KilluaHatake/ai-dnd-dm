/**
 * LandingPage tests — create/join navigation + validation + mock-flag carry
 * (task V4 smoke requirements at unit level; full flow also in Playwright).
 */
import { describe, it, expect, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { LandingPage } from "./LandingPage";

function setUrl(url: string): void {
  window.history.replaceState({}, "", url);
}

beforeEach(() => setUrl("/"));

describe("LandingPage", () => {
  it("renders the create / join / demo controls", () => {
    render(<LandingPage />);
    expect(screen.getByRole("heading", { name: /AI D&D DM/i })).toBeTruthy();
    expect(screen.getByLabelText(/Start a new campaign/i)).toBeTruthy();
    expect(screen.getByLabelText(/Join with a room code/i)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Create campaign/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Join session/i })).toBeTruthy();
    expect(screen.getByRole("button", { name: /Watch the demo/i })).toBeTruthy();
  });

  it("rejects an empty campaign name without navigating", () => {
    render(<LandingPage />);
    fireEvent.click(screen.getByRole("button", { name: /Create campaign/i }));
    expect(screen.getByRole("alert").textContent).toMatch(/name first/i);
    expect(window.location.pathname).toBe("/");
  });

  it("create navigates to /host/<6-char unambiguous code> with the title", () => {
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Start a new campaign/i), {
      target: { value: "The Sunken Bell" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Create campaign/i }));
    // alphabet excludes 0/O/1/I
    expect(window.location.pathname).toMatch(/^\/host\/[A-HJ-NP-Z2-9]{6}$/);
    expect(new URLSearchParams(window.location.search).get("title")).toBe("The Sunken Bell");
  });

  it("join normalizes the code (uppercase, strip separators) and navigates", () => {
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Join with a room code/i), { target: { value: " ab-12! " } });
    fireEvent.click(screen.getByRole("button", { name: /Join session/i }));
    expect(window.location.pathname).toBe("/play/AB12");
  });

  it("join validates short codes", () => {
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Join with a room code/i), { target: { value: "ab" } });
    fireEvent.click(screen.getByRole("button", { name: /Join session/i }));
    expect(screen.getByRole("alert").textContent).toMatch(/4–8/);
    expect(window.location.pathname).toBe("/");
  });

  it("preserves ?mock=1 across navigation (demo mode sticks)", () => {
    setUrl("/?mock=1");
    render(<LandingPage />);
    fireEvent.change(screen.getByLabelText(/Join with a room code/i), { target: { value: "k7m2qd" } });
    fireEvent.click(screen.getByRole("button", { name: /Join session/i }));
    expect(window.location.pathname).toBe("/play/K7M2QD");
    expect(new URLSearchParams(window.location.search).get("mock")).toBe("1");
  });

  it("demo button enters mock-feed mode directly", () => {
    render(<LandingPage />);
    fireEvent.click(screen.getByRole("button", { name: /Watch the demo/i }));
    expect(window.location.pathname).toBe("/play/DEMO01");
    expect(window.location.search).toBe("?mock=1");
  });
});