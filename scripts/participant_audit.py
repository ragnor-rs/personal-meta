#!/usr/bin/env python3
"""Flag milestones where the AUDIENCE was recorded as the PARTICIPANT.

A milestone extracted from chat has two different casts and they are easy to
swap: the people the event happened WITH, and the people it was TOLD TO. The
extractor sees one chat log and can harvest the chat's members.

The specimen (2026-04-21):

    event           "Ran into Zhuravsky in the canteen with Glasha."
    source_text     "В столовой сегодня журавский, причём с Глашей"
                    (telegram.db:chat=Friday regulars)
    people_involved [Tomas Vrba]

Tom was in the chat it was posted to. Zhuravsky and Glasha were in the canteen,
and neither is in the field — Zhuravsky is not in people.json at all. Even the
milestone's own id says `..._glasha` while the field says Tomas.

The signature this looks for is the INVERSION, not mere absence: nobody listed
is named anywhere in the text, while the text does name somebody. A milestone
whose participants are legitimately unnamed (inferred from a calendar invite, say)
trips only the first half and is not reported.

Cyrillic names decline — Журавский -> журавского, Глаша -> Глашей — so matching is on
stems, never whole words.

Usage:
    python3 scripts/participant_audit.py
    python3 scripts/participant_audit.py --from-date 2026-01-05 --limit 40
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HISTORY = paths.HISTORY
PEOPLE = paths.PEOPLE

STEM = 4          # chars of a name part that must survive declension
_WORD = re.compile(r"[0-9a-zA-Zа-яА-ЯёЁ]+", re.UNICODE)

# Corpus-specific vocabulary — the subject's own name in every inflected form,
# the places they live, the venues their chats are named after. Those belong to
# the corpus, not to the engine, so they live beside it in the taxonomy file and
# an empty taxonomy only costs precision, never correctness: an unlisted token
# that looks like a name is reported, and a false positive is the safe direction
# for an audit whose output a human reads anyway.
TAXONOMY_PATH = paths.PROFILE_DIR / "social_signal.json"


def _taxonomy():
    if not TAXONOMY_PATH.exists():
        return {}
    try:
        return json.loads(TAXONOMY_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"  ! unreadable taxonomy {TAXONOMY_PATH}: {exc}", file=sys.stderr)
        return {}


_TAX = _taxonomy()

# Tokens that look like names but are not. The built-ins are platform nouns that
# surface in any corpus; everything subject-specific comes from the taxonomy.
NOT_A_NAME = {"telegram", "gmail", "google", "claude", "chat", "date"} | {
    t.lower() for t in _TAX.get("not_a_name", [])
}

_PAREN = re.compile(r"\([^)]*\)")

# Words that appear inside people[].name as disambiguators, not as names.
QUALIFIER = {"project", "friends", "bar", "visitor", "club", "team",
             "landlord", "partner", "colleague", "recruiter"} | {
    t.lower() for t in _TAX.get("name_qualifiers", [])
}


def stems(person):
    """Distinctive stems for a person: name parts and variants, >=STEM chars.

    Parenthetical qualifiers are stripped first. "Marek (Acme project)" is a
    disambiguator, not a name, and stemming it produced `sys4te` and `projec` --
    which then matched every Acme milestone and the word "project" anywhere.
    """
    out = set()
    labels = [person.get("name", "")] + list(person.get("name_variants") or [])
    for label in labels:
        if not isinstance(label, str):
            continue
        for part in _WORD.findall(_PAREN.sub(" ", label)):
            low = part.lower()
            if len(part) >= STEM and low not in QUALIFIER:
                out.add(low)          # keep the whole part; truncation happens at match time
    return out


def mentioned(words, person_stems):
    """True if any name part appears as a word, allowing for declension.

    A name is matched as a PREFIX of a whole word, because Cyrillic declines the
    ending (Журавский -> журавского, Глаша -> Глашей). Two bounds keep that
    from swallowing ordinary vocabulary:

      - prefix of at least STEM chars, compared word-by-word rather than by
        substring — "Vera" no longer matches inside "several";
      - the matched word may be at most 3 chars longer than the name part, since
        a case ending is short. "Mark" no longer matches "marketplace" (11 vs 4),
        while "журавского" still matches "журавский" (10 vs 9).
    """
    for part in person_stems:
        head = part[:STEM]
        for w in words:
            if w.startswith(head) and len(w) - len(part) <= 3 and len(w) >= len(head):
                if w[:len(part)] == part[:len(w)]:
                    return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from-date")
    ap.add_argument("--to-date")
    ap.add_argument("--limit", type=int, default=25)
    args = ap.parse_args()

    people = paths.load_json(PEOPLE)["people"]
    milestones = paths.load_json(HISTORY)["milestones"]

    by_id = {p["id"]: p for p in people if p.get("id")}
    by_name = {p["name"]: p for p in people}
    stem_cache = {p["name"]: stems(p) for p in people}
    # Every stem anyone owns, so we can tell "text names a known person" from
    # "text names somebody we have never recorded".
    all_stems = {}
    for p in people:
        for s in stem_cache[p["name"]]:
            all_stems.setdefault(s, set()).add(p["name"])

    scanned = flagged = 0
    rows = []
    for m in milestones:
        refs = m.get("people_involved") or []
        if not refs:
            continue
        d = (m.get("date") or "").lstrip("~")
        if args.from_date and d < args.from_date:
            continue
        if args.to_date and d > args.to_date:
            continue
        scanned += 1

        words = [w.lower() for w in _WORD.findall(
            f"{m.get('event','')} {m.get('source_text','')}")]
        listed = []
        for r in refs:
            p = by_id.get(r["id"]) if isinstance(r, dict) and r.get("id") else by_name.get(
                r.get("name") if isinstance(r, dict) else r)
            if p:
                listed.append(p)
        if not listed:
            continue

        named_listed = [p for p in listed if mentioned(words, stem_cache[p["name"]])]
        if named_listed:
            continue  # at least one listed person is actually in the text

        # Nobody listed is named. Does the text name somebody at all?
        listed_names = {p["name"] for p in listed}
        others = set()
        for cand in people:
            if cand["name"] in listed_names or cand["name"].lower() in NOT_A_NAME:
                continue
            if mentioned(words, stem_cache[cand["name"]]):
                others.add(cand["name"])
        if not others:
            continue  # participants simply unnamed — legitimate, not the inversion

        flagged += 1
        rows.append({
            "id": m.get("id"), "date": m.get("date"),
            "listed_but_unnamed": [p["name"] for p in listed],
            "named_but_unlisted": sorted(others)[:4],
            "event": (m.get("event") or "")[:110],
        })

    print(f"scanned={scanned} milestones with people_involved")
    print(f"flagged={flagged} ({flagged/scanned*100:.1f}%) — nobody listed is named in the text, "
          f"while somebody else is")
    print()
    for r in rows[:args.limit]:
        print(f"{r['date']}  {r['id']}")
        print(f"   listed but unnamed : {r['listed_but_unnamed']}")
        print(f"   named but unlisted : {r['named_but_unlisted']}")
        print(f"   {r['event']}")
    if flagged > args.limit:
        print(f"\n... {flagged - args.limit} more (raise --limit)")
    print("\nReview by hand. This is a report, never an auto-fix: deciding who was "
          "present is a judgement about the world, not about the file.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
