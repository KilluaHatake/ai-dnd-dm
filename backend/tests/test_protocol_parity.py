"""Cross-side parity gate for the frozen V0.2 WS contract (design §6, R4).

Sources of truth, in order:
  1. ``app.ws.protocol`` registries (the code) — via ``build_manifest()``
  2. ``docs/protocol-manifest.json`` (committed artifact) — test 1 fails if
     backend drifted since the last export
  3. ``frontend/src/types/protocol.ts`` (hand-written TS mirror) — tests 2–4
     fail on any field/enum/member drift

The TS side is parsed with regexes that ENFORCE the conventions documented in
the TS header (one field per line, ``field: type;``, interfaces at column 0,
no ``?`` optionals). Violating a convention fails loudly instead of silently
comparing against an empty parse — that is deliberate.

Phase-2 tokens (decision D5/D6) are searched for in the TS *code* (comments
stripped, because the header legitimately documents the exclusions) and in the
Python *effective surface* (registries, class names, enum values, field names —
docstrings legitimately mention the deferred messages).
"""

from __future__ import annotations

import json
import re
import typing
from pathlib import Path

import pytest

from app.ws.protocol import C2S_MODELS, ENUM_TYPES, S2C_MODELS, SHARED_MODELS
from app.ws.protocol_manifest import build_manifest

REPO_ROOT = Path(__file__).resolve().parents[2]
TS_PATH = REPO_ROOT / "frontend" / "src" / "types" / "protocol.ts"
MANIFEST_PATH = REPO_ROOT / "docs" / "protocol-manifest.json"

#: Decision D5/D6 — deferred voice messages/fields must not exist anywhere.
PHASE2_FORBIDDEN = ("submit_audio_action", "audio_chunk", "transcript_preview", "skip_audio")

#: GM-facing / internal columns that must never appear as WS or TS field names.
FORBIDDEN_FIELDS = frozenset(
    {
        "gm_secret_plot",
        "pending_director_note",
        "trigger_description",
        "oracle_seeds_json",
        "voice_id",
        "secrets",
        "host_token_hash",
    }
)

_ENVELOPE_ALIASES = {"ClientMessage", "ServerMessage"}


# ---------------------------------------------------------------------------
# TS parsing (conventions enforced — see module docstring)
# ---------------------------------------------------------------------------


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def _parse_interfaces(src: str) -> dict[str, dict[str, str]]:
    interfaces: dict[str, dict[str, str]] = {}
    pattern = r"^export interface (\w+) \{(.*?)^\}"
    for match in re.finditer(pattern, src, re.M | re.S):
        name, body = match.group(1), match.group(2)
        fields: dict[str, str] = {}
        for line in body.splitlines():
            if not line.strip():
                continue
            field_match = re.match(r"^\s*(\w+): (.+);$", line)
            if not field_match:
                raise AssertionError(
                    f"{TS_PATH.name}: interface {name} violates the one-field-per-line "
                    f"`field: type;` convention — got {line!r}"
                )
            if field_match.group(1) in fields:
                raise AssertionError(f"{TS_PATH.name}: duplicate field {field_match.group(1)!r} in {name}")
            fields[field_match.group(1)] = field_match.group(2).strip()
        interfaces[name] = fields
    return interfaces


def _parse_type_aliases(src: str) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for match in re.finditer(r"^export type (\w+) =(.*?);", src, re.M | re.S):
        aliases[match.group(1)] = " ".join(match.group(2).split())
    return aliases


def _union_members(type_str: str) -> frozenset[str]:
    """Split a union type string into a normalized member set (order-free)."""
    return frozenset(part.strip() for part in type_str.split("|") if part.strip())


def _load_committed_manifest() -> dict:
    assert MANIFEST_PATH.exists(), (
        f"missing {MANIFEST_PATH} — regenerate with: "
        "cd backend && uv run python scripts/export_protocol_manifest.py"
    )
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def committed() -> dict:
    return _load_committed_manifest()


@pytest.fixture(scope="module")
def ts_code() -> str:
    assert TS_PATH.exists(), f"missing TS mirror {TS_PATH}"
    return TS_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def ts_interfaces(ts_code: str) -> dict[str, dict[str, str]]:
    return _parse_interfaces(_strip_comments(ts_code))


@pytest.fixture(scope="module")
def ts_aliases(ts_code: str) -> dict[str, str]:
    return _parse_type_aliases(_strip_comments(ts_code))


def _all_ws_models() -> set[type]:
    return set(C2S_MODELS.values()) | set(S2C_MODELS.values()) | set(SHARED_MODELS.values())


# ---------------------------------------------------------------------------
# Test 1 — committed manifest is current (backend drift detector)
# ---------------------------------------------------------------------------


def test_manifest_is_current(committed: dict) -> None:
    fresh = build_manifest()
    assert fresh == committed, (
        "docs/protocol-manifest.json is STALE: backend protocol drifted since the "
        "last export. Regenerate and commit: cd backend && "
        "uv run python scripts/export_protocol_manifest.py"
    )


# ---------------------------------------------------------------------------
# Test 2 — envelope member sets match
# ---------------------------------------------------------------------------


def test_message_sets_match(committed: dict, ts_aliases: dict[str, str]) -> None:
    for direction, alias, expected_count in (
        ("c2s", "ClientMessage", 8),
        ("s2c", "ServerMessage", 9),
    ):
        assert alias in ts_aliases, f"missing `export type {alias}` in {TS_PATH.name}"
        ts_members = _union_members(ts_aliases[alias])
        manifest_members = {entry["interface"] for entry in committed[direction].values()}
        missing = manifest_members - ts_members
        extra = ts_members - manifest_members
        assert not missing and not extra, (
            f"{alias} drift — missing in TS: {sorted(missing)}; extra in TS: {sorted(extra)}"
        )
        assert len(ts_members) == expected_count == len(committed[direction])


# ---------------------------------------------------------------------------
# Test 3 — message fields match (names exact; union members as sets)
# ---------------------------------------------------------------------------


def test_fields_match(committed: dict, ts_interfaces: dict[str, dict[str, str]]) -> None:
    for direction in ("c2s", "s2c"):
        for wire, entry in committed[direction].items():
            iface = entry["interface"]
            assert iface in ts_interfaces, f"missing TS interface {iface} (wire type {wire!r})"
            ts_fields = ts_interfaces[iface]
            manifest_fields = entry["fields"]
            assert set(ts_fields) == set(manifest_fields), (
                f"{iface}: field-name drift — missing in TS: "
                f"{sorted(set(manifest_fields) - set(ts_fields))}; extra in TS: "
                f"{sorted(set(ts_fields) - set(manifest_fields))}"
            )
            for fname, manifest_ts in manifest_fields.items():
                assert _union_members(ts_fields[fname]) == _union_members(manifest_ts), (
                    f"{iface}.{fname}: TS `{ts_fields[fname]}` != manifest `{manifest_ts}`"
                )


# ---------------------------------------------------------------------------
# Test 4 — shared interfaces + enum aliases match
# ---------------------------------------------------------------------------


def test_shared_and_enums_match(
    committed: dict,
    ts_interfaces: dict[str, dict[str, str]],
    ts_aliases: dict[str, str],
) -> None:
    message_ifaces = {
        entry["interface"] for d in ("c2s", "s2c") for entry in committed[d].values()
    }
    shared_names = set(committed["shared"])
    expected = message_ifaces | shared_names
    assert set(ts_interfaces) == expected, (
        f"TS interface set drift — extra: {sorted(set(ts_interfaces) - expected)}; "
        f"missing: {sorted(expected - set(ts_interfaces))}"
    )
    for name, entry in committed["shared"].items():
        ts_fields = ts_interfaces[name]
        manifest_fields = entry["fields"]
        assert set(ts_fields) == set(manifest_fields), (
            f"{name}: field drift — missing in TS: "
            f"{sorted(set(manifest_fields) - set(ts_fields))}; extra: "
            f"{sorted(set(ts_fields) - set(manifest_fields))}"
        )
        for fname, manifest_ts in manifest_fields.items():
            assert _union_members(ts_fields[fname]) == _union_members(manifest_ts), (
                f"{name}.{fname}: TS `{ts_fields[fname]}` != manifest `{manifest_ts}`"
            )
    # Enum aliases: same names, same member sets.
    assert set(ts_aliases) - _ENVELOPE_ALIASES == set(committed["enums"]), "enum alias name drift"
    for name, manifest_union in committed["enums"].items():
        assert name in ts_aliases, f"missing TS alias {name}"
        assert _union_members(ts_aliases[name]) == _union_members(manifest_union), (
            f"enum {name}: TS `{ts_aliases[name]}` != manifest `{manifest_union}`"
        )


# ---------------------------------------------------------------------------
# Test 5 — phase-2 tokens absent (decision D5/D6)
# ---------------------------------------------------------------------------


def test_phase2_absent(committed: dict) -> None:
    ts_code = _strip_comments(TS_PATH.read_text(encoding="utf-8"))
    for token in PHASE2_FORBIDDEN:
        assert token not in ts_code, f"phase-2 token {token!r} found in TS code"

    # Python side: effective contract surface (docstrings/comments may document
    # the exclusions, so a raw source search would be a false positive).
    surface: list[str] = []
    surface.extend(C2S_MODELS)  # dict -> keys (wire types)
    surface.extend(S2C_MODELS)
    surface.extend(SHARED_MODELS)
    surface.extend(model.__name__ for model in _all_ws_models())
    for alias in ENUM_TYPES.values():
        surface.extend(str(value) for value in typing.get_args(alias))
    for model in _all_ws_models():
        surface.extend(model.model_fields)
    for token in PHASE2_FORBIDDEN:
        assert token not in surface, f"phase-2 token {token!r} in effective protocol surface"

    # The committed manifest must not smuggle them in either.
    manifest_text = json.dumps(committed)
    for token in PHASE2_FORBIDDEN:
        assert token not in manifest_text, f"phase-2 token {token!r} in manifest"


# ---------------------------------------------------------------------------
# Test 6 — no forbidden (GM-facing / internal) field names anywhere
# ---------------------------------------------------------------------------


def test_no_forbidden_fields(
    committed: dict, ts_interfaces: dict[str, dict[str, str]]
) -> None:
    for model in sorted(_all_ws_models(), key=lambda m: m.__name__):
        leaked = FORBIDDEN_FIELDS & set(model.model_fields)
        assert not leaked, f"{model.__name__} carries forbidden field(s): {sorted(leaked)}"
    for iface, fields in sorted(ts_interfaces.items()):
        leaked = FORBIDDEN_FIELDS & set(fields)
        assert not leaked, f"TS interface {iface} carries forbidden field(s): {sorted(leaked)}"
