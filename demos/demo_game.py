#!/usr/bin/env python3
"""
Demo: multi-agent D&D session on the strata server (localhost:9999, 2 parallel slots).

Proves the orchestration pattern for the real game:
  - One agent acts as GM (dungeon master), others as player characters.
  - Player turns run SIMULTANEOUSLY on the two slots (ThreadPoolExecutor, 2 workers).
  - The orchestrator (pi) only waits; it consumes no slot while subagents generate.

Flow: GM opens -> players act in parallel -> GM resolves -> players react in parallel -> GM closes.
"""
import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

URL = "http://localhost:9999/v1/chat/completions"
MODEL = "qwen4-35b-a3b-ud-q4_k_xl"

GM_SYSTEM = (
    "You are the Game Master (GM) of a short D&D 5e-style adventure, 'The Crypt of the Ashen Bell'. "
    "Rules: keep every reply under 110 words; narrate scenes vividly but briefly; never speak, think "
    "or act for the players; always end with a clear situation the players must respond to; resolve "
    "player actions with fair, quick judgments (no dice rolls needed, describe outcomes narratively)."
)

PLAYER_A = (
    "You are Grimjaw, a human fighter, player in a D&D session run by a GM. In character, decide and "
    "describe what your character does and says in response to the current scene, in under 70 words. "
    "Be decisive and a little reckless. Never narrate the world or the GM's responses."
)
PLAYER_B = (
    "You are Sylvie, an elf rogue, player in a D&D session run by a GM. In character, decide and "
    "describe what your character does and says in response to the current scene, in under 70 words. "
    "Be cautious and opportunistic. Never narrate the world or the GM's responses."
)

TRANSCRIPT = []


def log(speaker, text, dt=None, tokens=None):
    entry = f"[{speaker}]" + (f" ({dt:.1f}s, {tokens} tok)" if dt is not None else "")
    TRANSCRIPT.append(f"{entry}\n{text}\n")
    print(f"\n=== {entry} ===\n{text}", flush=True)


def ask(system, user, max_tokens=450, temperature=0.8, max_tries=3):
    """One agent turn. Retries with a doubled token cap if the model exhausts
    max_tokens while thinking and returns empty content (finish_reason=length)."""
    for attempt in range(max_tries):
        content, dt, tokens, finish = _ask_once(system, user, max_tokens, temperature)
        if content:
            return content, dt, tokens
        if finish == "length":
            max_tokens = min(max_tokens * 2, 4096)
            continue
        return content or f"(empty response, finish_reason={finish})", dt, tokens
    return "(empty response after retries)", 0.0, 0


def _ask_once(system, user, max_tokens, temperature):
    body = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
    }
    req = urllib.request.Request(
        URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.load(r)
    dt = time.time() - t0
    choice = d["choices"][0]
    content = (choice["message"].get("content") or "").strip()
    usage = d.get("usage", {})
    return content, dt, usage.get("completion_tokens", 0), choice.get("finish_reason")
    body = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
    }
    req = urllib.request.Request(
        URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.load(r)
    dt = time.time() - t0
    msg = d["choices"][0]["message"]
    content = (msg.get("content") or "").strip()
    usage = d.get("usage", {})
    if not content:
        content = f"(empty response, finish_reason={d['choices'][0].get('finish_reason')})"
    return content, dt, usage.get("completion_tokens", 0)


def main():
    premise = (
        "SCENARIO: Grimjaw (human fighter) and Sylvie (elf rogue) have just forced open the sealed door "
        "of the Crypt of the Ashen Bell. Inside: darkness, a broken altar, and a black iron bell hanging "
        "over a pit. Legends say the bell tolls for the dead of the valley - and tonight it has not tolled "
        "in a hundred years. Begin the session now."
    )

    print(">>> Round 1: GM opens the scene (single request)", flush=True)
    scene, dt, tok = ask(GM_SYSTEM, premise, max_tokens=1200)
    log("GM", scene, dt, tok)

    print("\n>>> Round 2: BOTH players act SIMULTANEOUSLY (2 parallel requests)", flush=True)
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=2) as ex:
        fa = ex.submit(ask, PLAYER_A, f"GM says:\n{scene}\nWhat do you do?")
        fb = ex.submit(ask, PLAYER_B, f"GM says:\n{scene}\nWhat do you do?")
        ra, dta, tokA = fa.result()
        rb, dtb, tokB = fb.result()
    wall = time.time() - t0
    log("GRIMJAW", ra, dta, tokA)
    log("SYLVIE", rb, dtb, tokB)
    print(
        f"\n[parallel proof] player A {dta:.1f}s + player B {dtb:.1f}s | "
        f"wall time {wall:.1f}s (sequential would be {dta + dtb:.1f}s)",
        flush=True,
    )

    print("\n>>> Round 3: GM resolves both actions (single request)", flush=True)
    resolve_prompt = (
        f"You said:\n{scene}\n\n"
        f"Grimjaw (fighter) acted: {ra}\n\nSylvie (rogue) acted: {rb}\n\n"
        "Resolve both actions narratively and end with the next situation for the players."
    )
    scene2, dt, tok = ask(GM_SYSTEM, resolve_prompt, max_tokens=1200)
    log("GM", scene2, dt, tok)

    print("\n>>> Round 4: BOTH players react SIMULTANEOUSLY (2 parallel requests)", flush=True)
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=2) as ex:
        fa = ex.submit(ask, PLAYER_A, f"GM says:\n{scene2}\nWhat do you do/say?")
        fb = ex.submit(ask, PLAYER_B, f"GM says:\n{scene2}\nWhat do you do/say?")
        ra2, dta2, _ = fa.result()
        rb2, dtb2, _ = fb.result()
    wall2 = time.time() - t0
    log("GRIMJAW", ra2, dta2)
    log("SYLVIE", rb2, dtb2)
    print(
        f"\n[parallel proof] player A {dta2:.1f}s + player B {dtb2:.1f}s | "
        f"wall time {wall2:.1f}s (sequential would be {dta2 + dtb2:.1f}s)",
        flush=True,
    )

    print("\n>>> Round 5: GM closes the demo session (single request)", flush=True)
    close_prompt = (
        f"You said:\n{scene2}\n\n"
        f"Grimjaw: {ra2}\n\nSylvie: {rb2}\n\n"
        "Resolve this and end the demo session with a short cliffhanger or hook for the next adventure."
    )
    scene3, dt, tok = ask(GM_SYSTEM, close_prompt, max_tokens=1200)
    log("GM", scene3, dt, tok)

    print("\n>>> Demo complete. Transcript below.\n")
    print("\n".join(TRANSCRIPT))


if __name__ == "__main__":
    main()
