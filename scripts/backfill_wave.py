#!/usr/bin/env python3
"""Drive one wave of the underreporting repair.

Three subcommands, run in order by the parent session:

    python3 scripts/backfill_wave.py worklist            # what is still underreported
    python3 scripts/backfill_wave.py brief 2017-08 ...   # write /tmp/brief_<M>.md per month
    python3 scripts/backfill_wave.py verify              # gates that must be clean before commit

`worklist` reports both axes of underreporting, each re-derived from the file as
it stands. Never work from a copy: repairing a month raises its era's median and
moves the threshold for every other month, so a list printed one wave ago is
already wrong.

    capture  — months whose milestones cover too small a share of their
               source-active days (density_audit, gate E22)
    citation — months whose milestones cite the corpus that set their expected
               count too rarely (gate E23). Under ~20% means the dominant source
               was never opened, which is underreporting at the source level and
               invisible to every count-based check

The brief is the per-month agent prompt. It is generated rather than stored per
month so that a change to the instructions reaches every subsequent wave.

`/validate-data` drives the same worklist over its own scope:

    python3 scripts/backfill_wave.py worklist --scope 2018 --gate
    python3 scripts/backfill_wave.py worklist --scope all --sample --gate
    python3 scripts/backfill_wave.py worklist --scope all --gate --months 2018-01 ...

`--scope` narrows what is reported; it never narrows the thresholds, which stay
file-wide medians. `--gate` prints the V13 verdict line and exits non-zero while
any *graded* month is still below either line. `--sample` bounds a wide scope to a
seeded random draw of the failing months and reports what it defers. `--months`
grades an explicit list — the only correct way to verify a sampled batch, since a
repaired month leaves the pool and re-drawing returns a different set.
"""

from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import math
import random
import statistics
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HISTORY = paths.HISTORY
SOURCES = ROOT / "sources"

CITATION_FLOOR = 0.55
CITATION_MIN_MILESTONES = 5


def scope_months(spec: str | None) -> set[str] | None:
    """Months a `/validate-data` scope argument covers, or None for the whole file.

    Accepts the same forms the command does: YYYY, YYYY-QN, YYYY-YYYY, all.
    The filter narrows what is *reported*; thresholds stay file-wide, because an
    era median computed from one year in isolation is not the same line the gate
    applies.
    """
    if not spec or spec == "all":
        return None
    spec = spec.strip()
    if len(spec) == 4 and spec.isdigit():
        return {f"{spec}-{m:02d}" for m in range(1, 13)}
    if len(spec) == 7 and spec[4] == "-" and spec[5] == "Q":
        q = int(spec[6])
        return {f"{spec[:4]}-{m:02d}" for m in range(q * 3 - 2, q * 3 + 1)}
    if len(spec) == 9 and spec[4] == "-" and spec[:4].isdigit() and spec[5:].isdigit():
        lo, hi = int(spec[:4]), int(spec[5:])
        return {f"{y}-{m:02d}" for y in range(lo, hi + 1) for m in range(1, 13)}
    raise SystemExit(f"unrecognised scope: {spec!r} (use YYYY, YYYY-QN, YYYY-YYYY or all)")


def _density():
    # `build_rows` opens the history directly, so a fresh clone with no profile
    # would surface a bare FileNotFoundError from inside an imported module.
    # Check here, where the error can still name the setting that fixes it.
    try:
        paths.require(HISTORY)
    except FileNotFoundError as exc:
        raise SystemExit(str(exc)) from None
    spec = importlib.util.spec_from_file_location("da", ROOT / "scripts/density_audit.py")
    da = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(da)
    return da, da.build_rows(SOURCES, HISTORY)


def _citation_rows(rows):
    driver = {r["month"]: r["driver"] for r in rows}
    history = paths.load_json(HISTORY)
    per = collections.defaultdict(lambda: [0, 0])
    for m in history["milestones"]:
        d = (m.get("date") or "").lstrip("~")
        if len(d) < 7 or not d[:4].isdigit() or d[4] != "-" or not d[5:7].isdigit():
            continue
        month = d[:7]
        drv = driver.get(month)
        if not drv or drv == "—":
            continue
        token = drv.split("_")[0].lower()
        src = (m.get("source") or "").lower()
        per[month][1] += 1
        if token in src or (token == "tg" and "telegram" in src):
            per[month][0] += 1
    out = {}
    for month, (cited, total) in per.items():
        if total >= CITATION_MIN_MILESTONES:
            out[month] = (cited / total, total, driver[month])
    return out


def cmd_worklist(args) -> int:
    da, rows = _density()
    in_scope = scope_months(args.scope)
    label = args.scope or "all"
    keep = (lambda m: True) if in_scope is None else (lambda m: m in in_scope)

    scored = collections.defaultdict(list)
    for r in rows:
        if r.get("capture") is None or r["active_days"] < da.CAPTURE_MIN_ACTIVE_DAYS:
            continue
        scored[r["era"]].append(r)

    capture_under = []
    print("CAPTURE (gate E22) — thresholds are 0.6 x the era median, re-derived now")
    for era, ms in sorted(scored.items()):
        med = statistics.median(m["capture"] for m in ms)
        thr = med * da.UNDER_CAPTURE_MULTIPLE
        under = sorted((m for m in ms if m["capture"] <= thr and keep(m["month"])),
                       key=lambda m: m["capture"])
        capture_under += [m["month"] for m in under]
        print(f"  {era:6} n={len(ms):3} median={med * 100:.0f}% under_at={thr * 100:.0f}% "
              f"under={len(under)}")
        for m in under:
            print(f"      {m['month']}  capture={m['capture'] * 100:.0f}%  "
                  f"{m['milestone_days']}/{m['active_days']} days  "
                  f"{m['milestones']} milestones  grain={m['grain']}")

    cite = _citation_rows(rows)
    below = sorted((m for m, (s, _, _) in cite.items()
                    if s < CITATION_FLOOR and keep(m)), key=lambda m: cite[m][0])
    dark = [m for m in below if cite[m][0] < 0.20]
    scored_n = sum(1 for m in cite if keep(m))
    print(f"\nCITATION (gate E23) — floor {CITATION_FLOOR:.0%} of a month's milestones "
          f"naming its driver")
    print(f"  scope={label}  scored={scored_n}  below_floor={len(below)}  "
          f"under_20%={len(dark)}")
    by_year = collections.Counter(m[:4] for m in below)
    print("  by year: " + "  ".join(f"{y}={n}" for y, n in sorted(by_year.items())))
    if in_scope is not None:
        for m in below:
            share, total, driver = cite[m]
            print(f"      {m}  cite={share * 100:.0f}%  n={total}  driver={driver}")

    n = args.next
    queue, seen = [], set()
    for m in capture_under + below:
        if m not in seen:
            seen.add(m)
            queue.append(m)
    print(f"\nNEXT {n} (capture first, then worst-cited):")
    print("  " + " ".join(queue[:n]))
    print(f"  remaining after this wave: {max(0, len(queue) - n)}")

    # What this run is graded on. Three modes, and the distinction matters:
    #   --months  grade exactly this list — the post-fix re-check, because a fixed
    #             month leaves `queue` and a fresh draw would pick different months,
    #             so a re-drawn sample can never confirm the batch it was drawn for
    #   --sample  draw from the failing months — bounds a wide scope to one run's work
    #   neither   grade every failing month in scope
    failing, tag, deferred = queue, f"{len(queue)}/{scored_n} in-scope", 0
    if args.months:
        asked = sorted(set(args.months))
        failing = [m for m in asked if m in seen]
        tag = f"{len(failing)}/{len(asked)} of the named months still failing"
        print(f"\nGRADING the {len(asked)} named months: "
              + (" ".join(failing) + " still failing" if failing else "all clear"))
    elif args.sample is not None and queue:
        size = min(args.sample or max(1, round(math.sqrt(len(queue)))), len(queue))
        seed = args.seed if args.seed is not None else random.randrange(1, 10**9)
        failing = sorted(random.Random(seed).sample(sorted(queue), size))
        deferred = len(queue) - len(failing)
        tag = f"sample {len(failing)}/{len(queue)}, seed={seed}"
        print(f"\nSAMPLE — {len(failing)} of {len(queue)} failing months, drawn with "
              f"random.Random({seed}).sample over the sorted list")
        print("  " + " ".join(failing))
        print(f"  DEFERRED: {deferred} failing months this run does not grade and that "
              f"stay below the line")
        print(f"  Re-check this batch after fixing with: --gate --months {' '.join(failing)}"
              f"   (never re-draw: fixed months leave the pool and the draw would move)")

    if args.gate:
        ok = not failing
        print(f"\nV13: {'PASS' if ok else 'FAIL'} — {len(failing)} months below the citation "
              f"floor or the capture line ({tag})"
              + (f" [{' '.join(failing)}]" if failing else "")
              + (f"  DEFERRED={deferred}" if deferred else ""))
        return 0 if ok else 1
    return 0


BRIEF = """Extract life milestones for **{M}** and correct the entries already on file for it.
Work in the repository root.

READ FIRST, fully: `.claude/rules/extraction-standards.md` and `.claude/rules/categories.md`.

## Why this month

{WHY}

## Sources

Read BODIES, never subject lines alone.

```
python3 - <<'EOF'
import sys; sys.path.insert(0, 'scripts'); import paths
e=paths.connect_source('emails.db')
for r in e.execute("select rowid,date_parsed,sender,subject,substr(body,1,450) from emails where date_parsed like '{M}%' order by date_parsed"):
    print('MAIL', r)
n=paths.connect_source('notes.db')
for r in n.execute("select rowid,created_date,title,substr(content,1,900) from notes where created_date like '{M}%'"):
    print('NOTE', r)
EOF
```

The driver for this window is **{DRIVER}**. Where that is telegram the corpus is
too large to read linearly and is usually the one that went unread when the
existing entries were written. Work it in passes: volume per chat per day to find
where the signal is, then all of the subject's own outbound messages in full, then the
substantive threads.

```
python3 - <<'EOF'
import sys; sys.path.insert(0, 'scripts'); import paths
t=paths.connect_source('telegram.db')
for r in t.execute(\"\"\"select c.name, substr(m.date,1,10) d, count(*) n
                      from messages m join chats c on m.chat_id=c.id
                      where m.date like '{M}%' group by 1,2 having n>5 order by d, n desc\"\"\"):
    print(r)
EOF
```

`sources/whatsapp.db` has the same shape and carries the family chats — check it too.

**Export shape.** In many chats an export preserves only the subject's own messages; the
interlocutors are absent. Rows with a NULL `from_name` are other people, never the subject.
Verify per chat rather than assuming — filter on the subject's own `from_user_id` for their
own side. Service rows with `action='join_group_by_link'` carry no text but are hard
evidence of a community joined. Several messages sharing one timestamp can carry
more than one speaker, so check a quote against the conversational sense before
attributing it.

Some email bodies may be mojibake. Where a body is
unreadable a subject-line quote is correct, not lazy. Social-network
notification mails quote the subject's own posts verbatim — mine those, skip bare follower notices.

## What is already on file

```
jq -r '.milestones[] | select(.date|startswith("{M}")) | "\\(.id)\\n    \\(.event)\\n    \\(.source) | \\(.source_text)\\n    \\(.people_involved|map(.name)|join(", "))"' profile/history.json
```

Read every one against the sources. You are correcting these as well as adding to them.

## Milestone Unit rule — the part that matters most

One milestone is ONE CHANGE: a decision, an event, a state that shifted. Not the
artifact evidencing it.

- **Never extract**: order, payment or booking confirmations, receipts, invoices,
  subscription renewals, marketing blasts, password resets, account registrations,
  delivery notices, calendar invites, follower notifications. In telegram: link-drops
  with no comment, stickers, single-word replies, group chatter the subject is a bystander to.
- **Never extract** several entries for steps of one change. Fold them and quote the
  decisive line.
- **Do extract**: decisions and their reasoning, refusals, conflicts, emotional states,
  relationship dynamics, introductions brokered, things shipped, started or abandoned,
  beliefs and values stated, health events, travel actually taken.

## Citation rule

`source_text` must be a quote **actually present in the row you cite** — verified
mechanically, and the batch is rejected whole if any quote fails. Prefer text inside a
single physical line: email bodies are hard-wrapped, so a sentence spanning a wrap will
not match. Never splice two rows with an ellipsis, never silently fix a typo in the
source, never cite a rowid for text that lives in another message. Whole field ≤300 chars
including the ` (<db>:rowid=N)` suffix. quotes stay in their original language.

The suffix is `rowid=`, never `id=`: both ingesters match `rowid=` alone, so an `id=`
citation is skipped by the quote check and lands unverified. `telegram.db` and
`whatsapp.db` carry their own `id` column whose value equals the rowid, so
`select rowid, date, text ...` and cite what it returns.

## Targets

{TARGET}

- Place new milestones on days that have none. The failing axis is distribution.
- Grain at or below ~1.5 milestones per distinct milestone-day. Never stack a day that
  already has an entry.
- The coverage ratio has a two-sided band and ≥150% is its OVER tier. Where that ratio
  and the capture target pull against each other, **capture wins** — the telegram
  weight behind `expected` is uncalibrated and the standards file says to
  read it as relative, not absolute. Note in the notes where you landed.
- If the corpus will not honestly support the target, say so rather than padding. A thin
  month honestly reported is worth more than invented density.

## Per new milestone

`date` (YYYY-MM-DD, the date of the change, which may differ from the mail's date) ·
`event` (one sentence naming what is different afterwards) · `impact` (only what the
source supports — no invented proper nouns, no generalising into a life pattern, no
unverified firsts) · `category` (career|relationship|family|health|education|finances|
relocation|travel|recreation|personal|context — there is no `home`; a flat or renovation
is `personal`) · `source` (emails|telegram|whatsapp|notes|social|calendar, joined with
` + `) · `source_text` · `verification_level` (HIGH = 2+ independent sources, MEDIUM =
single source explicit, LOW = inferred) · `people_involved`: `[]` — the parent assigns ids.

Non-English entities → WebSearch in their own language first.

## Corrections to existing entries — these are applied mechanically, so give them as data

Defect classes to look for, all of which recur in this file:

- a citation pointing at a row that does not contain the quoted text, or naming a chat
  or a person instead of a rowid
- a quote spliced across two rows, or silently de-typo'd, or re-wrapped
- an artifact (order, booking, registration, invoice, newsletter) standing as a milestone
- a claim the cited row does not support — an inferred emotion, an invented proper noun,
  an attendance inferred from a thread
- one entry standing for a multi-week episode, or several entries for one change
- `people_involved` listing every person whose first name matches a bare
  `(telegram.db:<Name>)` citation — check for this specifically, it is common
- a wrong date: the date of the change, not the date it was mentioned

## Output — write these three files yourself

`$JOBS/backfill_{M}.json` — new milestones only:

```json
{{"month": "{M}", "source_active_days": N, "existing_milestones": N, "milestones": [ ... ]}}
```

`$JOBS/corrections_{M}.json` — repairs to entries already on file:

```json
{{"month": "{M}",
 "folds": [{{"id": "<existing milestone id>", "folded_into": "<parent id or empty string>",
            "folded_reason": "ledger|session_turn|repo_self_reference|fragment_of_change|execution_under_engagement",
            "why": "one line"}}],
 "patches": [{{"id": "<existing milestone id>",
              "fields": {{"event": "...", "impact": "...", "date": "...", "category": "...",
                         "source": "...", "source_text": "...", "verification_level": "..."}},
              "people_involved": ["p_0001"],
              "why": "one line"}}]}}
```

Rules for that file, all enforced by the ingester:

- Include only the fields you are changing. Omit `people_involved` to leave the refs
  alone; give `[]` to clear them. Person **ids**, never names — resolve them with
  `jq '.people[] | select(.name|test("Ngozi";"i")) | {{id,name,telegram_id}}' profile/people.json`
  and read `docs/people-schema.md` → Identity Precedence first: match on telegram_id,
  email or phone before name.
- **Never change an `id`**, even when you change the entry's date or event — `shared_events`
  points at it.
- A patched `source_text` is verified against its row exactly like a new one.
- `folded_into` is the id of the milestone that now carries the change, or `""` when the
  entry was never a life event at all (an artifact). Nothing is deleted; folded entries
  are moved to `folded_milestones[]` verbatim.
- When you fold two entries together, patch the survivor in the same batch so it carries
  the folded one's substance in its `impact`.
- If you are not confident, leave the entry alone and say why in the notes. A wrong
  correction is worse than an uncorrected entry.

`$JOBS/notes_{M}.md` — judgement calls, what you deliberately skipped and why,
anything you could not resolve. Keep it short; nobody reads it unless something looks wrong.

**Do not touch `profile/*.json`.** The parent is the only writer.

Return **three lines only**:

```
{M}: N new milestones, N corrections
capture X% -> Y%, grain Z
unresolved: <one clause, or "none">
```
"""


def cmd_brief(args) -> int:
    da, rows = _density()
    rowmap = {r["month"]: r for r in rows}
    cite = _citation_rows(rows)
    medians = {}
    for era in {r["era"] for r in rows}:
        ms = [r["capture"] for r in rows
              if r["era"] == era and r.get("capture") is not None
              and r["active_days"] >= da.CAPTURE_MIN_ACTIVE_DAYS]
        if ms:
            medians[era] = statistics.median(ms)

    for month in args.months:
        r = rowmap.get(month)
        if r is None:
            print(f"  ! {month}: not in the density audit — skipped", file=sys.stderr)
            continue
        med = medians.get(r["era"], 0.45)
        thr = med * da.UNDER_CAPTURE_MULTIPLE
        share, total, driver = cite.get(month, (None, r["milestones"], r["driver"]))

        why = []
        cap = r["capture"]
        if cap is not None and cap <= thr:
            why.append(f"Its milestones cover {cap * 100:.0f}% of its source-active days, "
                       f"at or below the {thr * 100:.0f}% line for the {r['era']} era "
                       f"(median {med * 100:.0f}%). Underreported.")
        if share is not None and share < CITATION_FLOOR:
            why.append(f"Only {share * 100:.0f}% of its {total} milestones cite "
                       f"{driver}, the signal that sets its expected count — against a "
                       f"55% floor. {'That corpus was never opened' if share < 0.2 else 'That corpus was barely read'}, "
                       f"so the month is underreported at the source level even where the "
                       f"milestone count looks reasonable.")
        if not why:
            why.append("Queued for review.")

        target = (f"{month} has {r['milestones']} milestones on {r['milestone_days']} "
                  f"distinct days out of {r['active_days']} source-active days — "
                  f"capture {cap * 100:.0f}%, grain {r['grain']}. "
                  f"Aim for {max(med, 0.45) * 100:.0f}%+ of source-active days carrying a "
                  f"milestone.") if cap is not None else (
            f"{month} has {r['milestones']} milestones. Aim to cover the month's "
            f"source-active days evenly.")

        text = BRIEF.format(M=month, WHY="\n\n".join(why), DRIVER=driver, TARGET=target)
        out = Path(f"/tmp/brief_{month}.md")
        out.write_text(text)
        print(out)
    return 0


def cmd_verify(args) -> int:
    years = sorted({m[:4] for m in args.months}) if args.months else []
    if not years:
        history = paths.load_json(HISTORY)
        years = sorted({(m.get("date") or "").lstrip("~")[:4]
                        for m in history["milestones"]})[-1:]
    rc = 0
    for y in years:
        r = subprocess.run([sys.executable, "scripts/extract_gates.py", "--year", y],
                           cwd=ROOT, capture_output=True, text=True)
        tail = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "(no output)"
        print(f"{y}: {tail}")
        for line in r.stdout.splitlines():
            if line.startswith(("E8:", "E16:", "E17:", "E18:")) and "FAIL" in line:
                print("   ", line[:200])
                rc = 1
    ident = subprocess.run([sys.executable, "scripts/identity_check.py", "--strict"],
                           cwd=ROOT, capture_output=True, text=True)
    last = [l for l in ident.stdout.splitlines() if "identity_defects" in l]
    print(last[-1] if last else "identity_check: no verdict line")
    if last and "PASS" not in last[-1]:
        rc = 1
    return rc


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("worklist")
    w.add_argument("--next", type=int, default=8)
    w.add_argument("--scope", default=None,
                   help="YYYY | YYYY-QN | YYYY-YYYY | all — narrows what is reported, "
                        "never the thresholds")
    w.add_argument("--gate", action="store_true",
                   help="print the V13 verdict line and exit 1 if any graded month "
                        "is below either line")
    w.add_argument("--sample", type=int, nargs="?", const=0, default=None,
                   help="grade a random draw of the failing months instead of all of "
                        "them; bare --sample takes sqrt(failing). Bounds a wide scope")
    w.add_argument("--seed", type=int, default=None,
                   help="seed for --sample; printed when omitted so the draw is "
                        "reproducible")
    w.add_argument("--months", nargs="*", default=None,
                   help="grade exactly these months — the post-fix re-check for a "
                        "sampled batch. Never re-draw to verify a batch")
    w.set_defaults(fn=cmd_worklist)
    b = sub.add_parser("brief"); b.add_argument("months", nargs="+")
    b.set_defaults(fn=cmd_brief)
    v = sub.add_parser("verify"); v.add_argument("months", nargs="*")
    v.set_defaults(fn=cmd_verify)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
