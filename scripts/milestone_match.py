#!/usr/bin/env python3
"""Match candidate milestones against the ones already in profile/history.json.

Step 4.2 of /extract. Reads candidate milestones as a JSON array on stdin,
loads profile/history.json READ-ONLY, and reports every existing milestone
within +/-3 days of a candidate whose `event` string scores above 0.6 on
difflib.SequenceMatcher.

    python3 scripts/milestone_match.py < /tmp/new_milestones.json

Output buckets:
  duplicates  similarity > 0.85  — the candidate is already in history.json; drop it
  candidates  0.6 - 0.85         — near miss, needs LLM review (Step 4.3)

This script NEVER writes to profile/*.json.
"""

import json
import sys
from difflib import SequenceMatcher

from milestone_dates import parse_flex_date

from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

HISTORY = str(paths.HISTORY)
DAY_WINDOW = 3
FLOOR = 0.6
DUPLICATE = 0.85


def load_existing(path=HISTORY):
    with open(path) as f:
        data = json.load(f)
    out = []
    for m in data.get('milestones', []):
        d = parse_flex_date(m.get('date', ''))
        if d is None:
            continue
        out.append((d, m))
    return out


def match(candidates, existing):
    duplicates, near = [], []
    for cand in candidates:
        cd = parse_flex_date(cand.get('date', ''))
        cev = (cand.get('event') or '').lower()
        if cd is None or not cev:
            continue
        for ed, em in existing:
            days = abs((cd - ed).days)
            if days > DAY_WINDOW:
                continue
            sim = SequenceMatcher(None, cev, (em.get('event') or '').lower()).ratio()
            if sim <= FLOOR:
                continue
            hit = {
                'new': cand.get('event'),
                'new_date': cand.get('date'),
                'existing_id': em.get('id'),
                'existing_date': em.get('date'),
                'existing_event': em.get('event'),
                'days_apart': days,
                'similarity': round(sim, 3),
            }
            (duplicates if sim > DUPLICATE else near).append(hit)
    duplicates.sort(key=lambda h: -h['similarity'])
    near.sort(key=lambda h: -h['similarity'])
    return duplicates, near


def main():
    candidates = json.load(sys.stdin)
    if isinstance(candidates, dict):
        candidates = candidates.get('milestones', [])
    existing = load_existing()
    duplicates, near = match(candidates, existing)
    print(json.dumps({
        'candidates_in': len(candidates),
        'existing_indexed': len(existing),
        'duplicates': duplicates,
        'candidates': near,
    }, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
