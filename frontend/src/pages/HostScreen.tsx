/** HostScreen — /host/:code (plan §11 Host/TV view; V4 foundation). */
import { GameScreen } from "./GameScreen";

export interface HostScreenProps {
  roomCode: string;
}

export function HostScreen({ roomCode }: HostScreenProps) {
  return <GameScreen role="host" roomCode={roomCode} />;
}