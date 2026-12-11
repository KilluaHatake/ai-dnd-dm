/**
 * LandingPage — create a campaign or join by room code (plan §11 entry).
 *
 * V6b behavior (task scope 1):
 *  - REAL mode: "Create" calls POST /api/campaigns (lib/api.ts) and stores the
 *    one-shot host token in the per-tab session (lib/session.ts) before
 *    routing to /host/:code; "Join" calls POST /api/campaigns/{code}/join
 *    (OQ2 ticket → player token, also session-stored) and routes to
 *    /play/:code. REST failures surface as a role="alert" error (toast), never
 *    a silent navigation.
 *  - MOCK mode (?mock=1 / VITE_MOCK_FEED): unchanged V4 behavior — a local
 *    room code + the scripted mock feed, no backend required. The demo button
 *    keeps jumping straight into mock mode.
 *  - The mock flag is preserved across navigation when already enabled.
 *
 * SAFETY: all server-provided text renders as text nodes only (no HTML).
 */
import { useState, type FormEvent } from "react";
import { ApiError, createCampaign, joinCampaign } from "../lib/api";
import { saveHostSession, savePlayerSession } from "../lib/session";
import { isMockFeedEnabled } from "../hooks/mockFeed";
import { generateRoomCode, normalizeRoomCode } from "../lib/roomCode";
import { navigate } from "../router";

function withMockFlag(to: string): string {
  if (!isMockFeedEnabled()) return to;
  return to.includes("?") ? `${to}&mock=1` : `${to}?mock=1`;
}

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback;
}

export function LandingPage() {
  const [title, setTitle] = useState("");
  const [playerName, setPlayerName] = useState("");
  const [joinCode, setJoinCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<"create" | "join" | null>(null);
  const mock = isMockFeedEnabled();

  const onCreate = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = title.trim();
    if (!trimmed) {
      setError("Give your campaign a name first.");
      return;
    }
    if (mock) {
      // Mock/demo path: local code, scripted feed, no backend (unchanged).
      setError(null);
      navigate(withMockFlag(`/host/${generateRoomCode()}?title=${encodeURIComponent(trimmed)}`));
      return;
    }
    setBusy("create");
    setError(null);
    try {
      const res = await createCampaign(trimmed);
      // The host token is shown once by the server — persist it for THIS tab
      // before navigating (the host screen authenticates the WS with it).
      saveHostSession({ roomCode: res.room_code, hostToken: res.host_token, title: trimmed });
      navigate(`/host/${res.room_code}?title=${encodeURIComponent(trimmed)}`);
    } catch (err) {
      setError(errorMessage(err, "Something went wrong creating the campaign."));
    } finally {
      setBusy(null);
    }
  };

  const onJoin = async (event: FormEvent) => {
    event.preventDefault();
    const code = normalizeRoomCode(joinCode);
    if (code.length < 4) {
      setError("Room codes are 4–8 letters and digits.");
      return;
    }
    const name = playerName.trim();
    if (!mock && !name) {
      setError("Tell the GM your name so the party knows who you are.");
      return;
    }
    if (mock) {
      setError(null);
      navigate(withMockFlag(`/play/${code}`));
      return;
    }
    setBusy("join");
    setError(null);
    try {
      const res = await joinCampaign(code, name);
      // OQ2 ticket → player token; the player screen authenticates with it
      // and the hub rotates it on character binding (rotation persisted too).
      savePlayerSession({
        roomCode: res.room_code,
        playerName: res.player_name,
        playerToken: res.player_token,
      });
      navigate(`/play/${res.room_code}`);
    } catch (err) {
      setError(errorMessage(err, "Something went wrong joining the session."));
    } finally {
      setBusy(null);
    }
  };

  const onDemo = () => {
    navigate("/play/DEMO01?mock=1");
  };

  return (
    <main className="flex min-h-dvh items-center justify-center bg-zinc-950 px-4 py-8 text-zinc-100">
      <div className="w-full max-w-sm space-y-6">
        <header className="text-center">
          <h1 className="text-3xl font-bold tracking-tight text-amber-300">AI D&amp;D DM</h1>
          <p className="mt-1 text-sm text-zinc-400">
            A text-first tabletop session with an AI Dungeon Master.
          </p>
        </header>

        <form onSubmit={onCreate} className="space-y-2 rounded-lg border border-zinc-800 bg-zinc-900/60 p-4" noValidate>
          <label htmlFor="campaign-title" className="block text-sm font-semibold">
            Start a new campaign
          </label>
          <input
            id="campaign-title"
            name="campaign-title"
            type="text"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="Campaign name, e.g. The Sunken Bell"
            autoComplete="off"
            className="h-11 w-full rounded border border-zinc-700 bg-zinc-950 px-3 text-sm placeholder:text-zinc-600 focus:border-amber-400 focus:outline-none"
          />
          <button
            type="submit"
            disabled={busy !== null}
            aria-busy={busy === "create"}
            className="flex h-11 w-full items-center justify-center gap-2 rounded bg-amber-500 text-sm font-bold text-zinc-950 hover:bg-amber-400 focus:outline-none focus:ring-2 focus:ring-amber-300 disabled:cursor-wait disabled:opacity-60"
          >
            {busy === "create" && (
              <span
                aria-hidden
                data-testid="create-spinner"
                className="h-4 w-4 animate-spin rounded-full border-2 border-zinc-950/30 border-t-zinc-950"
              />
            )}
            Create campaign
          </button>
          <p className="text-[11px] text-zinc-500">
            {mock
              ? "Mock mode: a local room code and the scripted demo feed — no backend needed."
              : "You'll get a room code to share. Keep this tab open — it holds your host session."}
          </p>
        </form>

        <form onSubmit={onJoin} className="space-y-2 rounded-lg border border-zinc-800 bg-zinc-900/60 p-4" noValidate>
          <label htmlFor="join-name" className="block text-sm font-semibold">
            Your name
          </label>
          <input
            id="join-name"
            name="join-name"
            type="text"
            value={playerName}
            onChange={(e) => setPlayerName(e.target.value)}
            placeholder="e.g. Beda of the Ford"
            autoComplete="name"
            className="h-11 w-full rounded border border-zinc-700 bg-zinc-950 px-3 text-sm placeholder:text-zinc-600 focus:border-amber-400 focus:outline-none"
          />
          <label htmlFor="join-code" className="block text-sm font-semibold">
            Join with a room code
          </label>
          <input
            id="join-code"
            name="join-code"
            type="text"
            value={joinCode}
            onChange={(e) => setJoinCode(e.target.value)}
            placeholder="e.g. K7M2QD"
            autoComplete="off"
            autoCapitalize="characters"
            spellCheck={false}
            className="h-11 w-full rounded border border-zinc-700 bg-zinc-950 px-3 font-mono text-sm uppercase placeholder:font-sans placeholder:normal-case placeholder:text-zinc-600 focus:border-amber-400 focus:outline-none"
          />
          <button
            type="submit"
            disabled={busy !== null}
            aria-busy={busy === "join"}
            className="flex h-11 w-full items-center justify-center gap-2 rounded border border-amber-500/60 bg-zinc-950 text-sm font-bold text-amber-300 hover:bg-amber-500/10 focus:outline-none focus:ring-2 focus:ring-amber-300 disabled:cursor-wait disabled:opacity-60"
          >
            {busy === "join" && (
              <span
                aria-hidden
                data-testid="join-spinner"
                className="h-4 w-4 animate-spin rounded-full border-2 border-amber-300/30 border-t-amber-300"
              />
            )}
            Join session
          </button>
          <p className="text-[11px] text-zinc-500">
            {mock
              ? "Mock mode: any code works — the scripted feed drives the session."
              : "Ask the GM for the room code. Your name joins the join ticket (OQ2)."}
          </p>
        </form>

        {error && (
          <p role="alert" data-testid="landing-error" className="rounded border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-300">
            {error}
          </p>
        )}

        <button
          type="button"
          onClick={onDemo}
          className="h-11 w-full rounded border border-dashed border-zinc-700 text-sm text-zinc-400 hover:border-amber-400/50 hover:text-amber-300 focus:outline-none focus:ring-2 focus:ring-amber-300"
        >
          Watch the demo (mock feed, no backend)
        </button>

        <p className="text-center text-[11px] text-zinc-600">
          v1 is text-only and mobile-first. Art placeholders ship with the app.
        </p>
      </div>
    </main>
  );
}
