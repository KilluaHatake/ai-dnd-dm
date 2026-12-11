/** PlayerScreen — /play/:code (plan §11 player view; V4 foundation). */
import { GameScreen } from "./GameScreen";

export interface PlayerScreenProps {
  roomCode: string;
}

export function PlayerScreen({ roomCode }: PlayerScreenProps) {
  return <GameScreen role="player" roomCode={roomCode} />;
}