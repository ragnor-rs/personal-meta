#!/usr/bin/env python3
"""Identity-key integrity checks for profile/people.json.

Enforces the ID-first identity rule (telegram_id -> emails -> phones -> name)
mechanically across the WHOLE file, not by sampling.

Checks:
  C1  cross-entry collision  — one identity key claimed by two different people
  C2  id/name mismatch       — telegram_id whose modal telegram from_name does not
                               resemble the entry's name or any name_variant
  C3  orphan id              — telegram_id with zero messages in telegram.db
  C4  intra-entry duplicate  — same email/phone listed twice in one entry
                               (format variants: +1 650 555-0142 vs +0016505550142)
  C5  layer/volume implausible — stated layer impossible for the id's message volume
  C6  name-label collision   — one person split across two entries, detectable only
                               from the NAME index (C1 indexes keys, and the stub half
                               of a split carries no key at all, so C1-C5 all pass)

C1-C3, C5 and C6(a)/(b) are identity defects (a wrong or split id silently breaks every
downstream match and frequency recompute). C4 and C6(c) are hygiene.

Usage:
  python3 scripts/identity_check.py                       # human-readable report
  python3 scripts/identity_check.py --json                # machine-readable
  python3 scripts/identity_check.py --strict              # exit 1 if any identity defect
  python3 scripts/identity_check.py --people PATH --telegram PATH
"""
import argparse
import json
import re
import sqlite3
import sys
from difflib import SequenceMatcher
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

NAME_SIM_THRESHOLD = 0.6

# C5: minimum plausible LIFETIME telegram message count for an entry claiming this layer
# AND sourced from telegram. Deliberately far below the frequency thresholds in
# people-schema.md — this is a "the id points at the wrong person" tripwire, not a
# layer-accuracy check. Layers absent here are never flagged.
LAYER_LIFETIME_FLOOR = {
    'support_5': 50,
    'sympathy_15': 20,
    'affinity_50': 10,
}


def norm_phone(value):
    """Last 10 digits, country-code-agnostic — or None when there are too few.

    None below 10 digits is a correctness property, not tidiness. A short value
    (an extension, a 7-digit local number, a truncated import) identifies nobody,
    and `phones` is tier 3 of the Identity Precedence ladder — ABOVE the name
    tiers. A matcher that indexes a short fragment therefore auto-merges two
    people on evidence weaker than the name match it outranks, deterministically
    and silently. Returning None makes every caller's `if np:` guard skip it.

    `docs/people-schema.md` requires E.164, and `normalize_contacts.py` leaves
    non-canonical values untouched and REPORTS them rather than dropping them, so
    short values are an expected state of the corpus, not an impossible one.
    """
    digits = ''.join(c for c in str(value) if c.isdigit())
    return digits[-10:] if len(digits) >= 10 else None


def tokens(text):
    return set(re.findall(r'\w+', text.lower()))


def norm_label(text):
    """Casefold + collapse whitespace. Used only for name/name_variant indexing."""
    return re.sub(r'\s+', ' ', str(text).strip()).casefold()


def telegram_ids(person):
    """Every Telegram account on an entry: the primary plus any alternates.

    `telegram_id` holds the primary and `telegram_ids` the rest. Readers that
    only look at the scalar still get a valid answer, which is why the scalar was
    kept rather than migrated across fifteen call sites; readers that care about
    identity must use this.
    """
    out = []
    primary = person.get('telegram_id')
    if primary:
        out.append(primary)
    for tid in (person.get('telegram_ids') or []):
        if tid and tid not in out:
            out.append(tid)
    return out


def key_values(person):
    """(label, value) identity keys for one person, de-duplicated within the entry.

    Deliberately does NOT include name labels — names are indexed separately in C6,
    because a bare nickname claimed by three Alexanders is ordinary ambiguity while a
    shared telegram_id never is. Mixing the two indexes makes one of them useless.
    """
    out = []
    # A person can hold several Telegram accounts. `telegram_id` is the primary
    # and `telegram_ids` the alternates -- the same primary/alternate shape the
    # schema already uses for `name` / `name_variants`. Every key must be indexed
    # or a collision on a secondary account is invisible.
    for tid in telegram_ids(person):
        out.append(('telegram_id', tid))
    for email in {e.lower() for e in (person.get('emails') or [])}:
        out.append(('email', email))
    for phone in {p for p in (norm_phone(q) for q in (person.get('phones') or [])) if p}:
        out.append(('phone', phone))
    return out


def identity_index(people):
    """{'telegram_id'|'email'|'phone': {key: person}} over every entry.

    The deterministic half of the Identity Precedence ladder in
    `docs/people-schema.md`, built once so no caller has to rebuild it. Uses
    `key_values`, so an index can never cover fewer keys than C1 checks for
    collisions — the failure where a matcher looks up a tier C1 polices was
    exactly how a secondary Telegram account fell through to the name tier.
    """
    idx = {'telegram_id': {}, 'email': {}, 'phone': {}}
    for person in people:
        for label, value in key_values(person):
            idx[label].setdefault(value, person)
    return idx


def match_identity(record, idx):
    """(person, 'telegram_id'|'email'|'phone') for an incoming record, or (None, None).

    One implementation of tiers 1-3, in order, for every matcher that has keys to
    match on. Callers supply the name/variant fallback themselves, because what a
    weak match may be used FOR differs by caller: `/extract` Step 3.2 sends an
    ambiguous name to a review bucket, while Step 4.6 leaves the ref unresolved.
    What must not differ is this part — a deterministic tier answered differently
    by two call sites is a false merge in one of them.

    `record` is any mapping carrying some of `telegram_id`, `telegram_ids`,
    `emails`/`email`, `phones`/`phone` — an agent payload, a people[] entry, or a
    single parsed row. Scalar and plural spellings are both accepted because
    agents return one key per cited row while people[] stores arrays.
    """
    for tid in telegram_ids(record):
        if tid in idx['telegram_id']:
            return idx['telegram_id'][tid], 'telegram_id'
    emails = record.get('emails') or ([record['email']] if record.get('email') else [])
    for email in emails:
        hit = idx['email'].get(str(email).lower())
        if hit:
            return hit, 'email'
    phones = record.get('phones') or ([record['phone']] if record.get('phone') else [])
    for phone in phones:
        np = norm_phone(phone)
        if np and np in idx['phone']:
            return idx['phone'][np], 'phone'
    return None, None


def _self_check():
    """Assertions for the primitives other scripts and the skills import.

    Each one pins a property whose quiet loss weakens a tier the ladder treats as
    deterministic — the failures a restatement elsewhere can reintroduce.
    """
    # Short values identify nobody and must not become index keys: a variant
    # returning the short digit string makes every caller's `if np:` guard true
    # and admits a 7-digit fragment as a tier-3 match.
    assert norm_phone('+1 650 555 0142') == '6505550142'
    assert norm_phone('8-200-555-01-42') == '2005550142'
    assert norm_phone('+72005550142') == '2005550142', 'trunk and E.164 forms must agree'
    for short in ('5550142', '+42', '12345', 'ext. 404'):
        assert norm_phone(short) is None, f'{short!r} must not become a key'
    assert norm_phone('') is None and norm_phone(None) is None
    # Every Telegram account, primary and alternates, de-duplicated and ordered.
    assert telegram_ids({'telegram_id': 1, 'telegram_ids': [2, 1, None]}) == [1, 2]
    assert telegram_ids({'telegram_ids': [7]}) == [7], 'alternate-only entry must resolve'
    assert telegram_ids({}) == []
    # The ladder: a deterministic key always beats a name, and tier order holds.
    a = {'id': 'p_1', 'name': 'A', 'telegram_id': 11, 'emails': ['a@x.io'], 'phones': []}
    b = {'id': 'p_2', 'name': 'B', 'telegram_id': 22, 'emails': [],
         'phones': ['+1 650 555 0142']}
    idx = identity_index([a, b])
    assert match_identity({'telegram_id': 11}, idx) == (a, 'telegram_id')
    assert match_identity({'email': 'A@X.IO'}, idx) == (a, 'email'), 'email is casefolded'
    assert match_identity({'phone': '650-555-0142'}, idx) == (b, 'phone')
    assert match_identity({'telegram_ids': [22]}, idx) == (b, 'telegram_id')
    # tier 1 outranks tier 2 when a record carries both and they disagree
    assert match_identity({'telegram_id': 22, 'email': 'a@x.io'}, idx) == (b, 'telegram_id')
    # a name is never a key here, however confident it looks
    assert match_identity({'name': 'A'}, idx) == (None, None)
    assert match_identity({'phone': '5550142'}, idx) == (None, None), 'short phone'
    print('identity_check self-check: OK')


def check_collisions(people):
    """C1 — one identity key on two different entries."""
    index = {}
    for i, person in enumerate(people):
        for label, value in key_values(person):
            index.setdefault((label, value), set()).add(i)
    return [
        {'check': 'C1', 'key': label, 'value': str(value),
         'names': sorted(people[i]['name'] for i in owners)}
        for (label, value), owners in index.items() if len(owners) > 1
    ]


def check_telegram_ids(people, telegram_db):
    """C2 + C3 — telegram_id must actually belong to the named person.

    Returns `checked=None` when the corpus is absent. The caller reports that
    as a SKIP: these two checks compare the profile against message volume, so
    with no messages there is nothing to compare, and scoring 0 defects would
    assert that every identity key was verified when none was.
    """
    if not Path(telegram_db).exists():
        return [], [], None
    con = sqlite3.connect(f"file:{telegram_db}?mode=ro", uri=True)
    mismatches, orphans = [], []
    checked = 0
    for person in people:
        ids = telegram_ids(person)
        if not ids:
            continue
        # C3 covers EVERY account on the entry — an alternate id with no messages
        # is as wrong as a primary one. C2 below stays on the primary: a secondary
        # account can legitimately post under a different display name (a work
        # account, a burner), so a name mismatch there is not evidence of anything.
        for alt in ids[1:]:
            if con.execute("SELECT COUNT(*) FROM messages WHERE from_user_id=?",
                           (alt,)).fetchone()[0] == 0:
                orphans.append({'check': 'C3', 'name': person['name'],
                                'telegram_id': alt, 'note': 'alternate account'})
        tid = ids[0]
        checked += 1
        total = con.execute(
            "SELECT COUNT(*) FROM messages WHERE from_user_id=?", (tid,)).fetchone()[0]
        if total == 0:
            orphans.append({'check': 'C3', 'name': person['name'], 'telegram_id': tid})
            continue
        rows = con.execute(
            "SELECT from_name, COUNT(*) c FROM messages "
            "WHERE from_user_id=? AND from_name IS NOT NULL "
            "GROUP BY from_name ORDER BY c DESC", (tid,)).fetchall()
        if not rows:
            continue
        # Compare against EVERY display name the id has used, not just the modal one:
        # a person can post mostly under a nickname ("Leo") and rarely under their
        # full name ("Nikita Barsov"), which is legitimate.
        candidates = [person['name']] + (person.get('name_variants') or [])
        best, best_name = 0.0, rows[0][0]
        for from_name, _ in rows:
            for cand in candidates:
                r = SequenceMatcher(None, from_name.lower(), cand.lower()).ratio()
                if tokens(from_name) & tokens(cand):
                    r = max(r, NAME_SIM_THRESHOLD)
                if r > best:
                    best, best_name = r, from_name
        if best < NAME_SIM_THRESHOLD:
            mismatches.append({
                'check': 'C2', 'name': person['name'], 'telegram_id': tid,
                'modal_from_name': rows[0][0], 'messages': total,
                'similarity': round(best, 2),
            })
    con.close()
    return mismatches, orphans, checked


def check_frequency_vs_id(people, telegram_db, layer_floor):
    """C5 — stated frequency implausible for the messages the telegram_id actually has.

    This is the check that catches a wrong-but-present id when the name checks cannot:
    if `name_variants` has been contaminated with the OTHER person's label (which is how
    such a bug hides), C2 passes. Volume does not lie — an `affinity_50` entry whose id
    has one lifetime message is pointing at the wrong person.
    """
    if not Path(telegram_db).exists():
        return []          # no messages, so no volume to call implausible
    con = sqlite3.connect(f"file:{telegram_db}?mode=ro", uri=True)
    out = []
    for person in people:
        tid = person.get('telegram_id')
        if not tid:
            continue
        # Scope is "has a telegram_id", never "declares telegram in `sources`".
        # Gating on a self-declared field lets an entry evade the check by getting
        # that field wrong, which is the same class of defect C5 exists to catch:
        # an entry with real traffic and no `telegram` token would be invisible.
        lifetime = con.execute(
            "SELECT COUNT(*) FROM messages WHERE from_user_id=?", (tid,)).fetchone()[0]
        layer = person.get('dunbar_layer')
        floor = layer_floor.get(layer)
        if floor is not None and lifetime < floor:
            out.append({
                'check': 'C5', 'name': person['name'], 'telegram_id': tid,
                'dunbar_layer': layer, 'lifetime_messages': lifetime,
                'expected_min': floor, 'stated_frequency': person.get('frequency'),
            })
    con.close()
    return out


def check_intra_duplicates(people):
    """C4 — same email/phone listed twice inside one entry."""
    out = []
    for person in people:
        emails = [e.lower() for e in (person.get('emails') or [])]
        phones = [p for p in (norm_phone(q) for q in (person.get('phones') or [])) if p]
        for field, values in (('emails', emails), ('phones', phones)):
            if len(values) != len(set(values)):
                out.append({'check': 'C4', 'name': person['name'], 'field': field,
                            'repeats': len(values) - len(set(values))})
    return out


def check_name_labels(people):
    """C6 — one person split across two entries, seen from the NAME index.

    C1 indexes telegram_id/email/phone only. The failure mode it cannot see is a split:
    a rich entry that owns all the keys, plus a key-less `sources: ["user-memory"]` stub
    created from a milestone mention. Two distinct name strings (E11 clean), no shared
    key (C1-C5 clean) — and the file is nonetheless asserting the same person twice.

    Three grades, because a uniform index over every label is useless in both directions:

      (b) duplicate_person   — a name_variant exactly equal to ANOTHER entry's canonical
                               `name`. This is not a nickname collision, it is the file
                               declaring "these two rows are one person" while keeping
                               both rows. Highest grade. Defect.
      (a) label_collision    — any other multi-token label claimed by >=2 entries.
                               Defect.
      (c) nickname_ambiguity — a bare single-token label claimed by >=2 entries
                               ('саша' across several Alexanders).
                               Ordinary and expected; ADVISORY only, like C4. Never
                               fails --strict.

    PRE-MERGE HAZARD REPORT, NEVER A MERGER. This check must not fold entries together:
    the moment a merge is applied one of the two claimants is gone and the evidence that
    a split ever existed is destroyed — so a split goes undetected. Surface them; a human decides.

    Concrete downstream path this guards: refresh_people.py::find_surname_matches
    proposes telegram_ids for key-less entries by surname LIKE. The key-less
    "Leopold Orlenko" stub is exactly such an entry, and the surname it would match
    on is the one "Leo Orlenko" already owns — a loaded gun that only stays loaded
    because nothing flagged the split first.
    """
    canonical = {}
    for i, person in enumerate(people):
        label = norm_label(person.get('name') or '')
        if label:
            canonical.setdefault(label, set()).add(i)

    index = {}
    for i, person in enumerate(people):
        labels = [person.get('name') or ''] + (person.get('name_variants') or [])
        for raw in labels:
            label = norm_label(raw or '')
            if label:
                index.setdefault(label, set()).add(i)

    # (b) a name_variant that IS another entry's canonical name
    duplicate_person = {}
    for i, person in enumerate(people):
        for raw in (person.get('name_variants') or []):
            label = norm_label(raw or '')
            for j in canonical.get(label, set()) - {i}:
                duplicate_person.setdefault(label, set()).update({i, j})

    out = []
    for label, owners in sorted(index.items()):
        if len(owners) < 2:
            continue
        if label in duplicate_person:
            grade, advisory = 'duplicate_person', False
        elif len(label.split()) > 1:
            grade, advisory = 'label_collision', False
        else:
            grade, advisory = 'nickname_ambiguity', True
        out.append({
            'check': 'C6', 'grade': grade, 'label': label, 'advisory': advisory,
            'names': sorted(people[i]['name'] for i in sorted(owners)),
        })
    return out


C7_MIN_MESSAGES = 50


def check_unregistered_peers(people, telegram_db, min_messages=C7_MIN_MESSAGES,
                             self_name=None):
    """C7 - a 1:1 chat peer with real volume that no entry claims.

    Every other check here starts from `people[]` and asks whether an entry's keys
    are right. None of them can see the opposite defect: a person with substantial
    direct contact who has no entry at all. E3, E4 and E18 have the same blind spot
    by construction - they validate fields on entries that exist.

    Direction matters. A wrong key corrupts a match; a missing entry silently
    shrinks the relationship map, and a `people_involved` ref can never be written
    for someone the file does not know. Advisory, not blocking: a peer may be a bot,
    a shop or a one-off counterparty, and deciding which is a judgement.
    """
    if not Path(telegram_db).exists():
        return []
    known = set()
    for person in people:
        known.update(telegram_ids(person))
    con = sqlite3.connect(f"file:{telegram_db}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode('utf-8', 'replace')
    self_ids = set()
    if self_name:
        self_ids = {r[0] for r in con.execute(
            "select from_user_id from messages where from_name = ? "
            "and from_user_id is not null group by from_user_id "
            "order by count(*) desc limit 1", (self_name,))}
    rows = con.execute(
        """select m.from_user_id,
                  coalesce(nullif(max(m.from_name), ''), ''),
                  count(*),
                  min(substr(m.date, 1, 10)),
                  max(substr(m.date, 1, 10))
             from messages m join chats c on c.id = m.chat_id
            where c.type = 'personal_chat' and m.from_user_id is not null
            group by m.from_user_id
           having count(*) >= ?""", (min_messages,)).fetchall()
    con.close()
    found = []
    for uid, name, count, first, last in rows:
        if uid in self_ids or int(uid) in known:
            continue
        found.append({'check': 'C7', 'advisory': True, 'telegram_id': int(uid),
                      'from_name': name, 'messages': count,
                      'first_message': first, 'last_message': last})
    return sorted(found, key=lambda r: -r['messages'])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--people', default=str(paths.PEOPLE))
    ap.add_argument('--telegram', default='sources/telegram.db')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--strict', action='store_true',
                    help='exit 1 if any C1-C3/C5/C6 identity defect is found')
    ap.add_argument('--self-check', action='store_true',
                    help='run assertions on the identity primitives and exit')
    ap.add_argument('--self-name', default=None,
                    help="the account owner's display name in the corpus, so C7 can "
                         "exclude their own id from the unregistered-peer list")
    args = ap.parse_args()

    if args.self_check:
        _self_check()
        return 0

    people = paths.load_json(args.people)['people']
    collisions = check_collisions(people)
    mismatches, orphans, checked = check_telegram_ids(people, args.telegram)
    intra = check_intra_duplicates(people)
    implausible = check_frequency_vs_id(people, args.telegram, LAYER_LIFETIME_FLOOR)
    name_labels = check_name_labels(people)
    dup_person = [r for r in name_labels if r['grade'] == 'duplicate_person']
    label_coll = [r for r in name_labels if r['grade'] == 'label_collision']
    nick_amb = [r for r in name_labels if r['grade'] == 'nickname_ambiguity']
    unregistered = check_unregistered_peers(people, args.telegram,
                                           self_name=args.self_name)

    defects = (len(collisions) + len(mismatches) + len(orphans) + len(implausible)
               + len(dup_person) + len(label_coll))
    result = {
        'people_total': len(people),
        'with_telegram_id': checked,
        'C1_cross_entry_collision': collisions,
        'C2_id_name_mismatch': mismatches,
        'C3_orphan_telegram_id': orphans,
        'C4_intra_entry_duplicate': intra,
        'C5_layer_volume_implausible': implausible,
        'C6_duplicate_person': dup_person,
        'C6_label_collision': label_coll,
        'C6_nickname_ambiguity': nick_amb,
        'C7_unregistered_peer': unregistered,
        'identity_defects': defects,
        'status': 'PASS' if defects == 0 else 'FAIL',
    }

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if checked is None:
            print(f"people={len(people)}  C2/C3/C5 SKIPPED — no corpus at {args.telegram}")
        else:
            print(f"people={len(people)}  with telegram_id={checked}")
        print(f"C1 cross-entry key collisions : {len(collisions)}")
        for c in collisions:
            print(f"     {c['key']}={c['value']} -> {c['names']}")
        print(f"C2 telegram_id/name mismatches: {len(mismatches)}")
        for m in mismatches:
            print(f"     {m['name']!r} id={m['telegram_id']} "
                  f"modal={m['modal_from_name']!r} msgs={m['messages']} sim={m['similarity']}")
        print(f"C3 orphan telegram_ids        : {len(orphans)}")
        for o in orphans:
            print(f"     {o['name']!r} id={o['telegram_id']} (0 messages)")
        print(f"C5 layer/volume implausible   : {len(implausible)}")
        for f in implausible:
            print(f"     {f['name']!r} id={f['telegram_id']} layer={f['dunbar_layer']} "
                  f"lifetime_msgs={f['lifetime_messages']} (< {f['expected_min']}) "
                  f"stated_frequency={f['stated_frequency']}")
        print(f"C6 duplicate-person assertions: {len(dup_person)}")
        for d in dup_person:
            print(f"     {d['label']!r} is a name_variant of one entry AND the name of "
                  f"another -> {d['names']}")
        print(f"C6 multi-token label collisions: {len(label_coll)}")
        for d in label_coll:
            print(f"     {d['label']!r} -> {d['names']}")
        print(f"C4 intra-entry dup values     : {len(intra)} (hygiene)")
        print(f"C6 bare-token label ambiguity : {len(nick_amb)} (hygiene/advisory)")
        for d in nick_amb:
            print(f"     {d['label']!r} -> {d['names']}")
        print(f"C7 unregistered 1:1 peers     : {len(unregistered)} "
              f"(hygiene/advisory, >={C7_MIN_MESSAGES} msgs)")
        for u in unregistered[:15]:
            print(f"     id={u['telegram_id']} {u['from_name']!r} msgs={u['messages']} "
                  f"{u['first_message']}..{u['last_message']}")
        if len(unregistered) > 15:
            print(f"     ... and {len(unregistered) - 15} more")
        print("\nC6 is a pre-merge hazard report — review each pair by hand, never auto-merge.")
        print("C7 is the one check that looks for a person who is missing rather than "
              "mis-keyed; a bot or a shop is a legitimate absence, so it never blocks.")
        print(f"\nidentity_defects={defects}  {result['status']}")

    if args.strict and defects:
        sys.exit(1)


if __name__ == '__main__':
    main()
