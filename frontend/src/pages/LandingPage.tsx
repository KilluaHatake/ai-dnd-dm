/**
 * LandingPage — create a campaign or join by room code (plan §11 entry).
 *
 * V4 behavior: navigation only. "Create" generates a local room code and
 * routes to /host/:code (real campaign creation wires to the backend REST/WS
 * in V7); "Join" routes to /play/:code. A demo button jumps straight into
 * mock-feed mode (?mock=1) so the UI can be exercised without a backend.
 * The mock flag is preserved across navigation when already enabled.
 */
import { useState, type FormEvent } from "react";
import { isMockFeedEnabled } from "../hooks/mockFeed";
import { generateRoomCode, normalizeRoomCode } from "../lib/roomCode";
import { navigate } from "../router";

function withMockFlag(to: string): string {
  if (!isMockFeedEnabled()) return to;
  return to.includes("?") ? `${to}&mock=1` : `${to}?mock=1`;
}

export function LandingPage() {
  const [title, setTitle] = useState("");
  const [joinCode, setJoinCode] = useState("");
  const [error, setError] = useState<string | null>(null);

  const onCreate = (event: FormEvent) => {
    event.preventDefault();
    const trimmed = title.trim();
    if (!trimmed) {
      setError("Give your campaign a name first.");
      return;
    }
    setError(null);
    navigate(withMockFlag(`/host/${generateRoomCode()}?title=${encodeURIComponent(trimmed)}`));
  };

  const onJoin = (event: FormEvent) => {
    event.preventDefault();
    const code = normalizeRoomCode(joinCode);
    if (code.length < 4) {
      setError("Room codes are 4–8 letters and digits.");
      return;
    }
    setError(null);
    navigate(withMockFlag(`/play/${code}`));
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
            className="h-11 w-full rounded bg-amber-500 text-sm font-bold text-zinc-950 hover:bg-amber-400 focus:outline-none focus:ring-2 focus:ring-amber-300"
          >
            Create campaign
          </button>
          <p className="text-[11px] text-zinc-500">
            You'll get a room code to share. Campaign creation goes live with the backend (V7).
          </p>
        </form>

        <form onSubmit={onJoin} className="space-y-2 rounded-lg border border-zinc-800 bg-zinc-900/60 p-4" noValidate>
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
            className="h-11 w-full rounded border border-amber-500/60 bg-zinc-950 text-sm font-bold text-amber-300 hover:bg-amber-500/10 focus:outline-none focus:ring-2 focus:ring-amber-300"
          >
            Join session
          </button>
        </form>

        {error && (
          <p role="alert" className="rounded border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-300">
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