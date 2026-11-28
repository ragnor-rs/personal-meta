#!/usr/bin/env python3
"""Find same-event milestone pairs that character similarity cannot see.

The dedup in /extract Step 4.1 scores `event` strings with SequenceMatcher:
>0.85 auto-merges, 0.6-0.85 goes to review. That works on RESTATEMENTS -- one
agent rewording another's sentence. It fails on the case that actually occurs
across parallel agents, where two agents describe one event from two different
sources and share almost no character sequences:

    "Acme greenhouse retrofit signed off: the glazing, irrigation and
     sensor-wiring stages were handed to three crews - Marek on glazing,
     Ngozi on irrigation, Bo on wiring - against a spring deadline..."
    "The Acme greenhouse rebuild, settled with Iryna Sobol and Marek Halvorsen;
     three crews (glass, water, wiring), a shared board for the stage list,
     and everything due before the first planting"

Those score 0.20 -- below even the review floor -- yet they are one event, and
a similarity pass will put both in history.json. A human caught it by reading.

Lowering the 0.6 floor is the wrong fix: it floods the review queue with pairs
that merely share vocabulary, and still misses these. This is an ORTHOGONAL
signal instead -- same date, shared entities -- run alongside the similarity
pass, not in place of it. It never merges anything; it only asks a human.

Usage:
    python3 scripts/milestone_overlap.py < /tmp/new_milestones.json
    python3 scripts/milestone_overlap.py --file profile/history.json --from-date 2026-08-23
    python3 scripts/milestone_overlap.py --self-check
"""

import argparse
import json
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from milestone_dates import parse_flex_date  # noqa: E402

# Below this, the Step 4.1 similarity pass has already given up on the pair.
SEQ_CEILING = 0.60
# Jaccard over content tokens. 0.22 surfaces differently-worded accounts of one event while holding the false-positive rate
# low enough that the output stays readable. Raise it if review gets noisy.
JACCARD_FLOOR = 0.22
# A shared person is strong evidence on its own date, so it relaxes the token bar.
JACCARD_FLOOR_WITH_PERSON = 0.12
DAY_WINDOW = 1

_WORD = re.compile(r"[0-9a-zA-Zа-яА-ЯёЁ]+", re.UNICODE)

# Common words carry no evidence of sameness. Deliberately short: over-pruning
# hides real overlap, and the Jaccard floor already handles generic vocabulary.
STOPWORDS = {
    "that", "this", "with", "from", "into", "over", "under", "after", "before",
    "than", "then", "they", "them", "their", "there", "here", "what", "when",
    "which", "while", "would", "could", "should", "have", "has", "had", "was",
    # The subject's own name and nickname are noise here too — every milestone is
    # about them — so add those to this list for your corpus.
    "were", "been", "being", "the", "and", "for", "not", "but", "his", "her",
    "him", "she", "its", "it's", "own", "out", "off", "own", "one", "two",
    "first", "second", "third", "also", "only", "still", "just", "about",
    "him", "himself", "него", "него", "того", "это", "как", "что",
}


def tokens(text: str) -> set:
    return {
        w.lower() for w in _WORD.findall(text or "")
        if len(w) >= 4 and w.lower() not in STOPWORDS
    }


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def find_pairs(milestones, day_window=DAY_WINDOW):
    """Return pairs that look like one event described twice."""
    prepped = []
    for i, m in enumerate(milestones):
        d = parse_flex_date(m.get("date", ""))
        # Refs are {"id","name"} since the person-id migration, bare names before
        # it. Compare on id where present so a rename cannot split a pair.
        who = {(r.get("id") or r.get("name")) if isinstance(r, dict) else r
               for r in (m.get("people_involved") or [])}
        prepped.append((i, m, d, tokens(m.get("event", "")), who))

    out = []
    for a in range(len(prepped)):
        ia, ma, da, ta, pa = prepped[a]
        if da is None:
            continue
        for b in range(a + 1, len(prepped)):
            ib, mb, db, tb, pb = prepped[b]
            if db is None or abs((da - db).days) > day_window:
                continue
            seq = SequenceMatcher(None, (ma.get("event") or "").lower(),
                                  (mb.get("event") or "").lower()).ratio()
            if seq >= SEQ_CEILING:
                continue  # the similarity pass already owns this pair
            jac = jaccard(ta, tb)
            shared_people = sorted(pa & pb)
            floor = JACCARD_FLOOR_WITH_PERSON if shared_people else JACCARD_FLOOR
            if jac < floor:
                continue
            out.append({
                "a_id": ma.get("id"), "b_id": mb.get("id"),
                "a_date": ma.get("date"), "b_date": mb.get("date"),
                "similarity": round(seq, 3),
                "token_jaccard": round(jac, 3),
                "shared_people": shared_people,
                "shared_tokens": sorted(ta & tb)[:12],
                "a": (ma.get("event") or "")[:150],
                "b": (mb.get("event") or "")[:150],
            })
    out.sort(key=lambda r: -r["token_jaccard"])
    return out


def self_check() -> int:
    a = {"date": "2026-08-23", "people_involved": ["Iryna Sobol"],
         "event": ("Acme greenhouse retrofit signed off: the glazing, irrigation and sensor-wiring "
                   "stages were handed to three crews - Marek on glazing, Ngozi on irrigation, "
                   "Bo on wiring - against a spring deadline")}
    b = {"date": "2026-08-23", "people_involved": ["Iryna Sobol"],
         "event": ("The Acme greenhouse rebuild, settled with Iryna Sobol and Marek Halvorsen; three "
                   "crews (glass, water, wiring), a shared board for the stage list, and everything "
                   "due before the first planting")}
    unrelated = {"date": "2026-08-23", "people_involved": ["Lena Moreau"],
                 "event": "Replaced the kitchen tap after a week of dripping"}

    seq = SequenceMatcher(None, a["event"].lower(), b["event"].lower()).ratio()
    pairs = find_pairs([a, b, unrelated])
    hit = [p for p in pairs if {p["a"][:20], p["b"][:20]} == {a["event"][:20], b["event"][:20]}]

    print(f"known collision SequenceMatcher = {seq:.3f}  (review floor {SEQ_CEILING})")
    assert seq < SEQ_CEILING, "fixture no longer reproduces the blind spot"
    assert hit, "the known kick-off collision was NOT caught"
    print(f"caught by entity overlap    = jaccard {hit[0]['token_jaccard']} "
          f"shared_people={hit[0]['shared_people']}")
    assert len(pairs) == 1, f"expected only the real pair, got {len(pairs)}"
    print("unrelated same-date milestone was not flagged")
    print("milestone_overlap_self_check=PASS")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", help="read milestones from a profile file instead of stdin")
    ap.add_argument("--from-date", help="only consider milestones on/after this date")
    ap.add_argument("--to-date", help="only consider milestones on/before this date")
    ap.add_argument("--day-window", type=int, default=DAY_WINDOW)
    ap.add_argument("--self-check", action="store_true")
    args = ap.parse_args()

    if args.self_check:
        return self_check()

    if args.file:
        doc = json.load(open(args.file, encoding="utf-8"))
        milestones = doc["milestones"] if isinstance(doc, dict) else doc
    else:
        milestones = json.load(sys.stdin)

    if args.from_date:
        milestones = [m for m in milestones if (m.get("date") or "").lstrip("~") >= args.from_date]
    if args.to_date:
        milestones = [m for m in milestones if (m.get("date") or "").lstrip("~") <= args.to_date]

    pairs = find_pairs(milestones, args.day_window)
    print(json.dumps({
        "examined": len(milestones),
        "pairs": len(pairs),
        "note": "review each by hand — this never merges anything",
        "candidates": pairs,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
