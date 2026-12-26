#!/usr/bin/env python3
"""Normalize `phones` and `emails` in profile/people.json to canonical form.

Canonical phone form is E.164 (`+` followed by digits only), as specified in
docs/people-schema.md. Canonical email form is stripped + lowercased.

Normalization is LOSSLESS by construction: values that cannot be confidently
normalized are left untouched and REPORTED, never dropped or guessed at.

Phone rules, applied in order to the digit-only form:
  1. leading `00`  -> dropped. `+00` is not valid E.164; it is an export artefact
     (international dialling prefix pasted in front of an already-complete number),
     e.g. `+0016505550142` -> `+16505550142`, `+00442079460000` -> `+442079460000`.
     No country code begins with 0, so this can never eat a real digit.
  2. a domestic number (trunk prefix, national length) -> country code + rest,
     per trunk_prefix / country_code / national_length in corpus.toml.
  3. prepend `+`.
Anything outside 10-15 digits after that is left as-is and reported.

Email rules:
  1. split on the ` ::: ` merge separator (fix-structure packs multiple values
     into one string this way) into separate array entries
  2. strip + lowercase
  3. values that are not addresses are left in place and reported for manual
     routing (e.g. a Facebook handle belongs in the `facebook` field)

De-duplication preserves first-seen order, so the primary value stays first.

Usage:
  python3 scripts/normalize_contacts.py            # dry run, show the diff
  python3 scripts/normalize_contacts.py --apply    # write the file
  python3 scripts/normalize_contacts.py --json
"""
import argparse
import json
import re
import sys

from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$')
MERGE_SEP = ':::'


def normalize_phone(raw):
    """Return (canonical, reason_if_unnormalized)."""
    digits = re.sub(r'\D', '', str(raw))
    if not digits:
        return None, 'no digits'
    if digits.startswith('00'):
        digits = digits[2:]
    trunk = paths.CORPUS['trunk_prefix']
    if trunk and len(digits) == paths.CORPUS['national_length'] and digits.startswith(trunk):
        digits = paths.CORPUS['country_code'] + digits[len(trunk):]
    if not 10 <= len(digits) <= 15:
        return None, f'implausible length {len(digits)}'
    return '+' + digits, None


def dedupe(seq):
    seen, out = set(), []
    for v in seq:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


def normalize_person(person):
    """Mutate a person dict. Return (phone_changes, email_changes, unresolved)."""
    pch, ech, unresolved = [], [], []

    raw_phones = person.get('phones') or []
    new_phones = []
    for raw in raw_phones:
        canon, why = normalize_phone(raw)
        if canon is None:
            new_phones.append(raw)
            unresolved.append({'name': person['name'], 'field': 'phones',
                               'value': raw, 'reason': why})
        else:
            new_phones.append(canon)
            if canon != raw:
                pch.append((raw, canon))
    new_phones = dedupe(new_phones)
    if new_phones != raw_phones:
        person['phones'] = new_phones

    raw_emails = person.get('emails') or []
    new_emails = []
    for raw in raw_emails:
        parts = [p.strip() for p in str(raw).split(MERGE_SEP)] if MERGE_SEP in str(raw) else [str(raw).strip()]
        for part in parts:
            if not part:
                continue
            low = part.lower()
            if EMAIL_RE.match(low):
                new_emails.append(low)
                if low != raw:
                    ech.append((raw, low))
            else:
                new_emails.append(part)
                unresolved.append({'name': person['name'], 'field': 'emails',
                                   'value': part, 'reason': 'not an email address'})
    new_emails = dedupe(new_emails)
    if new_emails != raw_emails:
        person['emails'] = new_emails

    return pch, ech, unresolved


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--people', default=str(paths.PEOPLE))
    ap.add_argument('--apply', action='store_true', help='write changes (default: dry run)')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()

    data = paths.load_json(args.people)
    people = data['people']

    before_p = sum(len(x.get('phones') or []) for x in people)
    before_e = sum(len(x.get('emails') or []) for x in people)

    all_p, all_e, unresolved = [], [], []
    touched = 0
    for person in people:
        pch, ech, unres = normalize_person(person)
        if pch or ech:
            touched += 1
        all_p += pch
        all_e += ech
        unresolved += unres

    after_p = sum(len(x.get('phones') or []) for x in people)
    after_e = sum(len(x.get('emails') or []) for x in people)

    result = {
        'people_touched': touched,
        'phones': {'before': before_p, 'after': after_p, 'reformatted': len(all_p),
                   'collapsed': before_p - after_p},
        'emails': {'before': before_e, 'after': after_e, 'reformatted': len(all_e),
                   'net_change': after_e - before_e},
        'unresolved': unresolved,
        'applied': bool(args.apply),
    }

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"people touched: {touched}")
        print(f"phones: {before_p} -> {after_p}  ({len(all_p)} reformatted, "
              f"{before_p - after_p} duplicates collapsed)")
        print(f"emails: {before_e} -> {after_e}  ({len(all_e)} reformatted)")
        if all_p[:8]:
            print("  sample phone reformats:")
            for a, b in all_p[:8]:
                print(f"    {a!r} -> {b!r}")
        print(f"\nunresolved (left untouched, need manual routing): {len(unresolved)}")
        for u in unresolved:
            print(f"    {u['name']:32} {u['field']}: {u['value']!r}  [{u['reason']}]")
        print("\nDRY RUN — pass --apply to write." if not args.apply else "\nWRITTEN.")

    if args.apply:
        with open(args.people, 'w') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write('\n')

    return 0


if __name__ == '__main__':
    sys.exit(main())
