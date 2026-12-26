#!/usr/bin/env python3
"""Resolve a `.db` citation that names no row into one that does.

A large share of `source_text` values cite a corpus without a row id —
`(telegram.db:chat=Glasha Linz)`, `(whatsapp.db:chat=Family,date=2024-01-12 11:10)`,
`(usenet.db:rec.music.bluegrass-circle:2002-07-04T16:09:53)`. Those citations name
where the quote came from but not *which row*, so no checker can verify them:
`ingest_backfill.py` and `ingest_corrections.py` both key on `rowid=`, and a
citation they cannot parse is one they silently skip. Provenance that cannot be
checked is provenance on trust.

This finds the row by its text. For each such milestone it takes the quoted part,
searches the named corpus for it, and rewrites the citation to `rowid=N` **only
when exactly one row matches**. The quote itself is never touched.

    python3 scripts/resolve_citations.py                 # report
    python3 scripts/resolve_citations.py --write         # apply unambiguous matches
    python3 scripts/resolve_citations.py --limit 50      # bound the pass

Deliberately conservative, because a wrong rowid is worse than a vague citation —
it *looks* verified:

- **Exactly one match, or nothing.** Several matching rows means the quote is a
  line repeated across rows, and picking one would assert a row the evidence does not
  single out. Zero means the quote is not in that corpus as written, which is a
  finding to report rather than a thing to fix by guessing.
- **The date in the citation must agree** when one is present. A quote matching a
  row in a different month is a different utterance, not the cited one.
- **Whitespace is normalised for matching, never in the stored quote.** The stored
  text keeps its original bytes; only the comparison collapses runs of space and
  the NBSP that telegram exports embed.
- Quotes shorter than MIN_QUOTE are skipped — a short fragment matches promiscuously.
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
SOURCES = ROOT / "sources"

# corpus -> (table, text columns, date column)
# Several columns, because a quote's home is not always the body: a milestone
# evidenced by an email header quotes `subject`, and a usenet post's decisive
# line is as often in its subject as in its body. Indexing one column silently
# reports every such citation as "quote not in that corpus".
CORPORA = {
    "telegram.db": ("messages", ("text",), "date"),
    "whatsapp.db": ("messages", ("text",), "date"),
    "emails.db": ("emails", ("subject", "body"), "date_parsed"),
    "notes.db": ("notes", ("title", "content"), "created_date"),
    "social.db": ("posts", ("content",), "created_date"),
    "usenet.db": ("messages", ("subject", "body"), "date_parsed"),
}

# A citation that names a corpus but carries no `rowid=`.
VAGUE = re.compile(r"\((\w+\.db)\s*[:,]\s*(?![Rr]owid=)([^)]*)\)")
HAS_ROWID = re.compile(r"\(\w+\.db:rowid=\d+\)")
DATE_IN_CITE = re.compile(r"(\d{4}-\d{2}-\d{2})")

MIN_QUOTE = 25


def norm(s: str) -> str:
    """Collapse whitespace and the NBSP telegram exports embed. Comparison only."""
    return " ".join((s or "").replace(" ", " ").split()).lower()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    history = paths.load_json(HISTORY)
    conns: dict[str, sqlite3.Connection] = {}
    for db in CORPORA:
        p = SOURCES / db
        if p.exists():
            c = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            c.text_factory = lambda b: b.decode("utf-8", "replace")
            conns[db] = c

    # Build a normalised text index per corpus once. Scanning per milestone would
    # re-read the whole table thousands of times.
    index: dict[str, list[tuple[int, str, str]]] = {}
    for db, conn in conns.items():
        table, cols, datecol = CORPORA[db]
        sel = ", ".join(cols)
        rows = conn.execute(f"select rowid, {sel}, {datecol} from {table}").fetchall()
        index[db] = [(r[0], norm(" ".join(c or "" for c in r[1:-1])), (r[-1] or ""))
                     for r in rows if any(r[1:-1])]
        print(f"indexed {db}: {len(index[db])} rows", file=sys.stderr)

    stats = {"vague": 0, "resolved": 0, "ambiguous": 0, "not_found": 0,
             "short": 0, "no_corpus": 0, "date_conflict": 0}
    resolved, unresolved = [], []

    for m in history["milestones"]:
        st = m.get("source_text") or ""
        if HAS_ROWID.search(st):
            continue
        hit = VAGUE.search(st)
        if not hit:
            continue
        stats["vague"] += 1
        db, detail = hit.group(1), hit.group(2)
        if db not in index:
            stats["no_corpus"] += 1
            unresolved.append((m["id"], db, "corpus file absent"))
            continue
        quote = norm(st[:hit.start()].strip().rstrip("—-–").strip().strip('"'))
        # `Subject: <text>` labels the header as the evidence; the label itself
        # is not part of the quoted text and appears in no row.
        if quote.startswith("subject:"):
            quote = quote[len("subject:"):].strip().strip('"').strip()
        if len(quote) < MIN_QUOTE:
            stats["short"] += 1
            unresolved.append((m["id"], db, f"quote too short ({len(quote)} chars)"))
            continue
        want_date = DATE_IN_CITE.search(detail)
        # A quote may stitch several non-contiguous fragments with an ellipsis —
        # the form the corpus already uses and that ingest_backfill.py verifies
        # fragment by fragment. Testing the stitched string as one substring
        # fails every honest one of them.
        fragments = [f for f in (x.strip() for x in re.split(r"\.\.\.|…", quote)) if f]
        if not fragments or max(len(f) for f in fragments) < MIN_QUOTE:
            stats["short"] += 1
            unresolved.append((m["id"], db, "no fragment long enough to match"))
            continue
        matches = [(rid, rdate) for rid, rtext, rdate in index[db]
                   if all(f in rtext for f in fragments)]
        if want_date and len(matches) > 1:
            narrowed = [x for x in matches if x[1].startswith(want_date.group(1))]
            if narrowed:
                matches = narrowed
        if not matches:
            stats["not_found"] += 1
            unresolved.append((m["id"], db, "quote not present in this corpus"))
            continue
        if len(matches) > 1:
            stats["ambiguous"] += 1
            unresolved.append((m["id"], db, f"{len(matches)} rows match"))
            continue
        rid, rdate = matches[0]
        if want_date and not rdate.startswith(want_date.group(1)):
            stats["date_conflict"] += 1
            unresolved.append((m["id"], db, f"row dated {rdate[:10]}, citation says "
                                            f"{want_date.group(1)}"))
            continue
        new = st[:hit.start()] + f"({db}:rowid={rid})" + st[hit.end():]
        if len(new) > 300:
            unresolved.append((m["id"], db, f"rewrite would be {len(new)} chars > cap"))
            continue
        resolved.append((m, new, rid))
        stats["resolved"] += 1
        if args.limit and stats["resolved"] >= args.limit:
            break

    print(f"\nmilestones with a rowid-less .db citation: {stats['vague']}")
    print(f"  resolved to exactly one row : {stats['resolved']}")
    print(f"  several rows match          : {stats['ambiguous']}")
    print(f"  quote not in that corpus    : {stats['not_found']}")
    print(f"  quote too short to match    : {stats['short']}")
    print(f"  citation date disagrees     : {stats['date_conflict']}")
    print(f"  corpus file absent          : {stats['no_corpus']}")

    if unresolved:
        print(f"\nunresolved sample (first 15 of {len(unresolved)}):")
        for mid, db, why in unresolved[:15]:
            print(f"  {mid[:62]:62s} {db:12s} {why}")

    if not args.write:
        print("\npreview only — rerun with --write to apply")
        return 0

    for m, new, _ in resolved:
        m["source_text"] = new
    HISTORY.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")
    print(f"\nwrote {len(resolved)} citation(s), each verified against the row it now names")
    return 0


if __name__ == "__main__":
    sys.exit(main())
