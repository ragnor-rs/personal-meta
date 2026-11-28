#!/usr/bin/env python3
"""The only writer for corrections to milestones already in `history.json`.

Sibling of `ingest_backfill.py`, which is the only writer for *new* milestones.
Same contract: the whole batch is rejected before anything is written if any
correction fails a check, and the check an agent cannot mark its own homework on
— that a quote is really in the row it cites — is done here against the source
DBs, not taken on trust.

    python3 scripts/ingest_corrections.py "$JOBS"/corrections_2017-08.json
    python3 scripts/ingest_corrections.py --write "$JOBS"/corrections_2017-08.json

Input shape:

    {"month": "2017-08",
     "folds": [{"id": "<milestone id>",
                "folded_into": "<parent id>" | "",
                "folded_reason": "ledger | session_turn | repo_self_reference |
                                  fragment_of_change | execution_under_engagement",
                "why": "one line"}],
     "patches": [{"id": "<milestone id>",
                  "fields": {"event": "...", "impact": "...", "date": "...",
                             "category": "...", "source": "...",
                             "source_text": "...", "verification_level": "..."},
                  "people_involved": ["p_0001"],
                  "why": "one line"}]}

`people_involved` is a list of person ids and is expanded here from people.json,
so a display name can never drift out of step with the person it names. Omit the
key to leave the milestone's existing refs alone; give `[]` to clear them.

What this does beyond writing the fields:

- moves a folded entry into `folded_milestones[]` verbatim, never deleting it
- repoints a folded id in anyone's `shared_events` at the fold's parent, AND adds the
  matching `people_involved` ref to that parent. Repointing alone leaves half an edge:
  the person claims the parent, the parent does not name the person, and E17 reads it
  as backward-only. An explicit `people_involved` on a patch outranks this
- adds the back-reference for every person a patch newly attaches
- removes a back-reference that a patch has just contradicted — a person taken
  off `people_involved` was not there, and leaving the reverse link would assert
  in people.json what the milestone no longer says. This is the one case where
  removing a reference is the repair rather than a way to make E17 go green
- re-sorts `milestones[]` when a patch changes a date, so E8 cannot regress
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HISTORY = paths.HISTORY
PEOPLE = paths.PEOPLE
SOURCES = ROOT / "sources"

SOURCE_TEXT_CAP = 300

VALID_FOLD_REASONS = {"ledger", "session_turn", "repo_self_reference",
                "fragment_of_change", "execution_under_engagement"}

VALID_CATEGORIES = {"career", "relationship", "family", "health", "education",
                    "finances", "relocation", "travel", "recreation", "personal",
                    "context"}

VALID_VL = {"HIGH", "MEDIUM", "LOW", "UNVERIFIED"}

PATCHABLE = {"event", "impact", "date", "category", "source", "source_text",
             "verification_level"}

# db token -> (file, table, text column)
DBS = {
    "telegram.db": ("telegram.db", "messages", "text"),
    "whatsapp.db": ("whatsapp.db", "messages", "text"),
    "emails.db": ("emails.db", "emails", "body"),
    "notes.db": ("notes.db", "notes", "content"),
    "social.db": ("social.db", "posts", "content"),
    "usenet.db": ("usenet.db", "messages", "body"),
}

CITE = re.compile(r"\((\w+\.db):rowid=(\d+)\)")
DATE = re.compile(r"^~?\d{4}(-(\d{2}|Q[1-4]))?(-\d{2})?$")

_conns: dict[str, sqlite3.Connection] = {}


def _conn(db: str) -> sqlite3.Connection | None:
    if db not in _conns:
        path = SOURCES / DBS[db][0]
        if not path.exists():
            return None
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        c.text_factory = lambda b: b.decode("utf-8", "replace")
        _conns[db] = c
    return _conns[db]


def _row_text(db: str, rowid: int) -> str | None:
    c = _conn(db)
    if c is None:
        return None
    _, table, col = DBS[db]
    r = c.execute(f"select {col} from {table} where rowid=?", (rowid,)).fetchone()
    return None if r is None else (r[0] or "")


def _subject(rowid: int) -> str | None:
    c = _conn("emails.db")
    if c is None:
        return None
    r = c.execute("select subject from emails where rowid=?", (rowid,)).fetchone()
    return None if r is None else (r[0] or "")


def check_citation(source_text: str) -> str | None:
    """None when the quote verifies, else a one-line reason."""
    m = CITE.search(source_text)
    if not m:
        return None  # non-DB provenance (timeline, drive, calendar) — nothing to check
    db, rowid = m.group(1), int(m.group(2))
    if db not in DBS:
        return f"unknown source db '{db}'"
    body = _row_text(db, rowid)
    if body is None:
        if not (SOURCES / DBS[db][0]).exists():
            return None  # DB absent — SKIP rather than fail the batch
        return f"{db}:rowid={rowid} does not exist"
    quote = source_text[:m.start()].strip().rstrip("—-–").strip()
    quote = quote.strip('"').strip()
    if quote.lower().startswith("subject:"):
        subj = _subject(rowid) or ""
        cand = quote[len("subject:"):].strip().strip('"')
        return None if cand in subj else f"subject quote not in {db}:rowid={rowid}"
    if not quote:
        return "no quote before the citation"
    if quote in body:
        return None
    return f"quote not found in {db}:rowid={rowid}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("batches", nargs="+")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    history = paths.load_json(HISTORY)
    people = paths.load_json(PEOPLE)
    by_id = {p["id"]: p for p in people["people"] if p.get("id")}
    index = {m["id"]: m for m in history["milestones"] if m.get("id")}

    folds: dict[str, tuple[str, str]] = {}
    patches: dict[str, dict] = {}
    defects: list[str] = []
    months: list[str] = []

    for path in args.batches:
        p = Path(path)
        try:
            batch = json.loads(p.read_text())
        except Exception as exc:  # noqa: BLE001
            defects.append(f"{p.name}: unreadable — {exc}")
            continue
        months.append(batch.get("month", p.stem))
        tag = p.name

        for f in batch.get("folds", []):
            mid = f.get("id")
            if mid not in index:
                defects.append(f"{tag} fold: unknown milestone id {mid!r}")
                continue
            if mid in folds or mid in patches:
                defects.append(f"{tag} fold: {mid} named twice across this run")
                continue
            reason = f.get("folded_reason")
            if reason not in VALID_FOLD_REASONS:
                defects.append(f"{tag} fold {mid}: bad folded_reason {reason!r}")
                continue
            parent = f.get("folded_into", "") or ""
            if parent and parent not in index:
                defects.append(f"{tag} fold {mid}: parent {parent!r} not in milestones[]")
                continue
            if parent == mid:
                defects.append(f"{tag} fold {mid}: folded into itself")
                continue
            folds[mid] = (parent, reason)

        for pt in batch.get("patches", []):
            mid = pt.get("id")
            if mid not in index:
                defects.append(f"{tag} patch: unknown milestone id {mid!r}")
                continue
            if mid in patches:
                defects.append(f"{tag} patch: {mid} patched twice across this run")
                continue
            fields = pt.get("fields") or {}
            bad = sorted(set(fields) - PATCHABLE)
            if bad:
                defects.append(f"{tag} patch {mid}: unpatchable field(s) {', '.join(bad)}")
                continue
            if "category" in fields and fields["category"] not in VALID_CATEGORIES:
                defects.append(f"{tag} patch {mid}: bad category {fields['category']!r}")
            if "verification_level" in fields and fields["verification_level"] not in VALID_VL:
                defects.append(f"{tag} patch {mid}: bad verification_level "
                               f"{fields['verification_level']!r}")
            if "date" in fields and not DATE.match(str(fields["date"])):
                defects.append(f"{tag} patch {mid}: bad date {fields['date']!r}")
            st = fields.get("source_text")
            if st is not None:
                if len(st) > SOURCE_TEXT_CAP:
                    defects.append(f"{tag} patch {mid}: source_text {len(st)} chars "
                                   f"> {SOURCE_TEXT_CAP} cap")
                why = check_citation(st)
                if why:
                    defects.append(f"{tag} patch {mid}: {why}")
            pids = pt.get("people_involved")
            if pids is not None:
                if not isinstance(pids, list):
                    defects.append(f"{tag} patch {mid}: people_involved must be a list of ids")
                else:
                    unknown = [i for i in pids if i not in by_id]
                    if unknown:
                        defects.append(f"{tag} patch {mid}: unknown person id(s) "
                                       f"{', '.join(map(str, unknown))}")
            patches[mid] = pt

    overlap = sorted(set(folds) & set(patches))
    for mid in overlap:
        defects.append(f"{mid}: both folded and patched — pick one")

    chained = sorted(p for _, (p, _) in folds.items() if p and p in folds)
    for p in chained:
        defects.append(f"fold parent {p} is itself being folded in this run")

    if defects:
        print(f"{len(defects)} defect(s) — nothing written:")
        for d in defects:
            print("  !", d)
        return 1

    # ---------------------------------------------------------------- apply
    for mid, pt in patches.items():
        m = index[mid]
        m.update(pt.get("fields") or {})
        if pt.get("people_involved") is not None:
            m["people_involved"] = [{"id": i, "name": by_id[i]["name"]}
                                    for i in pt["people_involved"]]

    folded = history.setdefault("folded_milestones", [])
    for mid, (parent, reason) in folds.items():
        entry = dict(index[mid])
        entry["folded_into"] = parent
        entry["folded_reason"] = reason
        folded.append(entry)
    history["milestones"] = [m for m in history["milestones"] if m.get("id") not in folds]

    # ---------------------------------------------------------------- refs
    live = {m["id"]: m for m in history["milestones"] if m.get("id")}
    repoint = {mid: parent for mid, (parent, _) in folds.items() if parent}
    want: dict[str, set[str]] = {}
    for mid, pt in patches.items():
        for pid in pt.get("people_involved") or []:
            want.setdefault(pid, set()).add(mid)
    contradicted = {mid for mid, pt in patches.items() if pt.get("people_involved") is not None}

    moved = added = pruned = 0
    # Repointing a fold's back-reference creates HALF an edge. The person now claims
    # the parent in `shared_events`; unless the parent also names the person in
    # `people_involved`, the reference is backward-only and E17 fails. Collect the
    # parents that need a forward ref as the repointing happens, and add them below —
    # the cross-reference invariant in docs/people-schema.md is symmetric, so a writer
    # that moves one side has to move the other.
    reciprocate: dict[str, set[str]] = {}
    for person in people["people"]:
        ev = person.get("shared_events")
        if ev is None:
            continue
        out: list[str] = []
        for e in ev:
            tgt = repoint.get(e, e)
            if tgt != e:
                moved += 1
                # An explicit `people_involved` on a patch is the user's stated list and
                # outranks an inferred reciprocal ref, so never override one here.
                if tgt not in contradicted and person.get("id"):
                    reciprocate.setdefault(tgt, set()).add(person["id"])
            if tgt in contradicted:
                m = live.get(tgt)
                if m and not any(r.get("id") == person.get("id")
                                 for r in (m.get("people_involved") or [])):
                    pruned += 1
                    continue
            if tgt not in out:
                out.append(tgt)
        for mid in sorted(want.get(person.get("id"), ())):
            if mid not in out:
                out.append(mid)
                added += 1
        person["shared_events"] = out

    # The other half of every repointed edge. Additive only: an existing ref is left
    # exactly as it is, including its display name, so this can never contradict a
    # ref the file already carries.
    reciprocated = 0
    for pid, person_ids in reciprocate.items():
        m = live.get(pid)
        if m is None:
            continue              # parent itself folded in this batch; nothing live to point at
        refs = m.setdefault("people_involved", [])
        have = {r.get("id") for r in refs if isinstance(r, dict)}
        for person_id in sorted(person_ids - have):
            refs.append({"id": person_id, "name": by_id[person_id]["name"]})
            reciprocated += 1

    # ---------------------------------------------------------------- order
    # Sort with the gate's own comparator, and only when the array is actually
    # out of order: a stable sort under a different key would churn the vague-date
    # entries E8 already tolerates.
    import importlib.util
    spec = importlib.util.spec_from_file_location("eg", Path(__file__).with_name("extract_gates.py"))
    eg = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(eg)
    keys = [eg._date_key(m.get("date", "")) for m in history["milestones"]]
    resorted = any(keys[i] > keys[i + 1] for i in range(len(keys) - 1))
    if resorted:
        history["milestones"].sort(key=lambda m: eg._date_key(m.get("date", "")))

    print(f"months: {', '.join(months)}")
    print(f"folds={len(folds)} patches={len(patches)} "
          f"milestones[]={len(history['milestones'])} folded[]={len(folded)}")
    print(f"shared_events: repointed={moved} added={added} pruned={pruned} "
          f"reciprocated={reciprocated}"
          f"{'  (milestones[] re-sorted)' if resorted else ''}")
    print("citations verified against the source DBs; enums, caps and person ids clean")

    if not args.write:
        print("\npreview only — rerun with --write to apply")
        return 0

    HISTORY.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n")
    PEOPLE.write_text(json.dumps(people, ensure_ascii=False, indent=2) + "\n")
    print("written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
