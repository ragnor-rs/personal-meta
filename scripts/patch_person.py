#!/usr/bin/env python3
"""The only writer for a person's own fields in `profile/people.json`.

Completes the writer set. `ingest_backfill.py` writes new milestones,
`ingest_corrections.py` patches milestones already on file and maintains both
sides of the milestone<->person link, `merge_person.py` folds one entry into
another and `rename_person.py` changes a `name` and refreshes every display copy
of it. None of them can set `first_contact`, add an `emails` value or append a
`sources` token, so a validation run that finds such a defect has had nowhere to
apply the fix.

    python3 scripts/patch_person.py "$JOBS"/person_patches.json          # validate
    python3 scripts/patch_person.py --write "$JOBS"/person_patches.json

Input shape:

    {"patches": [{"id": "p_0253",
                  "fields": {"first_contact": "2013-10-28"},
                  "add":    {"emails": ["ngozi.o@example.com"], "sources": ["emails"]},
                  "remove": {"phones": ["+16505550142"]},
                  "why": "one line"}],
     "new":     [{"name": "Ngozi Okonkwo",
                  "dunbar_layer": "acquaintances_500",
                  "first_contact": "2026-07-07",
                  "frequency": 0,
                  "sources": ["telegram"],
                  "context": "...",
                  "why": "one line"}]}

`fields` replaces a scalar. `add` and `remove` operate on array fields elementwise
and are idempotent: adding a value already present is a no-op, removing one that
is absent is a no-op. Array order is preserved and appends go to the end, so the
primary value — first element of `emails`, `phones`, `telegram_ids` — stays put.

What this refuses to touch, and why:

- `id`    — never reused, never renumbered (`docs/people-schema.md` -> Person `id` Convention)
- `name`  — `rename_person.py` owns it, because changing a name without refreshing
            the display copies in `history.json` leaves gate E17 counting stale names
- `shared_events` — one half of a bidirectional invariant. Writing it here would let
            a back-reference be created with nothing pointing the other way, which is
            exactly the forward-only/backward-only defect E17 and V12 exist to catch.
            `ingest_corrections.py` moves both sides together

The whole batch is rejected before anything is written if any patch fails a check.
A partially applied identity edit is worse than none: the file would assert a key
that the rest of the batch was meant to move off another entry.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

PEOPLE = paths.PEOPLE

# docs/people-schema.md -> ## Dunbar Layer Enum
VALID_LAYERS = {
    "support_5", "sympathy_15", "affinity_50", "active_150",
    "acquaintances_500", "recognized_1500", "dormant",
}

# docs/people-schema.md -> ## Sources Enum
VALID_SOURCES = {
    "telegram", "whatsapp", "emails", "notes", "usenet", "social", "timeline",
    "instagram", "vk", "facebook", "twitter", "drive", "calendar", "contacts",
    "obsidian", "session", "user-memory",
    "user-photos", "web-search",
}
VALID_SOURCES |= set(paths.CORPUS["extra_sources"])  # corpus.toml

# docs/people-schema.md -> ## Schema (people.*)
PERSON_SCHEMA_KEYS = {
    "id", "name", "dunbar_layer", "name_variants", "context", "first_contact",
    "last_contact", "frequency", "telegram_id", "telegram_ids", "telegram",
    "emails", "phones", "instagram", "facebook", "vk", "twitter", "birthday",
    "location", "notes", "sources", "shared_events", "peak_layer",
    "why_reconnect", "reconnection_status",
}

# Owned by another writer, or structural. See the module docstring.
UNPATCHABLE = {"id", "name", "shared_events"}

ARRAY_FIELDS = {"name_variants", "telegram_ids", "emails", "phones", "sources"}

# Identity keys, in the precedence order of docs/people-schema.md. A value added
# to one of these must not already be claimed by another entry — that is C1.
IDENTITY_ARRAYS = {"emails", "phones", "telegram_ids"}
IDENTITY_SCALARS = {"telegram_id"}

DORMANT_ONLY = {"peak_layer", "why_reconnect", "reconnection_status"}

FLEX_DATE = re.compile(
    r"^(unknown|~?\d{4}(-(\d{2}|Q[1-4]))?(-\d{2})?)$"
)
BIRTHDAY = re.compile(r"^(\d{4}-\d{2}-\d{2}|--\d{2}-\d{2})$")
E164 = re.compile(r"^\+\d{7,15}$")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _year(v: str) -> int | None:
    """Leading year of a flex_date, or None when it carries no year."""
    if not v or v == "unknown":
        return None
    m = re.match(r"^~?(\d{4})", v)
    return int(m.group(1)) if m else None


def _phone_key(v: str) -> str:
    """Last 10 digits — the format-agnostic comparison the schema mandates."""
    return re.sub(r"\D", "", v)[-10:]


def _identity_index(people: list[dict], skip_id: str | None = None) -> dict:
    """Map every identity key on file to the entry id holding it."""
    idx: dict[tuple[str, str], str] = {}
    for p in people:
        if p.get("id") == skip_id:
            continue
        for e in p.get("emails") or []:
            idx[("email", str(e).strip().lower())] = p["id"]
        for ph in p.get("phones") or []:
            idx[("phone", _phone_key(str(ph)))] = p["id"]
        tids = [p.get("telegram_id")] + list(p.get("telegram_ids") or [])
        for t in tids:
            if t is not None:
                idx[("telegram", str(t))] = p["id"]
    return idx


def _check_value(field: str, value, errs: list[str], where: str) -> None:
    if field == "dunbar_layer" and value not in VALID_LAYERS:
        errs.append(f"{where}: dunbar_layer {value!r} not in the Dunbar Layer Enum")
    if field == "peak_layer" and value is not None and value not in VALID_LAYERS:
        errs.append(f"{where}: peak_layer {value!r} not in the Dunbar Layer Enum")
    if field in ("first_contact", "last_contact"):
        if not isinstance(value, str) or not FLEX_DATE.match(value):
            errs.append(f"{where}: {field} {value!r} is not a flex_date "
                        f"(YYYY | YYYY-MM | YYYY-MM-DD | YYYY-QN | ~YYYY | unknown)")
    if field == "birthday" and value not in (None, "") and not BIRTHDAY.match(str(value)):
        errs.append(f"{where}: birthday {value!r} is not YYYY-MM-DD or --MM-DD")
    if field == "frequency" and (not isinstance(value, int) or value < 0):
        errs.append(f"{where}: frequency {value!r} must be a non-negative integer")
    if field == "telegram_id" and value is not None and not isinstance(value, int):
        errs.append(f"{where}: telegram_id {value!r} must be an integer, not a string")
    if field in ("telegram", "instagram", "twitter") and isinstance(value, str) \
            and value.startswith("@"):
        errs.append(f"{where}: {field} {value!r} must not carry the @ prefix")


def _check_element(field: str, v, errs: list[str], where: str) -> None:
    s = str(v)
    if field == "sources" and s not in VALID_SOURCES:
        errs.append(f"{where}: sources value {s!r} not in the Sources Enum")
    if field == "emails":
        if s != s.strip().lower():
            errs.append(f"{where}: email {s!r} must be stripped and lowercase")
        elif not EMAIL.match(s):
            errs.append(f"{where}: email {s!r} is not an address")
    if field == "phones" and not E164.match(s):
        errs.append(f"{where}: phone {s!r} must be E.164 (+ then digits only)")
    if field == "telegram_ids" and not isinstance(v, int):
        errs.append(f"{where}: telegram_ids value {v!r} must be an integer")
    if field == "name_variants":
        if "@" in s:
            errs.append(f"{where}: name_variant {s!r} holds an @handle or address — "
                        f"a handle belongs in `telegram`, an address in `emails`")
        elif re.match(r"^[\d+()\-\s]+$", s):
            errs.append(f"{where}: name_variant {s!r} is a phone number, not a name")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("batch", help="JSON batch file")
    ap.add_argument("--write", action="store_true",
                    help="apply the batch; without it the run only validates")
    args = ap.parse_args()

    batch = json.loads(Path(args.batch).read_text())
    data = paths.load_json(PEOPLE)
    people = data["people"]
    by_id = {p["id"]: p for p in people}
    by_name = {p.get("name", "").strip().lower(): p for p in people}

    patches = batch.get("patches") or []
    new = batch.get("new") or []
    errs: list[str] = []
    plan: list[str] = []

    # ---- patches -------------------------------------------------------
    for i, pt in enumerate(patches):
        where = f"patches[{i}]"
        pid = pt.get("id")
        if pid not in by_id:
            errs.append(f"{where}: id {pid!r} is not in people.json")
            continue
        where = f"{where} ({pid} {by_id[pid].get('name')})"
        if not (pt.get("why") or "").strip():
            errs.append(f"{where}: `why` is required — an unexplained identity edit "
                        f"is indistinguishable from a mistake")
        entry = by_id[pid]
        idx = _identity_index(people, skip_id=pid)

        touched = set()
        for field, value in (pt.get("fields") or {}).items():
            touched.add(field)
            if field in UNPATCHABLE:
                owner = {"name": "rename_person.py",
                         "shared_events": "ingest_corrections.py"}.get(field, "no writer")
                errs.append(f"{where}: {field} is not patchable here — owned by {owner}")
                continue
            if field not in PERSON_SCHEMA_KEYS:
                errs.append(f"{where}: {field!r} is not in the people schema")
                continue
            if field in ARRAY_FIELDS:
                errs.append(f"{where}: {field} is an array — use `add`/`remove`, "
                            f"not `fields`, so the primary value is never clobbered")
                continue
            _check_value(field, value, errs, where)
            if field in IDENTITY_SCALARS and value is not None:
                owner = idx.get(("telegram", str(value)))
                if owner:
                    errs.append(f"{where}: telegram_id {value} already belongs to "
                                f"{owner} ({by_id[owner].get('name')}) — C1 collision")
            plan.append(f"  {pid} {entry.get('name')}: {field} "
                        f"{entry.get(field)!r} -> {value!r}")

        for op in ("add", "remove"):
            for field, values in (pt.get(op) or {}).items():
                touched.add(field)
                if field not in ARRAY_FIELDS:
                    errs.append(f"{where}: {op} only applies to array fields "
                                f"({', '.join(sorted(ARRAY_FIELDS))})")
                    continue
                if not isinstance(values, list):
                    errs.append(f"{where}: {op}.{field} must be a list")
                    continue
                for v in values:
                    if op == "add":
                        _check_element(field, v, errs, where)
                        if field in IDENTITY_ARRAYS:
                            key = {"emails": ("email", str(v).strip().lower()),
                                   "phones": ("phone", _phone_key(str(v))),
                                   "telegram_ids": ("telegram", str(v))}[field]
                            owner = idx.get(key)
                            if owner:
                                errs.append(
                                    f"{where}: {field} value {v!r} already belongs to "
                                    f"{owner} ({by_id[owner].get('name')}) — C1 collision")
                    plan.append(f"  {pid} {entry.get('name')}: {op} {field} {v!r}")

        # dormant-only fields stay on dormant entries
        layer = (pt.get("fields") or {}).get("dunbar_layer", entry.get("dunbar_layer"))
        for f in DORMANT_ONLY & touched:
            v = (pt.get("fields") or {}).get(f)
            if layer != "dormant" and v not in (None, ""):
                errs.append(f"{where}: {f} is dormant-only, but dunbar_layer is {layer!r}")
        if layer == "dormant":
            pk = (pt.get("fields") or {}).get("peak_layer", entry.get("peak_layer"))
            if not pk:
                errs.append(f"{where}: a dormant entry requires peak_layer")

        # first_contact <= last_contact, by year
        fc = (pt.get("fields") or {}).get("first_contact", entry.get("first_contact"))
        lc = (pt.get("fields") or {}).get("last_contact", entry.get("last_contact"))
        fy, ly = _year(str(fc or "")), _year(str(lc or ""))
        if fy and ly and fy > ly:
            errs.append(f"{where}: first_contact {fc} is after last_contact {lc}")

    # ---- new entries ---------------------------------------------------
    used = {int(p["id"].split("_")[1]) for p in people if re.match(r"^p_\d+$", p.get("id", ""))}
    next_n = max(used) + 1 if used else 1
    minted: list[tuple[str, dict]] = []
    for i, n in enumerate(new):
        where = f"new[{i}] ({n.get('name')!r})"
        if not (n.get("why") or "").strip():
            errs.append(f"{where}: `why` is required")
        for req in ("name", "dunbar_layer", "first_contact", "frequency", "sources"):
            if n.get(req) in (None, "", []):
                errs.append(f"{where}: {req} is required on a new entry "
                            f"(people-schema.md -> Validation Checks)")
        nm = str(n.get("name", "")).strip().lower()
        if nm in by_name:
            errs.append(f"{where}: name already on file as {by_name[nm]['id']} — "
                        f"resolve by identity key before adding a second entry")
        for field, value in n.items():
            if field in ("why",):
                continue
            if field not in PERSON_SCHEMA_KEYS:
                errs.append(f"{where}: {field!r} is not in the people schema")
                continue
            if field in ARRAY_FIELDS:
                if not isinstance(value, list):
                    errs.append(f"{where}: {field} must be a list")
                    continue
                for v in value:
                    _check_element(field, v, errs, where)
            else:
                _check_value(field, value, errs, where)
        if n.get("dunbar_layer") in ("support_5", "sympathy_15"):
            errs.append(f"{where}: dunbar_layer {n['dunbar_layer']!r} is a judgement "
                        f"about closeness, never auto-assigned — flag for the user "
                        f"(/validate-data Phase 4 fix table)")
        pid = f"p_{next_n:04d}"
        next_n += 1
        minted.append((pid, n))
        plan.append(f"  + {pid} {n.get('name')} [{n.get('dunbar_layer')}] "
                    f"first_contact={n.get('first_contact')}")

    print(f"patches={len(patches)} new={len(new)} planned_ops={len(plan)}")
    for line in plan:
        print(line)

    if errs:
        print(f"\nREJECTED — {len(errs)} problem(s); nothing was written:")
        for e in errs:
            print(f"  ! {e}")
        return 1

    if not args.write:
        print("\nOK (dry run) — re-run with --write to apply")
        return 0

    # ---- apply ---------------------------------------------------------
    for pt in patches:
        entry = by_id[pt["id"]]
        for field, value in (pt.get("fields") or {}).items():
            entry[field] = value
        for field, values in (pt.get("add") or {}).items():
            cur = entry.get(field) or []
            for v in values:
                if v not in cur:
                    cur.append(v)
            entry[field] = cur
        for field, values in (pt.get("remove") or {}).items():
            cur = entry.get(field) or []
            entry[field] = [v for v in cur if v not in values]

    for pid, n in minted:
        entry = {"id": pid}
        for field, value in n.items():
            if field != "why":
                entry[field] = value
        entry.setdefault("shared_events", [])
        entry.setdefault("name_variants", [])
        for f in DORMANT_ONLY:
            entry.setdefault(f, None)
        people.append(entry)

    PEOPLE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    # Print the path as resolved, never relative to this repository: the profile
    # directory is configurable and in the reference layout it is a sibling, so
    # making it relative to the repo root raises ValueError *after* the write has
    # already landed.
    print(f"\nWROTE {PEOPLE} — "
          f"{len(patches)} patched, {len(minted)} added, {len(people)} entries total")
    print("Now run: python3 scripts/identity_check.py --strict")
    return 0


if __name__ == "__main__":
    sys.exit(main())
