#!/usr/bin/env python3
"""Refresh people.json from primary sources (telegram, emails).

Drift problem this addresses:
  people.json records carry stale `last_contact` and `frequency` values because
  they were set at extraction time and never refreshed. The mechanical refresh
  here re-reads each record's primary source and updates objective fields.

What it does NOT do:
  Does NOT auto-promote dunbar_layer based on frequency. Layer assignment
  requires "emotional depth" / "meaningful exchanges" per schema — group-chat
  message volume alone is not a closeness signal (heavy work-chat noise).

Phases:
  1. For records carrying any Telegram id — `telegram_id` plus every entry in
     `telegram_ids`, aggregated, since one person can hold several accounts: refresh
     last_contact and frequency (12-month count from primary source). Detect
     dormant-with-activity (structural break).
  2. For records with no Telegram id but emails: refresh last_contact and frequency
     from emails.db. Addresses are PARSED out of the RFC-5322 columns, never compared
     with `IN` — see build_email_index. Same dormant carve-out as phase 1.
  3. Surname linker: for records with no Telegram id, try to match by surname
     against active telegram users — surface high-confidence links for review.

Usage:
  python3 _meta/scripts/refresh_people.py --dry-run     # preview changes
  python3 _meta/scripts/refresh_people.py --apply       # write changes
  python3 _meta/scripts/refresh_people.py --link-surnames  # surface surname matches

Backups:
  --apply writes a timestamped backup to /tmp/people.json.bak.<timestamp>
"""

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TG_DB = ROOT / 'sources' / 'telegram.db'
EMAILS_DB = ROOT / 'sources' / 'emails.db'

sys.path.insert(0, str(Path(__file__).resolve().parent))
from identity_check import telegram_ids  # noqa: E402

import paths  # noqa: E402

# Resolved through paths.py, never built from __file__: the profile directory is
# configurable and in the reference layout it is a sibling of this repository, so
# ROOT/'profile' names a file that installation does not have.
PEOPLE = paths.PEOPLE

# 12-month window: today minus 365 days (caller can override)
def default_window_start():
    today = datetime.utcnow()
    return f"{today.year - 1:04d}-{today.month:02d}-{today.day:02d}"


def layer_from_freq(freq):
    """Schema lower bounds (does NOT include emotional-depth check)."""
    if freq >= 52: return 'support_5'
    if freq >= 12: return 'sympathy_15'
    if freq >= 6: return 'affinity_50'
    if freq >= 1: return 'active_150'
    return 'acquaintances_500'


def refresh_telegram(data, tg_cur, window_start, dry_run=False):
    """Refresh last_contact + frequency for records with any Telegram id.

    A person can hold several accounts — `telegram_id` is the primary and
    `telegram_ids` the alternates. Both fields are aggregated: counting the primary
    alone undercounts `frequency` and can read a still-active person as dormant.
    """
    refreshed = []
    dormant_unlocks = []
    for person in data['people']:
        tg_id_list = telegram_ids(person)
        if not tg_id_list:
            continue
        marks = ','.join('?' * len(tg_id_list))
        tg_cur.execute(f"SELECT MAX(date) FROM messages WHERE from_user_id IN ({marks})",
                       tg_id_list)
        row = tg_cur.fetchone()
        tg_last_raw = row[0] if row else None
        tg_cur.execute(
            f"SELECT COUNT(*) FROM messages WHERE from_user_id IN ({marks}) AND date >= ?",
            (*tg_id_list, window_start))
        tg_12mo = tg_cur.fetchone()[0]
        if not tg_last_raw:
            continue
        tg_last = tg_last_raw[:10]
        pj_last = (person.get('last_contact') or '')[:10]
        pj_freq = person.get('frequency') or 0
        layer = person.get('dunbar_layer')
        changed = False
        if tg_last > pj_last:
            if not dry_run:
                person['last_contact'] = tg_last
            changed = True
        if layer == 'dormant':
            if tg_12mo > 0:
                # Structural break: dormant should be silent
                if not dry_run:
                    peak = pj_freq
                    person['dunbar_layer'] = 'acquaintances_500'
                    person['frequency'] = tg_12mo
                    if person.get('peak_layer') is None and peak:
                        person['peak_layer'] = layer_from_freq(peak)
                dormant_unlocks.append((person['name'], pj_freq, tg_12mo))
                changed = True
        else:
            if pj_freq != tg_12mo:
                if not dry_run:
                    person['frequency'] = tg_12mo
                changed = True
        if changed:
            refreshed.append({
                'name': person['name'],
                'pj_last': pj_last,
                'tg_last': tg_last,
                'pj_freq': pj_freq,
                'tg_12mo': tg_12mo,
            })
    return refreshed, dormant_unlocks


ANGLE_ADDR = re.compile(r'<([^>]*)>')


def parse_addresses(field):
    """Pull bare lowercase addresses out of one RFC-5322 sender/recipient column value.

    emails.db stores display-name-wrapped addresses (most senders contain '<'),
    and `recipient` holds the WHOLE comma-joined recipient list, sometimes with embedded
    newlines/tabs. Equality (`sender IN (?)`) therefore matches almost nothing — which is
    how phase 2 came to report "0 would-change" while checking nothing at all.

    Naive `LIKE '%addr%'` is the other wrong answer: it hits VERP/munged addresses that
    EMBED the target, e.g. `1axc..-ngozi+2Eo=example.com@bounce.example.net` matching
    ngozi.o@example.com. Splitting on commas and comparing whole parsed addresses is exact
    in both directions.
    """
    out = []
    if not field:
        return out
    for part in str(field).split(','):
        part = part.strip()
        angled = ANGLE_ADDR.findall(part)
        if angled:
            out.extend(a.strip().lower() for a in angled if a.strip())
        elif '@' in part:
            out.append(part.strip().lower())
    return out


def build_email_index(em_cur, window_start):
    """One pass over emails.db -> {address: last_date} and {address: count_in_window}.

    people.json addresses are already lowercased by normalize_contacts.py, so the index
    is lowercase on both sides.
    """
    last, count12 = {}, {}
    em_cur.execute("SELECT date_parsed, sender, recipient FROM emails")
    for date_parsed, sender, recipient in em_cur.fetchall():
        if not date_parsed:
            continue
        for addr in set(parse_addresses(sender)) | set(parse_addresses(recipient)):
            if addr not in last or date_parsed > last[addr]:
                last[addr] = date_parsed
            if date_parsed[:10] >= window_start:
                count12[addr] = count12.get(addr, 0) + 1
    return last, count12


def _month_index(date_str):
    return int(date_str[:4]) * 12 + int(date_str[5:7])


def refresh_emails(data, email_last, email_count12, dry_run=False):
    """Refresh last_contact + frequency for records sourced from emails (no telegram_id).

    Reports matched and unmatched SEPARATELY: "0 would-change" out of 0 matched means the
    query is broken, "0 would-change" out of 127 matched means the file is current, and
    the old phase 2 could not tell those two apart.
    """
    refreshed = []
    dormant_unlocks = []
    matched, unmatched = 0, 0
    for person in data['people']:
        if telegram_ids(person):
            continue
        if 'emails' not in (person.get('sources') or []):
            continue
        emails = [e.lower() for e in (person.get('emails') or [])]
        if not emails:
            continue
        hits = [e for e in emails if e in email_last]
        if not hits:
            unmatched += 1
            continue
        matched += 1
        last_email = max(email_last[e] for e in hits)
        em_12mo = sum(email_count12.get(e, 0) for e in emails)

        new_last = last_email[:10]
        pj_last = (person.get('last_contact') or '')[:10]
        pj_freq = person.get('frequency') or 0
        layer = person.get('dunbar_layer')
        last_changed = False
        freq_changed = False
        substantive = False
        if new_last > pj_last:
            if not dry_run:
                person['last_contact'] = new_last
            last_changed = True
            substantive = len(pj_last) < 7 or _month_index(new_last) - _month_index(pj_last) >= 1
        # Same dormant carve-out as phase 1: never lower a dormant entry's frequency.
        # A non-zero count on a dormant entry is a structural break — re-layer to
        # acquaintances_500 and preserve the old peak.
        if layer == 'dormant':
            if em_12mo > 0:
                if not dry_run:
                    peak = pj_freq
                    person['dunbar_layer'] = 'acquaintances_500'
                    person['frequency'] = em_12mo
                    if person.get('peak_layer') is None and peak:
                        person['peak_layer'] = layer_from_freq(peak)
                dormant_unlocks.append((person['name'], pj_freq, em_12mo))
                freq_changed = True
        elif pj_freq != em_12mo:
            if not dry_run:
                person['frequency'] = em_12mo
            freq_changed = True
        if last_changed or freq_changed:
            refreshed.append({
                'name': person['name'],
                'pj_last': pj_last,
                'new_last': new_last,
                'pj_freq': pj_freq,
                'em_12mo': em_12mo,
                'last_changed': last_changed,
                'freq_changed': freq_changed,
                'substantive': substantive,
            })
    return refreshed, dormant_unlocks, matched, unmatched


def extract_surnames(person):
    surnames = set()
    for nm in [person['name']] + (person.get('name_variants') or []):
        cleaned = re.sub(r'\(.*?\)', '', nm).strip()
        tokens = cleaned.split()
        if len(tokens) >= 2:
            sn = tokens[-1]
            if len(sn) >= 4:
                surnames.add(sn)
    return surnames


def find_surname_matches(data, tg_cur, window_start):
    """Surface candidates where pj holds no Telegram id at all but tg has a matching surname.

    Proposes only — never writes. That matters because a key-less entry can be the stub
    half of a person split across two rows, in which case the surname it matches on is
    one the OTHER row already owns. Run `identity_check.py` (check C6) before acting on
    anything here.
    """
    candidates = []
    for p in data['people']:
        if telegram_ids(p):
            continue
        surnames = extract_surnames(p)
        if not surnames:
            continue
        matches = []
        for sn in surnames:
            # Surnames here are overwhelmingly Cyrillic, and a bare LIKE is
            # case-SENSITIVE for them — SQLite folds ASCII only, so a stored
            # «Халворсен» would not match a display name capitalised differently
            # and the person would silently never get keyed. ulower() is
            # Python's Unicode-aware str.lower, registered on the connection.
            tg_cur.execute(
                "SELECT u.id, u.name FROM users u WHERE ulower(u.name) LIKE ulower(?) "
                "AND u.id < 7758000 "
                "AND EXISTS (SELECT 1 FROM messages WHERE from_user_id=u.id)",
                (f'%{sn}%',),
            )
            for tg_id, tg_name in tg_cur.fetchall():
                tg_cur.execute("SELECT MAX(date), COUNT(*) FROM messages WHERE from_user_id=?",
                               (tg_id,))
                last, total = tg_cur.fetchone()
                tg_cur.execute("SELECT COUNT(*) FROM messages WHERE from_user_id=? AND date >= ?",
                               (tg_id, window_start))
                f12 = tg_cur.fetchone()[0]
                # Only flag matches where the FULL name matches (high confidence)
                name_match = (tg_name or '').lower().replace('ё', 'е') == p['name'].lower().replace('ё', 'е')
                if total > 0 and name_match:
                    matches.append({
                        'tg_id': tg_id, 'tg_name': tg_name, 'last': last,
                        'total': total, 'f12': f12, 'surname': sn,
                    })
        if matches:
            candidates.append({
                'name': p['name'],
                'pj_last': p.get('last_contact'),
                'matches': matches,
            })
    return candidates


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true', help='Write changes to people.json')
    ap.add_argument('--dry-run', action='store_true', default=True, help='Preview only (default)')
    ap.add_argument('--link-surnames', action='store_true',
                    help='Surface surname-match candidates for records with no telegram_id')
    ap.add_argument('--window-start', default=None,
                    help='Override 12-month window start (YYYY-MM-DD). Defaults to today-365d.')
    args = ap.parse_args()

    dry_run = not args.apply
    window_start = args.window_start or default_window_start()

    data = paths.load_json(PEOPLE)
    tg = sqlite3.connect(f"file:{TG_DB}?mode=ro", uri=True); tg_cur = tg.cursor()
    # Unicode-aware case folding for SQL: stock SQLite's lower()/LIKE fold ASCII
    # only, which makes any Cyrillic comparison silently case-sensitive.
    tg.create_function("ulower", 1, lambda s: s.lower() if s else s)
    em = sqlite3.connect(f"file:{EMAILS_DB}?mode=ro", uri=True); em_cur = em.cursor()

    print(f"Window: {window_start} → today | Mode: {'APPLY' if not dry_run else 'DRY-RUN'}")
    print(f"Records: {len(data['people'])}\n")

    refreshed, unlocks = refresh_telegram(data, tg_cur, window_start, dry_run=dry_run)
    print(f"[Phase 1] Telegram refresh: {len(refreshed)} records would-change")
    if unlocks:
        print(f"  Dormant→acquaintances_500 unlocks: {len(unlocks)}")
        for name, peak, f12 in unlocks:
            print(f"    {name}: peak {peak} → 12mo {f12}")

    email_last, email_count12 = build_email_index(em_cur, window_start)
    email_refreshed, email_unlocks, em_matched, em_unmatched = refresh_emails(
        data, email_last, email_count12, dry_run=dry_run)
    last_changes = [r for r in email_refreshed if r['last_changed']]
    substantive = [r for r in email_refreshed if r['substantive']]
    freq_changes = [r for r in email_refreshed if r['freq_changed']]
    print(f"\n[Phase 2] Email refresh: {em_matched} matched, {em_unmatched} unmatched "
          f"(no address found in emails.db)")
    print(f"  {len(email_refreshed)} records would-change "
          f"({len(last_changes)} last_contact, {len(substantive)} of those substantive "
          f"(>=1 month drift), {len(freq_changes)} frequency)")
    if email_unlocks:
        print(f"  Dormant→acquaintances_500 unlocks: {len(email_unlocks)}")
        for name, peak, e12 in email_unlocks:
            print(f"    {name}: peak {peak} → 12mo {e12}")

    if args.link_surnames:
        candidates = find_surname_matches(data, tg_cur, window_start)
        print(f"\n[Phase 3] Surname linker: {len(candidates)} high-confidence matches")
        for c in candidates:
            for m in c['matches']:
                print(f"  {c['name']:<35} → tg_id {m['tg_id']} ({m['tg_name']}), "
                      f"last {m['last'][:10] if m['last'] else '?'}, 12mo {m['f12']}")
        print("\n  (Surname matches are NOT auto-applied — review and link manually)")

    if args.apply:
        # Backup
        ts = datetime.utcnow().strftime('%Y%m%dT%H%M%S')
        backup = Path(f'/tmp/people.json.bak.{ts}')
        backup.write_text(json.dumps(json.loads(PEOPLE.read_text()), indent=2, ensure_ascii=False))
        print(f"\nBackup: {backup}")
        PEOPLE.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        # Validate
        json.loads(PEOPLE.read_text())
        print(f"✓ Wrote {PEOPLE} ({len(data['people'])} entries, JSON valid)")
    else:
        print("\nDRY-RUN. Pass --apply to write changes.")


if __name__ == '__main__':
    main()
