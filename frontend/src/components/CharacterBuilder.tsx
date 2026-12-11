/**
 * CharacterBuilder — minimal player character creation (task V6b scope 3).
 *
 * The backend's ONLY character path is the frozen `create_character` C2S
 * frame (player role, LOBBY phase only — backend/app/engine/state_machine.py
 * `add_character` raises InvalidPhaseError otherwise, and the hub SWALLOWS
 * wrong-phase frames: OQ3 has no error channel). The ack is the `state_snapshot`
 * the machine emits after add_character — GameScreen detects it by matching
 * the new party member's `player_name` against this player's join name.
 *
 * Wire shape (frozen, types/protocol.ts): name, race, char_class, stats
 * (AbilityScores), backstory, sprite_id/portrait_id (null → server defaults
 * hero_knight / portrait_fighter). HP is server-computed (12 + CON mod).
 *
 * When the campaign has already left the LOBBY, creation is impossible —
 * GameScreen passes `disabledReason` and we render the gap notice instead
 * of a form that would be silently dropped (flagged for V8 in Notes).
 *
 * SAFETY: names render as text nodes only; all controls ≥44px touch targets.
 */
import { useState, type FormEvent } from "react";
import type { AbilityScores, CreateCharacterMessage } from "../types/protocol";

export const RACES = [
  "Human",
  "Elf",
  "Dwarf",
  "Halfling",
  "Dragonborn",
  "Tiefling",
  "Gnome",
  "Half-Elf",
] as const;

export const CLASSES = [
  "Fighter",
  "Wizard",
  "Rogue",
  "Cleric",
  "Ranger",
  "Bard",
  "Warlock",
  "Druid",
] as const;

const ABILITIES: { key: keyof AbilityScores; label: string }[] = [
  { key: "str", label: "STR" },
  { key: "dex", label: "DEX" },
  { key: "con", label: "CON" },
  { key: "int", label: "INT" },
  { key: "wis", label: "WIS" },
  { key: "cha", label: "CHA" },
];

export const STAT_MIN = 3;
export const STAT_MAX = 20;
const STAT_DEFAULT = 10;

function clampStat(value: number): number {
  if (Number.isNaN(value)) return STAT_DEFAULT;
  return Math.min(STAT_MAX, Math.max(STAT_MIN, Math.round(value)));
}

export interface CharacterBuilderProps {
  /** The player's join name (OQ2 ticket binding) — how the server knows you. */
  playerName: string | null;
  /**
   * Non-null → creation is impossible (campaign left the LOBBY): the form is
   * replaced by this notice. The hub drops wrong-phase frames without an
   * error channel (OQ3), so submitting anyway would be a silent no-op.
   */
  disabledReason?: string | null;
  onCreate: (msg: CreateCharacterMessage) => void;
}

export function CharacterBuilder({ playerName, disabledReason, onCreate }: CharacterBuilderProps) {
  const [name, setName] = useState("");
  const [race, setRace] = useState<string>(RACES[0]);
  const [charClass, setCharClass] = useState<string>(CLASSES[0]);
  const [stats, setStats] = useState<AbilityScores>({
    str: STAT_DEFAULT,
    dex: STAT_DEFAULT,
    con: STAT_DEFAULT,
    int: STAT_DEFAULT,
    wis: STAT_DEFAULT,
    cha: STAT_DEFAULT,
  });
  const [backstory, setBackstory] = useState("");
  const [error, setError] = useState<string | null>(null);

  if (disabledReason) {
    return (
      <section
        aria-label="Character creation unavailable"
        data-testid="character-builder-blocked"
        className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3"
      >
        <h2 className="text-sm font-bold text-amber-300">Character creation unavailable</h2>
        <p className="mt-1 text-xs leading-relaxed text-zinc-200">{disabledReason}</p>
      </section>
    );
  }

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) {
      setError("Name your character first.");
      return;
    }
    setError(null);
    onCreate({
      type: "create_character",
      name: trimmed,
      race,
      char_class: charClass,
      stats,
      backstory: backstory.trim(),
      // null → the server assigns its defaults (hero_knight / portrait_fighter)
      sprite_id: null,
      portrait_id: null,
    });
  };

  return (
    <section
      aria-label="Create your character"
      data-testid="character-builder"
      className="rounded-md border border-zinc-800 bg-zinc-950/80 p-3"
    >
      <h2 className="text-sm font-bold text-amber-300">Create your character</h2>
      {playerName && (
        <p className="mt-0.5 text-[11px] text-zinc-400">
          Joining as <span className="font-semibold text-zinc-200">{playerName}</span> — the GM sees
          this name beside your character.
        </p>
      )}

      <form onSubmit={submit} className="mt-2 space-y-2.5" noValidate>
        <div>
          <label htmlFor="char-name" className="block text-[11px] font-semibold uppercase tracking-wide text-zinc-400">
            Character name
          </label>
          <input
            id="char-name"
            type="text"
            value={name}
            data-testid="char-name-input"
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Beda of the Ford"
            autoComplete="off"
            className="mt-1 h-11 w-full rounded border border-zinc-700 bg-zinc-950 px-3 text-sm placeholder:text-zinc-600 focus:border-amber-400 focus:outline-none"
          />
        </div>

        <div className="grid grid-cols-2 gap-2">
          <div>
            <label htmlFor="char-race" className="block text-[11px] font-semibold uppercase tracking-wide text-zinc-400">
              Race
            </label>
            <select
              id="char-race"
              value={race}
              data-testid="char-race-select"
              onChange={(e) => setRace(e.target.value)}
              className="mt-1 h-11 w-full rounded border border-zinc-700 bg-zinc-950 px-2 text-sm focus:border-amber-400 focus:outline-none"
            >
              {RACES.map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="char-class" className="block text-[11px] font-semibold uppercase tracking-wide text-zinc-400">
              Class
            </label>
            <select
              id="char-class"
              value={charClass}
              data-testid="char-class-select"
              onChange={(e) => setCharClass(e.target.value)}
              className="mt-1 h-11 w-full rounded border border-zinc-700 bg-zinc-950 px-2 text-sm focus:border-amber-400 focus:outline-none"
            >
              {CLASSES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </div>
        </div>

        <fieldset>
          <legend className="block text-[11px] font-semibold uppercase tracking-wide text-zinc-400">
            Ability scores ({STAT_MIN}–{STAT_MAX})
          </legend>
          <div className="mt-1 grid grid-cols-3 gap-2 sm:grid-cols-6">
            {ABILITIES.map((ability) => (
              <div key={ability.key}>
                <label htmlFor={`stat-${ability.key}`} className="block text-center text-[10px] font-bold text-zinc-300">
                  {ability.label}
                </label>
                <input
                  id={`stat-${ability.key}`}
                  type="number"
                  inputMode="numeric"
                  min={STAT_MIN}
                  max={STAT_MAX}
                  value={stats[ability.key]}
                  data-testid={`stat-${ability.key}`}
                  onChange={(e) =>
                    setStats((prev) => ({ ...prev, [ability.key]: clampStat(Number(e.target.value)) }))
                  }
                  className="h-11 w-full rounded border border-zinc-700 bg-zinc-950 px-1 text-center text-sm focus:border-amber-400 focus:outline-none"
                />
              </div>
            ))}
          </div>
        </fieldset>

        <div>
          <label htmlFor="char-backstory" className="block text-[11px] font-semibold uppercase tracking-wide text-zinc-400">
            Backstory <span className="font-normal normal-case text-zinc-500">(optional — one fact the GM can weave in)</span>
          </label>
          <textarea
            id="char-backstory"
            value={backstory}
            data-testid="char-backstory-input"
            onChange={(e) => setBackstory(e.target.value)}
            rows={2}
            placeholder="e.g. You ferried the king's last boat out of the flooded crypt."
            className="mt-1 w-full rounded border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm placeholder:text-zinc-600 focus:border-amber-400 focus:outline-none"
          />
        </div>

        {error && (
          <p role="alert" data-testid="char-builder-error" className="rounded border border-red-500/40 bg-red-500/10 px-2 py-1.5 text-xs text-red-300">
            {error}
          </p>
        )}

        <button
          type="submit"
          data-testid="char-create-button"
          className="h-11 w-full rounded bg-amber-500 text-sm font-bold text-zinc-950 hover:bg-amber-400 focus:outline-none focus:ring-2 focus:ring-amber-300"
        >
          Create character
        </button>
        <p className="text-[10px] text-zinc-500">
          HP is computed by the server (12 + CON mod). Creation is accepted only while the campaign
          sits in the LOBBY — the GM starts world generation after the party is assembled.
        </p>
      </form>
    </section>
  );
}
