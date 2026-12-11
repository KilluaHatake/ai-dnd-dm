# LAN Test Runbook — serve-and-play on your phones (V8 / M8-lite)

One command serves the **built** game — app shell + REST + WebSocket from a
**single origin** on `0.0.0.0`. Phones on the same Wi-Fi need no proxy, no
CORS, no dev mode:

```
scripts/serve_game.sh
```

It prints the LAN URL (e.g. `http://192.168.1.111:8000`), builds the frontend
first, and runs everything in ONE process (Ctrl-C stops it cleanly; game state
lives in `data/campaigns.db`).

> **Gate status:** the v1 gate is covered by the automated 2-client proof
> (`cd frontend && npx playwright test --config playwright.served.config.ts` —
> create → worldgen → join → character → turn-1 MOVE → dice → resolution →
> rewind → resync, against the served origin incl. a LAN-bind check). The
> **physical 2-phone run below is the user's pending step.** Live-LLM mode is
> V9's proof; the gate runs FakeLLM (deterministic, <1s worldgen).

## 1. Start the server

```bash
scripts/serve_game.sh                      # build + serve http://0.0.0.0:8000, live LLM (strata)
LLM_MODE=fake scripts/serve_game.sh        # deterministic offline demo (no strata needed)
PORT=8010 scripts/serve_game.sh            # custom port
SKIP_BUILD=1 scripts/serve_game.sh         # reuse the existing frontend/dist
SERVE_TLS=1 scripts/serve_game.sh          # HTTPS — see "TLS decision" below
```

Knobs: `HOST` (0.0.0.0), `PORT` (8000), `DATA_DIR` (./data), `LLM_MODE`
(live|fake), `SERVE_TLS` (0|1), `SKIP_BUILD` (0|1).

**Live mode needs strata up** (`http://localhost:9999/slots` answers). If it
is down, the server still boots but `start_campaign` cannot run worldgen —
use `LLM_MODE=fake` for a no-LLM flow demo.

## 2. Host (phone or laptop A)

1. Open `http://<lan-ip>:8000` → **Start a new campaign** → title → *Create*.
2. You land on `/host/XXXXXX` — **that URL is shareable** (deep links work on
   the served origin); the 6-character room code is shown on screen.
3. Players join with the code (or open the shared link).
4. **Host director ▸** → *Start campaign* (optional theme prompt) →
   `WORLD_GEN` indicator → opening narration streams → the first action
   window opens (**Turn 0**).
5. Each turn: players lock in actions → (host can *Force end input*) →
   adjudication → dice prompts (players roll) → resolution narration →
   next window.
6. **Time machine:** Host director drawer → *Rewind last turn* restores the
   exact pre-turn state (HP/positions/clocks/quests); players resync
   automatically. The drawer also carries the **director note** — a private
   OOC nudge fed into the next adjudication, never broadcast.

## 3. Player (phone B)

1. Open `http://<lan-ip>:8000` → your name → room code (case-insensitive) →
   *Join session*.
2. Character builder: name, race, class, stats (3–20) → *Create*.
3. Wait for the host to start. When the window opens: type an action, or tap
   a grid tile — **amber tiles are movable this turn** (move highlights work
   from turn 1; pre-V8 they only appeared after the first resolution) →
   Move / Interact / Attack → *Lock in*.
4. When your check is called, a dice prompt appears → tap to roll (d20,
   server-side `secrets.SystemRandom` — never client-trusted).
5. Resolution narration streams into the log; the next window opens.
6. Connection dropped? Just refresh — the session + rotated token persist and
   the app resyncs from the server snapshot.

## 4. Physical 2-phone run (user's pending step)

1. `scripts/serve_game.sh` on the game box; note the printed LAN URL.
2. Both phones on the **same Wi-Fi** as the box; open the URL.
3. Run the host + player flows above and verify the M8 gate beats:
   join · move (turn-1 highlights + action sheet) · d20 roll · rewind ·
   OOC director note · narration subtitles (the text log).
4. Done — report back; V9 upgrades the same server to the live slot-aware
   orchestrator proof.

## TLS decision (v1)

**The v1 serve defaults to HTTP.** v1 uses no secure-context features (no
mic, no geolocation, no PWA service worker), and the mkcert CA is not
installed system-wide here (`mkcert -install` needs sudo) — an untrusted CA
means warning screens on every phone. Certs are nevertheless generated and
ready:

```bash
scripts/setup_certs.sh    # mkcert (openssl self-signed fallback if absent)
                          # SAN = localhost + 127.0.0.1 + ::1 + current LAN IPs
```

Opt-in HTTPS path (needed for phase-2 PWA/voice):

1. `scripts/setup_certs.sh` → writes `certs/lan-cert.pem` + `certs/lan-key.pem`
   (gitignored; rerun after DHCP changes — the LAN IP is in the SAN).
2. Install the CA root `~/.local/share/mkcert/rootCA.pem` on each client
   device (iOS: profile install + *Settings → General → About → Certificate
   Trust Settings*; Android: install as CA cert).
3. `SERVE_TLS=1 scripts/serve_game.sh` → `https://<lan-ip>:8000`
   (WS auto-upgrades to `wss://` — the page scheme drives it).

## Troubleshooting

| Symptom | Fix |
|---|---|
| Phone can't reach the server | Same Wi-Fi? Router **AP/client isolation** off? `ss -ltn \| grep 8000` shows `0.0.0.0:8000`? |
| Firewall blocks phones | `sudo ufw allow from 192.168.1.0/24 to any port 8000 proto tcp` (adjust subnet) or `sudo ufw allow 8000/tcp` |
| Port already in use | `PORT=8010 scripts/serve_game.sh` |
| LAN IP changed (DHCP) | Use the URL the script prints; with TLS rerun `setup_certs.sh` (SAN) |
| `start_campaign` stuck in WORLD_GEN (live mode) | Strata down/busy — check `http://localhost:9999/slots`; v1 has no frozen error channel, so restart the server + create a fresh campaign; or use `LLM_MODE=fake` |
| Cert warning (TLS mode) | Install `rootCA.pem` on the device (see above), or accept the exception for LAN-only use |
| UI looks stale after frontend changes | The script rebuilds on every start (`SKIP_BUILD=1` reuses `dist/`) |
| Want a fresh campaign | Stop the server, `rm data/campaigns.db*` — **keep `data/content.db`** (SRD/oracles/lore) |
| Backend venv missing | `cd backend && uv venv --python 3.12 && uv pip install -e .` |

## Known gaps → V9

- **Live-LLM proof** — this gate runs FakeLLM; V9 proves the slot-aware
  orchestrator against the live strata on this same server.
- **Parallel-2 soak** (REVIEW §4bis D6) must pass before real multi-player
  load; v1 runs serialized on the single dev-profile slot.
- **Late joiners**: a player who connects *after* worldgen (mid first window)
  misses the opening `grid_update` — the frozen `state_snapshot` carries no
  reachable tiles, so their move highlights appear at the next resolution.
  V9 candidate: hub re-emits a personalized `grid_update` after auth-snapshot,
  or the client derives reachability locally from the grid.