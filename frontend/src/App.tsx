/**
 * App — route table (plan §3): "/" → LandingPage, "/host/:code" → HostScreen,
 * "/play/:code" → PlayerScreen. Minimal History-API router (src/router.ts),
 * no external routing dependency.
 */
import { navigate, useRoute } from "./router";
import { HostScreen } from "./pages/HostScreen";
import { LandingPage } from "./pages/LandingPage";
import { PlayerScreen } from "./pages/PlayerScreen";

const HOST_ROUTE = /^\/host\/([A-Za-z0-9_-]{1,12})\/?$/;
const PLAY_ROUTE = /^\/play\/([A-Za-z0-9_-]{1,12})\/?$/;

export default function App() {
  const { path } = useRoute();

  if (path === "/" || path === "") {
    return <LandingPage />;
  }

  const host = path.match(HOST_ROUTE);
  if (host) {
    return <HostScreen roomCode={host[1].toUpperCase()} />;
  }

  const play = path.match(PLAY_ROUTE);
  if (play) {
    return <PlayerScreen roomCode={play[1].toUpperCase()} />;
  }

  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-3 bg-zinc-950 p-6 text-center text-zinc-100">
      <h1 className="text-xl font-bold">Page not found</h1>
      <p className="text-sm text-zinc-400">
        No screen lives at <code className="font-mono text-amber-300">{path}</code>.
      </p>
      <button
        type="button"
        onClick={() => navigate("/")}
        className="h-11 rounded bg-amber-500 px-5 text-sm font-bold text-zinc-950 hover:bg-amber-400"
      >
        Back to landing
      </button>
    </main>
  );
}