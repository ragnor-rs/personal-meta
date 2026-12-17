#!/usr/bin/env python3
"""Rename a person everywhere, atomically.

A `milestones[].people_involved` ref is `{"id": "p_0042", "name": "Ngozi
Okonkwo"}` with the id AUTHORITATIVE and the name a denormalised display copy,
kept because history.json is read by a human. A rename therefore does not move
the id -- it refreshes the display name on every ref carrying that id. Legacy
bare-name refs key on the name itself and are rewritten in full.

Either way a rename is a two-file operation. Change `people[].name` alone and
every ref still displays the stale name (gate E17 counts those), or, for a legacy
ref, dangles outright.

`people[].shared_events` needs no change in either shape: it holds milestone ids,
which never move.

The old name is preserved in `name_variants` by default, so historical sources
that use it still resolve, and gate E20/C6 will flag it if that variant is a
bare single token already claimed by someone else.

Usage:
    python3 scripts/rename_person.py --from "nullname nullname" --to "Rowan (Acme)"
    python3 scripts/rename_person.py --from "X" --to "Y" --apply
    python3 scripts/rename_person.py --from "X" --to "Y" --apply --no-keep-variant

Dry run by default. Verify with `python3 scripts/extract_gates.py` afterwards:
E17 checks that every people_involved name resolves and every shared_events id
resolves, in both directions.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PEOPLE = paths.PEOPLE
HISTORY = paths.HISTORY


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def dump(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="old", required=True, help="current people[].name")
    ap.add_argument("--to", dest="new", required=True, help="replacement name")
    ap.add_argument("--apply", action="store_true", help="write; otherwise dry run")
    ap.add_argument("--no-keep-variant", action="store_true",
                    help="do not append the old name to name_variants")
    args = ap.parse_args()

    old, new = args.old, args.new
    if old == new:
        print("FAIL: --from and --to are identical")
        return 1

    people_doc = load(PEOPLE)
    history_doc = load(HISTORY)
    people = people_doc["people"]
    milestones = history_doc["milestones"]

    by_name = {}
    for p in people:
        by_name.setdefault(p["name"], []).append(p)

    if old not in by_name:
        print(f"FAIL: no people[] entry named {old!r}")
        return 1
    if len(by_name[old]) > 1:
        print(f"FAIL: {len(by_name[old])} entries named {old!r} — resolve the duplicate first (gate E11)")
        return 1
    if new in by_name:
        print(f"FAIL: {new!r} already exists — this would merge two people, which is never automatic. "
              f"Review them by hand (see identity_check.py C6).")
        return 1

    person = by_name[old][0]

    # people.json: the name, and the old name preserved as a variant
    variants = list(person.get("name_variants") or [])
    added_variant = False
    if not args.no_keep_variant and old not in variants:
        variants.append(old)
        added_variant = True

    # history.json: every people_involved reference. Since the person-id
    # migration a ref is {"id","name"} — the id does not move, so a rename only
    # has to refresh the denormalised display name. Legacy bare-name refs are
    # matched on the name itself.
    pid = person.get("id")
    touched = []
    for m in milestones:
        for r in (m.get("people_involved") or []):
            hit = (r.get("id") == pid if isinstance(r, dict) and r.get("id")
                   else (r.get("name") if isinstance(r, dict) else r) == old)
            if hit:
                touched.append(m.get("id") or m.get("date"))
                break

    # shared_events needs no change: it holds milestone ids, which do not move.
    shared = len(person.get("shared_events") or [])

    print(f"rename: {old!r} -> {new!r}")
    print(f"  people.json    : 1 entry (dunbar_layer={person.get('dunbar_layer')}, "
          f"telegram_id={person.get('telegram_id')})")
    print(f"  name_variants  : {'+ ' + repr(old) if added_variant else 'unchanged'}")
    print(f"  history.json   : {len(touched)} milestones reference the old name")
    print(f"  shared_events  : {shared} ids on this entry — unchanged, ids do not move")
    if touched:
        print(f"  first few      : {touched[:5]}")

    if not args.apply:
        print("\nDRY RUN — nothing written. Re-run with --apply.")
        return 0

    person["name"] = new
    if added_variant:
        person["name_variants"] = variants
    # Rewrite with exactly the predicate the dry run counted with: match an
    # id-keyed ref on its id, a legacy ref on its name. A plain `r == old` string
    # test is False for every {"id","name"} ref, so it would silently write
    # nothing while the dry run reported matches.
    for m in milestones:
        refs = m.get("people_involved")
        if not refs:
            continue
        out, changed = [], False
        for r in refs:
            if isinstance(r, dict):
                hit = r.get("id") == pid if r.get("id") else r.get("name") == old
                if hit and r.get("name") != new:
                    r = {**r, "name": new}
                    changed = True
            elif r == old:
                r, changed = new, True
            out.append(r)
        if changed:
            m["people_involved"] = out

    dump(PEOPLE, people_doc)
    dump(HISTORY, history_doc)
    print(f"\nAPPLIED. Now run: python3 scripts/extract_gates.py --year 2026")
    print("E17 confirms both reference directions still resolve; E11 confirms the new name is unique.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
