#!/usr/bin/env python3
"""Flag audit-trail prose in instruction files.

Instruction files state the rule as it is now. They do not carry the history of how it
got that way: what a previous version did, which incident prompted the change, or how
many records were in some state on the day someone counted. A rule stated as a story
about its own past reads as narrative rather than instruction, and a count stamped
"today" is false the next time the data changes.

Load-bearing rationale stays — "X, because Y would silently corrupt Z" is a rule with a
reason. What goes is the tense: past-tense narration of superseded behaviour, dated
incident reports, and figures that decay.

A line that genuinely needs a date or a live count (data provenance on a snapshot, for
instance) opts out explicitly:

    | Reserve | 12 months | Balance as at 2026-01-31 |   <!-- history-ok: dated snapshot -->

Usage:
    python3 scripts/history_check.py            # report
    python3 scripts/history_check.py --strict   # exit 1 on any finding
    python3 scripts/history_check.py --root /path/to/copy
"""

import argparse
import re
import sys
from pathlib import Path

# Instruction surfaces, relative to the repository root: everything a session is
# told to follow. The `../` entries belong to the host project this repository
# may be installed into (see CLAUDE.md -> The host project). A standalone clone
# has no host, those globs match nothing, and the run reports how many surfaces
# it actually read — a silent zero would read exactly like a clean scan.
OWN_GLOBS = [
    "CLAUDE.md",
    ".claude/rules/*.md",
    ".claude/skills/*/SKILL.md",
    "docs/*.md",
]
HOST_GLOBS = [
    "../todoist-rules.md",
    "../CLAUDE.md",
    "../MASTER-PLAN.md",
    "../*/CLAUDE.md",
]
GLOBS = OWN_GLOBS + HOST_GLOBS

OPT_OUT = re.compile(r"<!--\s*history-ok:", re.I)

# Each rule is (code, description, pattern). Patterns are deliberately narrow: a false
# positive here blocks an unrelated edit, and a rule nobody trusts gets waived.
RULES = [
    ("H1", "superseded-version narration", re.compile(
        r"\bpreviously\b"
        r"|\bprevious (?:version|form|criterion|implementation|rule|copy|behaviou?r|trim|value)\b"
        r"|\b(?:an|the) earlier version\b"
        r"|\bused to (?:be|say|head|have|read|do|live|print|exist|sit|carry)\b"
        r"|\bthe old \S+ (?:regex|criterion|table|version|value|form|script|check|group)\b"
        r"|\bhas since (?:moved|changed|been)\b"
        r"|\bsince the initial commit\b"
        r"|\bwas (?:false|unenforced|never checked|missing since)\b"
        r"|\bhad this backwards\b"
        r"|\bnever (?:matched|checked|reported|fired) before\b"
        r"|\bbefore that,"
        r"|\bthis gate previously\b"
        r"|\bno longer (?:tracks|matches|checks|exists|has)\b",
        re.I)),
    ("H2", "dated incident report", re.compile(
        r"\bas of\b"
        r"|\b(?:found|caught|verified|checked|scored|discovered|introduced|fixed|failed|ran)\s+on\s+~?\d{4}-\d{2}-\d{2}\b"
        r"|\bin the \d{4}-\d{2}-\d{2} run\b"
        r"|\bpast failure\b"
        r"|\blast at zero on\b"
        r"|\badded \d{4}-\d{2}-\d{2}\b",
        re.I)),
    # A counted noun ("100 milestones", "5 tokens") within a clause of a now-word. The
    # number must be followed by a word, so enumerations — "(1) leave it, (2) date it" —
    # and date arithmetic in SQL comments do not trip it.
    ("H3", "count that decays", re.compile(
        r"\b\d[\d,]*\s+of\s+(?:the\s+)?\d[\d,]*\b"
        r"|\b\d[\d,]*\s+[A-Za-z][^.\n]{0,80}?\b(?:today|currently|right now|so far)\b",
        re.I)),
]


def scan(root: Path):
    # Dedup on the resolved path: _meta/CLAUDE.md is matched both by "CLAUDE.md" and by
    # the domain glob "../*/CLAUDE.md", and a file reported twice reads as two defects.
    findings, files, seen = [], [], set()
    for pattern in GLOBS:
        for path in sorted(root.glob(pattern)):
            real = path.resolve()
            if path.is_file() and real not in seen:
                seen.add(real)
                files.append(path)

    for path in files:
        rel = path.resolve().relative_to(root.resolve().parent)
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if OPT_OUT.search(line):
                continue
            for code, what, rx in RULES:
                m = rx.search(line)
                if m:
                    findings.append((str(rel), n, code, what, m.group(0).strip(), line.strip()[:120]))
                    break
    return files, findings


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".", help="repo _meta/ directory (default: cwd)")
    ap.add_argument("--strict", action="store_true", help="exit 1 on any finding")
    args = ap.parse_args()

    root = Path(args.root)
    files, findings = scan(root)
    if not files:
        print(f"FAIL: no instruction files found under {root.resolve()}")
        return 1

    for rel, n, code, what, hit, line in findings:
        print(f"{rel}:{n}: [{code}] {what} — {hit!r}")
        print(f"    {line}")

    by_code = {code: sum(1 for f in findings if f[2] == code) for code, _, _ in RULES}
    own = sum(1 for p in files if ".." not in p.parts)
    print(f"\nscanned {len(files)} instruction files "
          f"({own} own, {len(files) - own} host"
          f"{' — no host project present' if len(files) == own else ''})")
    for code, what, _ in RULES:
        print(f"{code} {what:28s}: {by_code[code]}")
    print(f"\nhistory_defects={len(findings)}  {'FAIL' if findings else 'PASS'}")
    return 1 if (findings and args.strict) else 0


if __name__ == "__main__":
    sys.exit(main())
