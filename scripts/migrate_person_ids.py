#!/usr/bin/env python3
"""Give every person a stable opaque id, and key milestone references on it.

WHY. `people.json` had no id. `milestones[].people_involved` therefore keyed on
`people[].name`, while `people[].shared_events` keyed on a stable milestone id.
A name is semantic, so it changes when you learn more -- a placeholder like
"Marek (Acme project)" acquires a real surname, "nullname nullname" turns out to
be Rowan -- and every reference to the old name silently dangles. That is why
those two entries stayed wrong: fixing them was unsafe.

An opaque id is stable precisely because it encodes nothing about the person.

SHAPE. `people[].id` is "p_0001".. assigned in current file order and never
reused. `people_involved` becomes a list of objects:

    "people_involved": [{"id": "p_0042", "name": "Ngozi Okonkwo"}]

The id is AUTHORITATIVE. The name is a denormalised display copy, kept because
history.json is read by a human and a bare "p_0042" would destroy that. Gate E17
verifies both directions: every id resolves to a person, and every embedded name
equals that person's current name. `rename_person.py` refreshes both.

Idempotent: re-running on a migrated file is a no-op. Dry run by default.

Usage:
    python3 scripts/migrate_person_ids.py
    python3 scripts/migrate_person_ids.py --apply
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PEOPLE = paths.PEOPLE
HISTORY = paths.HISTORY

ID_FMT = "p_{:04d}"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from identity_check import telegram_ids as _telegram_ids  # noqa: E402

import paths  # noqa: E402


def load(p):
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def dump(p, data):
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    people_doc, history_doc = load(PEOPLE), load(HISTORY)
    people, milestones = people_doc["people"], history_doc["milestones"]

    # --- pre-flight: identity keys before names --------------------------
    # Minting an id per NAME would freeze an unmerged duplicate into the schema
    # permanently: two entries that are one person would get two ids, and every
    # future reference would pick one arbitrarily. So cluster on the deterministic
    # keys FIRST, in the docs/people-schema.md Identity Precedence order, and
    # refuse to mint anything if two entries share one.
    def norm_phone(x):
        d = "".join(c for c in str(x) if c.isdigit())
        return d[-10:] if len(d) >= 10 else d

    collisions = []
    for tier, getter in (
        # Every account on the entry, not just the primary scalar — a person can
        # hold several Telegram accounts (identity_check.telegram_ids).
        ("telegram_id", _telegram_ids),
        ("emails", lambda p: [e.lower().strip() for e in (p.get("emails") or []) if e]),
        ("phones", lambda p: [n for n in (norm_phone(x) for x in (p.get("phones") or [])) if n]),
    ):
        seen = {}
        for p in people:
            for key in getter(p):
                if key in seen and seen[key] is not p:
                    collisions.append((tier, key, seen[key]["name"], p["name"]))
                seen.setdefault(key, p)
        print(f"pre-flight {tier:11}: {len(seen)} distinct keys over "
              f"{sum(1 for p in people if getter(p))} entries")

    keyed = sum(1 for p in people
                if p.get("telegram_id") or p.get("emails") or p.get("phones"))
    print(f"pre-flight coverage  : {keyed}/{len(people)} entries hold a deterministic key; "
          f"{len(people) - keyed} resolve by name only")

    if collisions:
        print("\nFAIL: identity-key collisions — two entries share a key, so they may be "
              "one person. Merge them before minting ids; an id would make the split permanent.")
        for tier, key, a, b in collisions[:10]:
            print(f"  {tier}={key!r}  {a!r} vs {b!r}")
        return 1

    # --- assign ids -------------------------------------------------------
    existing = {p["id"] for p in people if p.get("id")}
    if existing and len(existing) != len(people):
        print(f"NOTE: {len(existing)}/{len(people)} entries already carry an id — filling the rest")
    nxt = max((int(i.split("_")[1]) for i in existing), default=0) + 1
    assigned = 0
    for p in people:
        if not p.get("id"):
            p["id"] = ID_FMT.format(nxt)
            nxt += 1
            assigned += 1

    by_name = {p["name"]: p for p in people}
    ids = [p["id"] for p in people]
    if len(set(ids)) != len(ids):
        print("FAIL: duplicate person ids after assignment")
        return 1

    # --- rewrite people_involved -----------------------------------------
    # A ref is a bare NAME. There is no key inside a milestone to match on, so
    # name is the only available signal and names are not reliable. What IS
    # available is an independent, id-keyed back-reference: people[].shared_events
    # holds milestone ids. When the person a name resolves to also lists that
    # milestone, the binding is corroborated by something that is not the name.
    # Classify every ref so the weak part of the migration is visible, never
    # silently absorbed.
    back = {}
    for p in people:
        for ev in (p.get("shared_events") or []):
            back.setdefault(ev, set()).add(p["name"])

    converted = already = unresolved = 0
    confirmed = name_only = name_only_keyless = 0
    weak_examples = []
    missing_names = {}
    for m in milestones:
        refs = m.get("people_involved")
        if not refs:
            continue
        mid = m.get("id")
        out = []
        for r in refs:
            if isinstance(r, dict):
                already += 1
                out.append(r)
                continue
            person = by_name.get(r)
            if person is None:
                unresolved += 1
                missing_names[r] = missing_names.get(r, 0) + 1
                out.append(r)          # leave untouched; never invent an id
                continue
            if mid and r in back.get(mid, ()):
                confirmed += 1
            else:
                name_only += 1
                has_key = bool(person.get("telegram_id") or person.get("emails")
                               or person.get("phones"))
                if not has_key:
                    name_only_keyless += 1
                    if len(weak_examples) < 8:
                        weak_examples.append((r, mid))
            out.append({"id": person["id"], "name": person["name"]})
            converted += 1
        m["people_involved"] = out

    total_refs = converted + already + unresolved
    print(f"people          : {len(people)} entries, {assigned} ids assigned "
          f"({len(existing)} already had one)")
    print(f"people_involved : {total_refs} refs — {converted} converted, "
          f"{already} already object-form, {unresolved} unresolved")
    if converted:
        pct = confirmed / converted * 100
        print(f"  corroborated  : {confirmed}/{converted} ({pct:.1f}%) — the person also "
              f"back-references this milestone by id, so the binding does not rest on the name")
        print(f"  name-only     : {name_only} rest on the name string alone, of which "
              f"{name_only_keyless} point at an entry holding no identity key at all")
        if weak_examples:
            print(f"  weakest       : {weak_examples[:5]}")
    if missing_names:
        print(f"  UNRESOLVED NAMES (left as plain strings, never guessed): "
              f"{sorted(missing_names.items(), key=lambda kv: -kv[1])[:10]}")
    print(f"shared_events   : untouched — it holds milestone ids, which do not move")

    if unresolved:
        print("\nFAIL: some references do not resolve to a person. Fix those first "
              "(gate E17 lists them); migrating around them would bake in the breakage.")
        return 1

    if not args.apply:
        print("\nDRY RUN — nothing written. Re-run with --apply.")
        return 0

    dump(PEOPLE, people_doc)
    dump(HISTORY, history_doc)
    print("\nAPPLIED. Verify: python3 scripts/extract_gates.py --year 2026")
    return 0


if __name__ == "__main__":
    sys.exit(main())
