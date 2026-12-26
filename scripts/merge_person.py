#!/usr/bin/env python3
"""The only writer for merging one `people.json` entry into another.

Sibling of `ingest_backfill.py` (new milestones) and `ingest_corrections.py`
(fixes to milestones already on file). A merge is a hand-reviewed action — gate
E20 forbids auto-merging an ambiguous pair — so this script does not decide
anything. It takes a decision already made and applies it without losing data:

    python3 scripts/merge_person.py --keep p_0332 --drop p_0521
    python3 scripts/merge_person.py --keep p_0332 --drop p_0521 --write

What it refuses to do, because these are the cases where a merge destroys a real
distinction rather than removing a duplicate:

- merge two entries that carry *different* identity keys (`telegram_id`, email,
  phone). Identity Precedence in `docs/people-schema.md` is id-first: conflicting
  keys mean two people whatever the names say
- create a `name_variants` token that a third entry already claims, or that
  equals a third entry's canonical `name` — the C6 hazard in `identity_check.py`.
  The merged-in name is the tier-5 match key, so an ambiguous one silently
  routes future matches to the wrong person

Nothing is dropped. List fields are unioned, `first_contact` widens to the
earlier date and `last_contact` to the later, `frequency` sums, and free-text
fields are appended rather than overwritten. The kept entry's `id` never moves:
`shared_events` and `people_involved` point at ids, and per the people schema an
id stays put even when the name it was written under turns out to be wrong.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HISTORY = paths.HISTORY
PEOPLE = paths.PEOPLE

# Unioned, order-preserving, kept entry first.
LIST_FIELDS = ("name_variants", "emails", "phones", "sources", "shared_events",
               "telegram_ids")
# Identity keys. A disagreement on any of these blocks the merge.
KEY_FIELDS = ("telegram_id", "emails", "phones")
# Appended with a separator when the dropped entry says something the kept one does not.
TEXT_FIELDS = ("context", "notes", "why_reconnect")
# Filled in from the dropped entry only when the kept entry has nothing.
FILL_FIELDS = ("location", "birthday", "facebook", "instagram", "telegram",
               "twitter", "vk", "telegram_id", "reconnection_status")


def _union(a, b):
    out = list(a or [])
    for v in (b or []):
        if v not in out:
            out.append(v)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", required=True, help="person id that survives")
    ap.add_argument("--drop", required=True, help="person id merged into --keep")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    people = paths.load_json(PEOPLE)
    history = paths.load_json(HISTORY)
    by_id = {p["id"]: p for p in people["people"] if p.get("id")}

    defects: list[str] = []
    if args.keep not in by_id:
        defects.append(f"--keep {args.keep} is not in people.json")
    if args.drop not in by_id:
        defects.append(f"--drop {args.drop} is not in people.json")
    if args.keep == args.drop:
        defects.append("--keep and --drop are the same id")
    if defects:
        for d in defects:
            print("  !", d)
        return 1

    K, D = by_id[args.keep], by_id[args.drop]

    # ---------------------------------------------------------- identity keys
    for f in KEY_FIELDS:
        kv, dv = K.get(f), D.get(f)
        if f == "telegram_id":
            if kv and dv and str(kv) != str(dv):
                defects.append(f"telegram_id conflict: {args.keep}={kv} vs {args.drop}={dv} "
                               "— different keys mean different people")
        else:
            shared_or_empty = not (kv and dv) or set(kv) & set(dv)
            if not shared_or_empty:
                defects.append(f"{f} disagree with no overlap: {args.keep}={kv} vs "
                               f"{args.drop}={dv} — verify these are one person")

    # ------------------------------------------------- C6 name_variants hazard
    new_variants = [v for v in _union(K.get("name_variants"), D.get("name_variants"))
                    if v and v != K["name"]]
    if D["name"] != K["name"] and D["name"] not in new_variants:
        new_variants.append(D["name"])
    others = [p for p in people["people"] if p.get("id") not in (args.keep, args.drop)]
    for v in new_variants:
        lv = v.lower()
        for o in others:
            if (o.get("name") or "").lower() == lv:
                defects.append(f"name_variants {v!r} equals the canonical name of "
                               f"{o['id']} — ambiguous match key (C6)")
            if any((x or "").lower() == lv for x in (o.get("name_variants") or [])):
                defects.append(f"name_variants {v!r} is already claimed by {o['id']} "
                               f"{o.get('name')!r} — ambiguous match key (C6)")

    if defects:
        print(f"{len(defects)} defect(s) — nothing written:")
        for d in defects:
            print("  !", d)
        return 1

    # ------------------------------------------------------------------ merge
    before_events = len(K.get("shared_events") or [])
    for f in LIST_FIELDS:
        merged = _union(K.get(f), D.get(f))
        if f == "name_variants":
            merged = new_variants
        if merged or f in K or f in D:
            K[f] = merged

    for f in ("first_contact",):
        if D.get(f) and (not K.get(f) or D[f] < K[f]):
            K[f] = D[f]
    for f in ("last_contact",):
        if D.get(f) and (not K.get(f) or D[f] > K[f]):
            K[f] = D[f]
    K["frequency"] = (K.get("frequency") or 0) + (D.get("frequency") or 0)

    for f in TEXT_FIELDS:
        dv = (D.get(f) or "").strip()
        kv = (K.get(f) or "").strip()
        if dv and dv not in kv:
            K[f] = f"{kv} {dv}".strip() if kv else dv

    for f in FILL_FIELDS:
        if K.get(f) in (None, "", []) and D.get(f) not in (None, "", []):
            K[f] = D[f]

    people["people"] = [p for p in people["people"] if p.get("id") != args.drop]

    # -------------------------------------------------------- milestone refs
    repointed = deduped = 0
    for m in history["milestones"]:
        refs = m.get("people_involved")
        if not refs:
            continue
        out, seen = [], set()
        for r in refs:
            rid = r.get("id")
            if rid == args.drop:
                rid, repointed = args.keep, repointed + 1
            if rid in seen:
                deduped += 1
                continue
            seen.add(rid)
            out.append({"id": rid, "name": K["name"] if rid == args.keep else r.get("name")}
                       if rid else dict(r))
        m["people_involved"] = out

    print(f"merge {args.drop} {D['name']!r} -> {args.keep} {K['name']!r}")
    print(f"  name_variants: {new_variants}")
    print(f"  first_contact={K.get('first_contact')} last_contact={K.get('last_contact')} "
          f"frequency={K.get('frequency')}")
    print(f"  shared_events: {before_events} -> {len(K.get('shared_events') or [])}")
    print(f"  milestone refs repointed={repointed} duplicate refs collapsed={deduped}")
    print(f"  people[]: {len(people['people']) + 1} -> {len(people['people'])}")
    print("identity keys compatible; no ambiguous name_variants token created")

    if not args.write:
        print("\npreview only — rerun with --write to apply")
        return 0

    PEOPLE.write_text(json.dumps(people, ensure_ascii=False, indent=2) + "\n")
    HISTORY.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n")
    print("written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
