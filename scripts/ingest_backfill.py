#!/usr/bin/env python3
"""Validate and write a batch of backfilled milestones returned by extraction agents.

Agents return data, never files: the profile JSONs are written here, once, by one
process. Concurrent writers to `history.json` is how a run loses entries.

Everything an agent can get wrong is checked BEFORE anything is written, and the
run aborts on the first defect rather than writing a partial batch:

  - unknown or missing `category` / `verification_level` (gates E12, E13)
  - missing or over-cap `source_text` (gate E1)
  - `source` parts outside the enum (gate E19)
  - a `source_text` whose rowid citation does not exist in emails.db, or whose
    quote is not actually in that row's body — the check the agent cannot mark
    its own homework on
  - a date outside the requested month
  - an id colliding with history or with the batch (gate E16)
  - a near-duplicate of a milestone already in the file

Input is one or more agent JSON files of the shape
{"month": "YYYY-MM", "milestones": [...]}.

    python3 scripts/ingest_backfill.py "$JOBS"/backfill_2013_*.json
    python3 scripts/ingest_backfill.py --write "$JOBS"/backfill_2013_*.json
"""

from __future__ import annotations

import argparse
import difflib
import importlib.util
import json
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
HISTORY = paths.HISTORY
PEOPLE = paths.PEOPLE


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"_ing_{name}", SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


gates = _load("extract_gates")
mids = _load("milestone_ids")

REQUIRED = ("date", "event", "category", "impact", "source", "source_text",
            "verification_level")
# A citation names its own corpus. Each entry maps the db filename to the table
# and the columns worth searching for the quote.
CORPORA = {
    "emails.db": ("emails", ("subject", "body")),
    "notes.db": ("notes", ("title", "content")),
    "telegram.db": ("messages", ("text",)),
    "whatsapp.db": ("messages", ("text",)),
    "social.db": ("posts", ("content",)),
    "usenet.db": ("messages", ("subject", "body")),
}
ROWID = re.compile(r"(\w+\.db):rowid=(\d+)")
# Provenance markers for material that has no local corpus row to cite, kept
# identical to `sample_citations.py` NON_DB so the writer and gate V13 agree about
# the same citation. A corpus can be stale rather than absent: `emails.db` ends
# where its export ends, so anything read live through the Gmail MCP is legitimately `source:
# emails` with a "(Gmail: ...)" citation — a legitimate shape — and demanding a rowid of it is a check no honest entry can
# satisfy, the same reason E9 never requires a quarter that does not exist.
NON_DB = re.compile(r"\((Google Calendar|Gmail|Timeline|Drive|Google Drive|user memory|"
                    r"user statement|session|calendar)", re.I)
# Quote-matching floor. The agent reformats whitespace and trims mid-sentence, so
# an exact substring test fails on honest quotes; this is loose enough for that
# and tight enough to catch a fabricated or mis-cited one.
QUOTE_RATIO = 0.55


def norm(s: str) -> str:
    """Collapse whitespace, and drop email reply markers.

    A decisive line often survives only inside a later reply, where the mail
    client has hard-wrapped it and prefixed every line with '>'. Collapsing
    whitespace alone leaves those '>' embedded mid-sentence, so an exact quote
    of the original text never matches its own carrier.
    """
    s = re.sub(r"(?m)^\s*>+\s?", " ", s or "")
    s = re.sub(r"\s>+\s", " ", s)
    return " ".join(s.split()).lower()


def quote_of(source_text: str) -> str:
    """The quoted part, with the trailing (<db>:rowid=N) suffix removed."""
    body = re.sub(r"\s*\(\w+\.db:rowid=\d+\)\s*$", "", source_text or "")
    return body.strip().strip('"').strip()


# Which `source` enum tokens are backed by a local corpus a quote can be checked
# against. The legacy per-platform tokens resolve to the DB their data was
# migrated into, so a historical citation stays checkable.
SOURCE_DB = {
    "emails": "emails.db", "telegram": "telegram.db", "whatsapp": "whatsapp.db",
    "notes": "notes.db", "obsidian": "notes.db", "usenet": "usenet.db",
    "social": "social.db", "instagram": "social.db", "vk": "social.db",
    "facebook": "social.db", "twitter": "social.db",
}


def check_citation(conns, source_text: str, source: str = "") -> str | None:
    """None when the quote verifies, or when there is no corpus to verify against.

    A rowid citation is demanded only of a milestone whose `source` names a
    corpus that exists locally. `timeline`, `drive`, `calendar`, `user-memory`,
    `session` and the rest have no DB to cite, so requiring a rowid of them is a
    check no conforming entry can satisfy — the same reason E9 never requires a
    quarter that does not exist and E10 skips a scope too small to score. The
    demand is also made specific: a milestone declaring `emails` must cite
    emails.db, not merely cite something.
    """
    want = {SOURCE_DB[p] for p in
            (x.strip() for x in re.split(r"[+,;]", source or ""))
            if p in SOURCE_DB}
    m = ROWID.search(source_text or "")
    if not m:
        if not want:
            return None  # non-DB provenance — nothing local to check
        if NON_DB.search(source_text or ""):
            return None  # read live (Gmail/Calendar/Drive) — no row exists to cite
        return (f"source names {', '.join(sorted(want))} but source_text carries "
                f"no rowid citation and no non-DB provenance marker")
    if want and m.group(1) not in want:
        return (f"source names {', '.join(sorted(want))} but the citation is "
                f"{m.group(1)}")
    db, rid = m.group(1), int(m.group(2))
    if db not in CORPORA:
        return f"unknown corpus {db!r} — not one of {sorted(CORPORA)}"
    conn = conns.get(db)
    if conn is None:
        return f"{db} is cited but not present under sources/"
    table, cols = CORPORA[db]
    row = conn.execute(f"select {', '.join(cols)} from {table} where rowid=?",
                       (rid,)).fetchone()
    if row is None:
        return f"rowid {rid} does not exist in {db}"
    haystack = norm(" ".join(c or "" for c in row))
    whole = norm(quote_of(source_text))
    if not whole:
        return "empty quote"
    # A quote may stitch several non-contiguous fragments with an ellipsis — the
    # form /fix-structure already uses. Each fragment must be found on its own;
    # testing the stitched string as one substring fails every honest one.
    fragments = [f for f in (norm(p) for p in re.split(r"\.\.\.|…", whole)) if f]
    for frag in fragments:
        if frag in haystack:
            continue
        # mojibake bodies and reflowed quotes need a fuzzy fallback
        best = difflib.SequenceMatcher(None, frag, haystack).find_longest_match(
            0, len(frag), 0, len(haystack))
        if best.size / len(frag) >= QUOTE_RATIO:
            continue
        return (f"quote not found in rowid {m.group(1)} "
                f"(fragment {frag[:60]!r}, longest common run {best.size}/{len(frag)} chars)")
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    history = paths.load_json(HISTORY)
    existing = history["milestones"]
    taken = {(m.get("id") or "").strip() for m in existing if m.get("id")}
    # Loaded here rather than in the write phase: a `people_involved` ref that
    # resolves to nobody is something an agent can get wrong, so it belongs with
    # the other pre-write checks. Resolving it only at back-reference time means
    # history.json has already been written by the time anyone finds out.
    people = paths.load_json(PEOPLE)
    by_pid = {p["id"]: p for p in people["people"] if p.get("id")}
    by_month_existing: dict[str, list[dict]] = {}
    for m in existing:
        by_month_existing.setdefault((m.get("date") or "")[:7], []).append(m)

    # One connection per corpus a citation may name; absent files stay unopened
    # and produce a named defect rather than a crash.
    conns = {}
    for db in CORPORA:
        path = ROOT / "sources" / db
        if path.exists():
            c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            c.text_factory = lambda b: b.decode("utf-8", "replace")
            conns[db] = c

    batch, errors, warnings = [], [], []
    for path in args.files:
        doc = json.loads(path.read_text(encoding="utf-8"))
        month = doc["month"]
        for i, m in enumerate(doc.get("milestones") or []):
            where = f"{path.name}[{i}] {m.get('date')} {(m.get('event') or '')[:50]}"
            for f in REQUIRED:
                if not (m.get(f) or "").strip():
                    errors.append(f"{where}: missing {f}")
            if not (m.get("date") or "").startswith(month):
                errors.append(f"{where}: date outside {month}")
            if m.get("category") not in gates.VALID_CATEGORIES:
                errors.append(f"{where}: bad category {m.get('category')!r}")
            if m.get("verification_level") not in gates.VALID_VL:
                errors.append(f"{where}: bad verification_level {m.get('verification_level')!r}")
            st = m.get("source_text") or ""
            if len(st) > gates.SOURCE_TEXT_CAP:
                errors.append(f"{where}: source_text {len(st)} chars > {gates.SOURCE_TEXT_CAP}")
            for part in (p.strip() for p in gates.SOURCE_SPLIT.split(m.get("source") or "")):
                if part and part not in gates.VALID_SOURCES:
                    errors.append(f"{where}: source part {part!r} outside enum")
            problem = check_citation(conns, st, m.get("source") or "")
            if problem:
                errors.append(f"{where}: {problem}")
            # near-duplicate against what is already on file for that month
            for old in by_month_existing.get(m.get("date", "")[:7], []):
                r = difflib.SequenceMatcher(None, norm(m.get("event")),
                                            norm(old.get("event"))).ratio()
                if r > 0.75:
                    errors.append(f"{where}: duplicates existing {old['id']} (sim {r:.2f})")
                elif r > 0.55:
                    warnings.append(f"{where}: similar to {old['id']} (sim {r:.2f})")
            # `people_involved` is normalised to the {id, name} ref shape here,
            # from whichever form the agent used. Writing a bare id string
            # through verbatim produces a ref that resolves to nobody and
            # carries no back-reference, and gate E17 is then the only thing
            # that notices — after the write. The display name is always taken
            # from people.json rather than from the agent, so it cannot drift.
            refs, bad = [], []
            for r in m.get("people_involved") or []:
                pid = r.get("id") if isinstance(r, dict) else (r if isinstance(r, str) else None)
                if not pid or pid not in by_pid:
                    bad.append(r)
                    continue
                refs.append({"id": pid, "name": by_pid[pid]["name"]})
            if bad:
                errors.append(f"{where}: people_involved ref(s) resolve to no "
                              f"people.json id: {bad!r}")
            m["people_involved"] = refs
            batch.append(m)

    for w in warnings:
        print(f"  ~ {w}")
    if errors:
        print(f"\n{len(errors)} defect(s) — nothing written:")
        for e in errors:
            print(f"  ! {e}")
        return 1

    for m in batch:
        m["id"] = mids.make_id(m, taken)

    months = sorted({m["date"][:7] for m in batch})
    print(f"{len(batch)} milestones across {len(months)} month(s): {', '.join(months)}")
    for mo in months:
        rows = [m for m in batch if m["date"].startswith(mo)]
        old = by_month_existing.get(mo, [])
        days = len({m["date"] for m in rows} | {m["date"] for m in old})
        print(f"  {mo}: +{len(rows)} (was {len(old)}) -> {len(rows)+len(old)} over {days} days")
    # Name the corpora actually consulted. A fixed "emails.db" reads as a claim
    # that the batch was checked against a corpus it may never have touched, and
    # a verification message that overstates its own scope is worse than none.
    checked = sorted({ROWID.search(m.get("source_text") or "").group(1)
                      for m in batch if ROWID.search(m.get("source_text") or "")})
    print(f"citations verified against {', '.join(checked) if checked else 'no DB corpus (non-DB provenance)'};"
          f" categories, levels, sources and caps clean")

    if not args.write:
        print("\npreview only — rerun with --write to apply")
        return 0

    history["milestones"].extend(batch)
    history["milestones"].sort(key=lambda m: gates._date_key(m.get("date", "")))
    HISTORY.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")

    # Close the other half of the bidirectional link. `people_involved` and
    # `shared_events` are one invariant, not two fields: writing a milestone that
    # names a person without adding the milestone's id to that person's
    # `shared_events` leaves a forward-only edge, which is exactly what gates E17
    # and V12 fail on. The repair is additive and idempotent, per
    # docs/people-schema.md -> Cross-References.
    # Every ref is already normalised and resolved — an unresolvable one aborted
    # the batch above — so this pass only has to append the back-reference.
    added = 0
    for m in batch:
        for ref in m["people_involved"]:
            se = by_pid[ref["id"]].setdefault("shared_events", [])
            if m["id"] not in se:
                se.append(m["id"])
                added += 1
    if added:
        PEOPLE.write_text(json.dumps(people, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")

    print(f"\nwrote {len(batch)}; milestones[] now {len(history['milestones'])}; "
          f"shared_events back-references added {added}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
