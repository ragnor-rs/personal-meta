#!/usr/bin/env python3
"""Incremental importer for sources/notes.db.

Two sources, either or both per run:

  --keep DIR       Google Takeout "Keep" directory (*.json, one file per note)
  --obsidian DIR   Obsidian vault root (walked recursively for *.md)

Idempotent, but the two sources need different match keys:

  obsidian    — (source, original_path). Vault paths are stable.
  google_keep — (source, created_date). Takeout names UNTITLED notes after the
                export timestamp, not the note, so their filenames change on
                every export; keying on original_path would duplicate every
                untitled note each run. createdTimestampUsec is stable per note.

Never deletes. A note removed from Keep since the last export stays in the DB.

Usage:
    python3 scripts/import_notes.py --report
    python3 scripts/import_notes.py --keep "sources/notes from google keep" --dry-run
    python3 scripts/import_notes.py --keep "sources/notes from google keep"
    python3 scripts/import_notes.py --obsidian ~/"<Drive mount>/My Drive/<vault>"

Date handling mirrors the existing rows:
  google_keep — createdTimestampUsec / userEditedTimestampUsec, rendered as
                naive microsecond ISO ("2020-01-01T12:00:00.000000"). Takeout
                stamps are epoch UTC; --keep-tz-offset-hours defaults to
                keep_tz_offset_hours in corpus.toml, so new rows stay
                consistent with existing ones. Changing it will
                break the match key and re-insert every note.
  obsidian    — first YYYY.MM.DD found in the filename, used for BOTH
                created_date and modified_date; NULL when the filename has none.
"""

import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

DB_DEFAULT = "sources/notes.db"

# Historical original_path prefixes. Keep these stable or re-running an import
# will insert duplicates instead of matching the rows already in the DB.
KEEP_PREFIX = "sources/notes from google keep"
OBSIDIAN_PREFIX = "sources/notes from obsidian"

FILENAME_DATE = re.compile(r"(\d{4})\.(\d{2})\.(\d{2})")


def usec_to_iso(usec, tz_offset_hours=0):
    if not usec:
        return None
    dt = datetime(1970, 1, 1) + timedelta(microseconds=int(usec))
    if tz_offset_hours:
        dt += timedelta(hours=tz_offset_hours)
    return dt.isoformat(timespec="microseconds")


def render_list_content(items):
    lines = []
    for item in items:
        box = "[x]" if item.get("isChecked") else "[ ]"
        lines.append(f"{box} {item.get('text', '')}")
    return "\n".join(lines)


def collect_keep(directory, tz_offset_hours=0):
    """Yield note dicts from a Takeout Keep directory."""
    rows = []
    for entry in sorted(os.listdir(directory)):
        if not entry.endswith(".json"):
            continue
        path = os.path.join(directory, entry)
        try:
            with open(path, encoding="utf-8") as fh:
                note = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"  skip (unreadable): {entry} — {exc}", file=sys.stderr)
            continue

        if note.get("isTrashed"):
            continue

        content = note.get("textContent") or ""
        if not content and note.get("listContent"):
            content = render_list_content(note["listContent"])

        labels = ",".join(
            lab.get("name", "") for lab in note.get("labels") or [] if lab.get("name")
        )

        rows.append(
            {
                "source": "google_keep",
                "title": note.get("title") or "",
                "content": content,
                "created_date": usec_to_iso(
                    note.get("createdTimestampUsec"), tz_offset_hours
                ),
                "modified_date": usec_to_iso(
                    note.get("userEditedTimestampUsec"), tz_offset_hours
                ),
                "category": "google_keep",
                "labels": labels,
                "original_path": f"{KEEP_PREFIX}/{entry}",
            }
        )
    return rows


def collect_obsidian(vault_root):
    """Yield note dicts from an Obsidian vault, skipping .obsidian/ config."""
    rows = []
    vault_root = os.path.abspath(vault_root)
    for dirpath, dirnames, filenames in os.walk(vault_root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for filename in sorted(filenames):
            if not filename.endswith(".md"):
                continue
            full = os.path.join(dirpath, filename)
            rel = os.path.relpath(full, vault_root)
            parts = rel.split(os.sep)
            category = parts[0] if len(parts) > 1 else "root"

            match = FILENAME_DATE.search(filename)
            date = "-".join(match.groups()) if match else None

            try:
                with open(full, encoding="utf-8") as fh:
                    content = fh.read()
            except OSError as exc:
                print(f"  skip (unreadable): {rel} — {exc}", file=sys.stderr)
                continue

            rows.append(
                {
                    "source": "obsidian",
                    "title": os.path.splitext(filename)[0],
                    "content": content,
                    "created_date": date,
                    "modified_date": date,
                    "category": category,
                    "labels": None,
                    "original_path": f"{OBSIDIAN_PREFIX}/{rel}",
                }
            )
    return rows


FIELDS = (
    "source",
    "title",
    "content",
    "created_date",
    "modified_date",
    "category",
    "labels",
    "original_path",
)


# Untitled Keep notes are filed under the export timestamp, so original_path is
# not stable across exports. See module docstring.
MATCH_KEY = {"google_keep": "created_date", "obsidian": "original_path"}


def sync(conn, rows, dry_run=False):
    """Insert new rows, update changed ones, leave identical ones alone."""
    cur = conn.cursor()
    inserted = updated = unchanged = 0
    new_titles, changed_titles = [], []

    for row in rows:
        key = MATCH_KEY[row["source"]]
        if row[key] is None:
            print(f"  skip (no {key}): {row['original_path']}", file=sys.stderr)
            continue
        cur.execute(
            f"SELECT id, title, content, created_date, modified_date, category, labels "
            f"FROM notes WHERE source = ? AND {key} = ?",
            (row["source"], row[key]),
        )
        existing = cur.fetchone()

        if existing is None:
            inserted += 1
            new_titles.append(row["title"] or row["original_path"])
            if not dry_run:
                cur.execute(
                    f"INSERT INTO notes ({','.join(FIELDS)}) "
                    f"VALUES ({','.join('?' * len(FIELDS))})",
                    tuple(row[f] for f in FIELDS),
                )
            continue

        note_id = existing[0]
        current = tuple(existing[1:])
        incoming = (
            row["title"],
            row["content"],
            row["created_date"],
            row["modified_date"],
            row["category"],
            row["labels"],
        )
        if current == incoming:
            unchanged += 1
            continue

        updated += 1
        changed_titles.append(row["title"] or row["original_path"])
        if not dry_run:
            # original_path is refreshed too, so untitled Keep rows point at the
            # most recent export that contained them.
            cur.execute(
                "UPDATE notes SET title=?, content=?, created_date=?, "
                "modified_date=?, category=?, labels=?, original_path=? WHERE id=?",
                incoming + (row["original_path"], note_id),
            )

    if not dry_run:
        conn.commit()
    return inserted, updated, unchanged, new_titles, changed_titles


def report(conn):
    cur = conn.cursor()
    cur.execute(
        "SELECT source, COUNT(*), MIN(created_date), MAX(created_date) "
        "FROM notes GROUP BY source ORDER BY source"
    )
    print(f"{'source':<14}{'notes':>7}  {'earliest':<28}{'latest':<28}")
    total = 0
    for source, count, lo, hi in cur.fetchall():
        total += count
        print(f"{source:<14}{count:>7}  {(lo or '—'):<28}{(hi or '—'):<28}")
    print(f"{'TOTAL':<14}{total:>7}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=DB_DEFAULT)
    parser.add_argument("--keep", metavar="DIR", help="Google Takeout Keep directory")
    parser.add_argument("--obsidian", metavar="DIR", help="Obsidian vault root")
    parser.add_argument(
        "--keep-tz-offset-hours",
        type=float,
        default=float(paths.CORPUS["keep_tz_offset_hours"]),
        help="Offset applied to Keep's UTC stamps. Default from corpus.toml. "
        " Do not change without re-keying the whole table.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report only, write nothing")
    parser.add_argument("--report", action="store_true", help="Print DB stats and exit")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        sys.exit(f"DB not found: {args.db} (run from _meta/)")

    conn = sqlite3.connect(args.db)

    if args.report or not (args.keep or args.obsidian):
        report(conn)
        if not (args.keep or args.obsidian):
            print("\nNothing to import. Pass --keep and/or --obsidian.")
        return

    print("BEFORE")
    report(conn)

    rows = []
    if args.keep:
        if not os.path.isdir(args.keep):
            sys.exit(f"Not a directory: {args.keep}")
        keep_rows = collect_keep(args.keep, args.keep_tz_offset_hours)
        print(f"\nread {len(keep_rows)} Keep notes from {args.keep}")
        rows += keep_rows
    if args.obsidian:
        if not os.path.isdir(args.obsidian):
            sys.exit(f"Not a directory: {args.obsidian}")
        obs_rows = collect_obsidian(args.obsidian)
        print(f"read {len(obs_rows)} Obsidian notes from {args.obsidian}")
        rows += obs_rows

    ins, upd, same, new_titles, changed_titles = sync(conn, rows, args.dry_run)

    print(f"\n{'DRY RUN — ' if args.dry_run else ''}inserted={ins} updated={upd} unchanged={same}")
    if new_titles:
        print("\nnew:")
        for t in new_titles:
            print(f"  + {t}")
    if changed_titles:
        print("\nchanged:")
        for t in changed_titles:
            print(f"  ~ {t}")

    if not args.dry_run:
        print("\nAFTER")
        report(conn)

    conn.close()


if __name__ == "__main__":
    main()
