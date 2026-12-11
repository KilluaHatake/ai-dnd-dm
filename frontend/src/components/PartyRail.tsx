/**
 * PartyRail — party HUD rows: portrait chip, name/class/level, HP meter, AC,
 * conditions (plan §11 party rail; text-first).
 */
import type { PartyMemberHUD } from "../types/protocol";
import type { AssetLoader } from "../visual/assetLoader";
import { PortraitChip } from "./NarrationLog";

export interface PartyRailProps {
  party: PartyMemberHUD[];
  loader: AssetLoader;
}

export function PartyRail({ party, loader }: PartyRailProps) {
  if (party.length === 0) {
    return <p className="text-sm text-zinc-500">No party members yet.</p>;
  }
  return (
    <ul className="space-y-2" aria-label="Party">
      {party.map((member) => {
        const pct = member.hp_max > 0 ? Math.max(0, Math.min(1, member.hp_current / member.hp_max)) : 0;
        const hpColor = pct > 0.5 ? "bg-emerald-500" : pct > 0.25 ? "bg-amber-500" : "bg-red-600";
        return (
          <li key={member.character_id} className="rounded-md border border-zinc-800 bg-zinc-950/70 p-2">
            <div className="flex items-center gap-2">
              <PortraitChip loader={loader} portraitId={member.portrait_id} name={member.name} />
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-semibold text-zinc-100">
                  {member.name}{" "}
                  <span className="font-normal text-zinc-400">
                    · {member.char_class} {member.level}
                  </span>
                </p>
                <div
                  className="mt-1 h-2 w-full overflow-hidden rounded bg-zinc-800"
                  role="meter"
                  aria-valuenow={member.hp_current}
                  aria-valuemin={0}
                  aria-valuemax={member.hp_max}
                  aria-label={`${member.name} hit points`}
                >
                  <div className={`h-full ${hpColor}`} style={{ width: `${pct * 100}%` }} />
                </div>
                <p className="mt-0.5 text-[11px] text-zinc-400">
                  HP {member.hp_current}/{member.hp_max} · AC {member.armor_class}
                  {member.conditions.length > 0 ? ` · ${member.conditions.join(", ")}` : ""}
                </p>
              </div>
            </div>
          </li>
        );
      })}
    </ul>
  );
}