/**
 * Host-scoped data channel (task V6) — the client-side mirror of the server's
 * R3 exclusion (decision D7).
 *
 * The FROZEN WS contract deliberately carries NO GM secret-plot field on any
 * player-safe message: `StateSnapshotMessage` is `extra="forbid"` and never
 * includes `gm_secret_plot` / `pending_director_note` (backend/app/ws/
 * snapshot.py whitelist builder proves non-leakage). Anything the host's
 * "GM secret plot" panel renders must therefore come from a HOST-SCOPED
 * source that player-side code never imports — this module is that boundary.
 *
 * V6 status: no wire channel exists yet (contract frozen; additive changes
 * only via the re-freeze pipeline). The host screen seeds this store from a
 * local fixture in mock mode. V8 integration must wire a real
 * host-authenticated channel (REST endpoint or a host-only WS message) and
 * must keep it out of `useGameSocket`'s player-safe `GameState`.
 */

export interface HostScopedPlot {
  /** The GM's hidden plot summary — host eyes only. */
  summary: string;
  /** Provenance: local fixture (mock mode) vs backend channel (V8+). */
  source: "fixture" | "backend";
}

/** Mock-mode fixture standing in for the future host-scoped channel. */
export function createHostScopedPlotFixture(roomCode: string): HostScopedPlot {
  return {
    summary:
      `GM secret plot (${roomCode}): the "Sunken Bell" is a lock, not a treasure. ` +
      "Marla's hammer forged the bells that seal the thing beneath Brackwater, and every " +
      "knock from the cellar is it testing the wards. If the party lifts the well cover " +
      "without the bell-key, the seal breaks on the third knock.",
    source: "fixture",
  };
}
