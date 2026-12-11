/**
 * Minimal History-API router (no dependency): `/`, `/host/:code`, `/play/:code`.
 * `navigate()` pushes state and broadcasts ROUTE_CHANGE_EVENT so `useRoute`
 * subscribers re-render (popstate covers browser back/forward).
 */
import { useEffect, useState } from "react";

export const ROUTE_CHANGE_EVENT = "app:route-change";

export interface RouteLocation {
  path: string;
  search: URLSearchParams;
}

export function readLocation(): RouteLocation {
  if (typeof window === "undefined") {
    return { path: "/", search: new URLSearchParams() };
  }
  return { path: window.location.pathname, search: new URLSearchParams(window.location.search) };
}

/** SPA navigation that keeps `useRoute` subscribers in sync. */
export function navigate(to: string): void {
  if (typeof window === "undefined") return;
  window.history.pushState({}, "", to);
  window.dispatchEvent(new Event(ROUTE_CHANGE_EVENT));
}

export function useRoute(): RouteLocation {
  const [route, setRoute] = useState<RouteLocation>(readLocation);
  useEffect(() => {
    const update = () => setRoute(readLocation());
    window.addEventListener("popstate", update);
    window.addEventListener(ROUTE_CHANGE_EVENT, update);
    return () => {
      window.removeEventListener("popstate", update);
      window.removeEventListener(ROUTE_CHANGE_EVENT, update);
    };
  }, []);
  return route;
}