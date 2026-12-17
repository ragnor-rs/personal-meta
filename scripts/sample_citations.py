#!/usr/bin/env python3
"""Verify the `source_text` citation of every milestone in a validation sample.

`/validate-data` Check 2A asks an agent to compare each sampled quote against its
source. That is the right question asked the wrong way: an agent reading a row and
judging a quote "close enough" is the one check in the pipeline nobody can audit,
and it is exactly where a paraphrase-presented-as-a-quote survives. This does the
same comparison mechanically, over the whole sample, and prints a verdict per
milestone.

    python3 scripts/sample_citations.py --ids /tmp/vd_sample_ids.json
    python3 scripts/sample_citations.py --ids /tmp/vd_sample_ids.json --json

Verdicts, and why each exists:

| Verdict       | Meaning |
|---------------|---------|
| VERIFIED      | citation names a row, and every fragment of the quote is in it |
| MISMATCH      | citation names a row, and the quote is not in it — a real defect |
| MISSING_ROW   | citation names a row that does not exist in that corpus |
| UNVERIFIABLE  | citation names a corpus but no row, so nothing can be checked |
| NON_DB        | provenance is timeline / drive / calendar / session / user-memory — no local corpus exists, so there is nothing to check and this is not a defect |
| NO_CITATION   | `source_text` carries no provenance marker at all |

**UNVERIFIABLE is reported separately from VERIFIED and never folded into it.**
A `(telegram.db:chat=X,date=Y)` citation looks like provenance and behaves like
none: a date and a chat name do not identify a row, so the quote beneath it has
never been checked by anything. Counting those as passes is how a corpus comes to
believe it is verified when a third of it is not. `scripts/resolve_citations.py`
converts them to `rowid=` form where the quote picks out exactly one row.

The quote/row comparison is deliberately the same one the writers apply, so a
milestone that passes here would be accepted by `ingest_backfill.py`: whitespace
and NBSP collapsed for the comparison only, `>` reply markers dropped, and a quote
split on `...` with each fragment required to appear in the row.
"""

from __future__ import annotations

import html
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
SOURCES = ROOT / "sources"

CORPORA = {
    "telegram.db": ("messages", ("text",)),
    "whatsapp.db": ("messages", ("text",)),
    "emails.db": ("emails", ("subject", "body")),
    "notes.db": ("notes", ("title", "content")),
    "social.db": ("posts", ("content",)),
    "usenet.db": ("messages", ("subject", "body")),
}

ROWID = re.compile(r"\((\w+\.db):rowid=(\d+)\)")
VAGUE = re.compile(r"\((\w+\.db)\s*[:,]")
NON_DB = re.compile(r"\((Google Calendar|Gmail|Timeline|Drive|Google Drive|user memory|"
                    r"user statement|session|calendar)", re.I)
# Any trailing parenthetical at all. A citation is provenance whatever shape it is
# written in, and the shapes on file are many: a Drive document and tab
# ("(<sheet name>: <tab or row>)" — exactly the form
# extraction-standards.md prescribes), a repo path, an email sender, a platform
# export filename. Matching those by name is a losing game, so the fallback below
# classifies on the milestone's own `source` enum instead, which is authoritative
# provenance and is gate-enforced by E19.
TRAILING_PAREN = re.compile(r"\([^()]*(?:\([^()]*\)[^()]*)*\)\s*$")
# `source` tokens whose corpus is a local SQLite file. A citation naming one of
# these without a rowid is UNVERIFIABLE: the corpus exists, so the quote could
# have been checked and was not. The legacy per-platform tokens all resolve to
# social.db.
CORPUS_BEARING = {"telegram", "whatsapp", "emails", "notes", "social", "usenet",
                  "instagram", "vk", "facebook", "twitter"}


def split_source(src: str) -> list[str]:
    """Split a compound `source` ("emails + telegram") into canonical tokens."""
    return [p.strip().lower() for p in re.split(r"[+,;]", str(src or "")) if p.strip()]


def norm(s: str) -> str:
    s = re.sub(r"(?m)^\s*>+\s?", " ", s or "")
    s = re.sub(r"\s>+\s", " ", s)
    # Unescape HTML entities before folding whitespace. Part of emails.db stores raw
    # HTML bodies, so a correctly-read quote reaches an `&nbsp;` where it read a space
    # and an `&amp;` where it read an ampersand. Without this the comparison reports a
    # MISMATCH on a citation that is exactly right - the same failure mode the NBSP fold
    # already prevents, in its escaped form. Unescape first, so `&nbsp;` becomes U+00A0
    # and is then folded to a plain space by the line below.
    s = html.unescape(s)
    return " ".join(s.replace(" ", " ").split()).lower()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ids", required=True,
                    help="JSON file: a list of milestone ids, or a list of objects with an 'id' key")
    ap.add_argument("--json", action="store_true", help="emit machine-readable output")
    args = ap.parse_args()

    ids_path = Path(args.ids)
    if not ids_path.exists():
        raise SystemExit(
            f"no id list at {ids_path}\n"
            f"/validate-data Phase 1.2 writes it; see .claude/rules/quality-gates.md -> V13.")
    raw = json.loads(ids_path.read_text())
    ids = [x if isinstance(x, str) else x["id"] for x in raw]

    hist = paths.load_json(HISTORY)
    by_id = {m["id"]: m for m in hist["milestones"]}
    # A sample drawn before a grain repair can name an id that has since been
    # folded. That is a legitimate outcome of the same run, not a dangling
    # reference, so it gets its own verdict rather than counting as a failure.
    folded = {m.get("id") for m in hist.get("folded_milestones", [])}
    conns = {}
    for db in CORPORA:
        p = SOURCES / db
        if p.exists():
            c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            c.text_factory = lambda b: b.decode("utf-8", "replace")
            conns[db] = c

    rows, counts = [], {}
    for mid in ids:
        m = by_id.get(mid)
        if m is None:
            if mid in folded:
                rows.append((mid, "FOLDED", "folded out of milestones[] during this run"))
            else:
                rows.append((mid, "NOT_ON_FILE", "id is in neither milestones[] nor "
                                                 "folded_milestones[] — renamed?"))
            continue
        st = m.get("source_text") or ""
        hit = ROWID.search(st)
        if not hit:
            toks = split_source(m.get("source"))
            if VAGUE.search(st):
                v, d = "UNVERIFIABLE", "names a corpus but no row — nothing can be checked"
            elif NON_DB.search(st):
                v, d = "NON_DB", "no local corpus for this provenance"
            elif TRAILING_PAREN.search(st):
                # Provenance is present but written in a shape no pattern above knows.
                # Decide by `source`, never by silence: reporting one of these as
                # "no provenance marker at all" is a false negative that makes an
                # unchecked quote and an uncheckable one look like the same thing.
                bearing = sorted(set(toks) & CORPUS_BEARING)
                if bearing:
                    v, d = "UNVERIFIABLE", ("names " + "/".join(bearing) +
                                            " but no row — nothing can be checked")
                elif toks:
                    v, d = "NON_DB", f"no local corpus for source={'+'.join(toks)}"
                else:
                    v, d = "NO_CITATION", "citation shape unknown and source is empty"
            else:
                v, d = "NO_CITATION", "source_text carries no provenance marker"
            rows.append((mid, v, d))
            continue
        db, rid = hit.group(1), int(hit.group(2))
        if db not in conns:
            rows.append((mid, "MISSING_ROW", f"{db} not present under sources/"))
            continue
        table, cols = CORPORA[db]
        r = conns[db].execute(
            f"select {', '.join(cols)} from {table} where rowid=?", (rid,)).fetchone()
        if r is None:
            rows.append((mid, "MISSING_ROW", f"{db}:rowid={rid} does not exist"))
            continue
        hay = norm(" ".join(c or "" for c in r))
        quote = norm(st[:hit.start()].strip().rstrip("—-–").strip().strip('"'))
        # `Subject: <text>` is the documented form for a milestone whose evidence
        # is the header, used where the body is mojibake or holds nothing
        # beyond the subject. The label is not part of the quoted text.
        if quote.startswith("subject:"):
            quote = quote[len("subject:"):].strip().strip('"').strip()
        frags = [f for f in (x.strip() for x in re.split(r"\.\.\.|…", quote)) if f]
        if not frags:
            rows.append((mid, "NO_CITATION", "citation present but no quote before it"))
            continue
        missing = [f for f in frags if f not in hay]
        if missing:
            rows.append((mid, "MISMATCH",
                         f"{db}:rowid={rid} does not contain: {missing[0][:70]!r}"))
        else:
            rows.append((mid, "VERIFIED", f"{db}:rowid={rid}"))

    for _, v, _ in rows:
        counts[v] = counts.get(v, 0) + 1

    if args.json:
        print(json.dumps({"counts": counts,
                          "rows": [{"id": i, "verdict": v, "detail": d} for i, v, d in rows]},
                         ensure_ascii=False, indent=1))
        return 0

    for mid, v, d in rows:
        print(f"{v:13s} {mid[:64]:64s} {d}")
    n = len(rows)
    print(f"\nsample={n}  " + "  ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    checkable = counts.get("VERIFIED", 0) + counts.get("MISMATCH", 0) + counts.get("MISSING_ROW", 0)
    if checkable:
        print(f"of the {checkable} that name a row: "
              f"{counts.get('VERIFIED', 0)}/{checkable} verified")
    bad = counts.get("MISMATCH", 0) + counts.get("MISSING_ROW", 0) + counts.get("NOT_ON_FILE", 0)
    print(f"\nV13: {'PASS' if bad == 0 else 'FAIL'} — {bad} sampled milestone(s) whose citation "
          f"names a row that is wrong or absent"
          + (f"; {counts.get('UNVERIFIABLE', 0)} unverifiable (reported, not a pass)"
             if counts.get("UNVERIFIABLE") else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
