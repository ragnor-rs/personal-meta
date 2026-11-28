#!/usr/bin/env python3
"""Per-month extraction density audit: separates underreporting from bloat.

The coverage ratio (scripts/coverage.py) answers one question — are there about
as many milestones as the source signal predicts? It cannot answer the two that
non-uniform density actually raises, because both hide inside a passing ratio:

  UNDER  — the month's milestones cluster on a handful of days and the rest of
           the month is blank. A month with 12 milestones spread over 6 of 31
           active days scores GREEN on the ratio (expected ~13) while three
           weeks of it are unwritten.
  BLOAT  — the month is written at a finer grain than the rest of the file:
           several entries per day where the historical norm is about one, so
           the count rises without the period being better covered.

So this tool measures two axes the ratio does not:

  grain   = milestones / distinct milestone-days   (how finely a day is cut)
  capture = distinct milestone-days / source-active days   (how much of the
            month is represented at all)

Both are scored against the median of the same era rather than a fixed number.
Era is read off the dominant signal — an email-era capture denominator (days
with mail) is a different quantity from a telegram-era one (days with chat,
which is nearly every day), so a single global threshold would score the two
eras against each other instead of against themselves. The thresholds are
multiples of the observed median, so they re-derive as the file grows and no
frozen constant decays into a false claim.

Run: python3 scripts/density_audit.py [--year YYYY|--from-year YYYY --to-year YYYY]
     python3 scripts/density_audit.py --json
     python3 scripts/density_audit.py --self-check
"""

from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import sqlite3
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent


def _load_sibling(name: str):
    """Import a sibling script by path (avoids clashing with any installed
    package of the same name, e.g. the `coverage` PyPI package)."""
    spec = importlib.util.spec_from_file_location(f"_density_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolves annotations via sys.modules
    spec.loader.exec_module(module)
    return module


coverage = _load_sibling("coverage")

# Verdict thresholds, as multiples of the era median. A month is only called out
# when it is far from what the rest of its own era does, not when it differs
# from a round number someone picked.
BLOAT_GRAIN_MULTIPLE = 2.0
UNDER_CAPTURE_MULTIPLE = 0.6

# Minimums below which a verdict would describe the arithmetic rather than the
# data: 3 milestones landing on one day is grain 3.00 and means nothing, and a
# month with 2 source-active days has no capture rate worth reading. Such a
# month is reported THIN_SIGNAL, never OK — a waived verdict must stay visible
# instead of reading as a pass. Same principle as quality-gates E10's
# EMOTIONAL_MIN_N.
GRAIN_MIN_MILESTONES = 10
CAPTURE_MIN_ACTIVE_DAYS = 5

# Sources and the column each one dates rows by.
SIGNALS = [
    ("emails", "emails.db", "emails", "date_parsed"),
    ("telegram", "telegram.db", "messages", "date"),
    ("notes", "notes.db", "notes", "created_date"),
]


def active_days_by_month(sources_dir: Path) -> dict[str, dict[str, int]]:
    """Distinct days with traffic, per source, per YYYY-MM.

    coverage.py counts emails and notes as row totals, not as days, so the
    capture denominator cannot be read off it — this is the one query this tool
    owns. Days, not rows: a 90-message day and a 3-message day are both one day
    that could have produced a milestone.
    """
    out: dict[str, dict[str, int]] = {}
    for label, db, table, col in SIGNALS:
        path = sources_dir / db
        if not path.exists():
            out[label] = {}
            continue
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        cur = conn.cursor()
        cur.execute(
            f"SELECT substr({col},1,7), COUNT(DISTINCT substr({col},1,10)) "
            f"FROM {table} WHERE {col} IS NOT NULL GROUP BY 1"
        )
        out[label] = {ym: n for ym, n in cur.fetchall() if ym and len(ym) >= 7}
        conn.close()
    return out


def milestone_days_by_month(
    history_path: Path,
) -> tuple[dict[str, collections.Counter], dict[str, int], dict[str, int]]:
    """Three buckets, because date precision decides which axis can see a
    milestone at all:

    - day-dated (`YYYY-MM-DD`) — the only kind that can contribute a
      milestone-day, so both grain and capture are computed from these;
    - month-dated (`YYYY-MM`) — belongs to the month and is counted in its
      total, but supplies no day. Counting it in grain's numerator while it
      cannot appear in the denominator would inflate the month's grain and
      manufacture bloat out of an imprecise date;
    - year-, quarter- or range-dated — placeable in no month at all. Reported
      per year, because a year carrying a large bucket of these reads thinner
      per-month than it is, and that has to sit next to the verdict rather than
      silently deflating it.
    """
    with open(history_path) as f:
        data = json.load(f)
    per_month: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    undayed: dict[str, int] = collections.Counter()
    vague: dict[str, int] = collections.Counter()
    for m in data.get("milestones", []):
        d = (m.get("date") or "").lstrip("~")
        if len(d) == 10 and d[4] == "-" and d[7] == "-":
            per_month[d[:7]][d] += 1
            continue
        if len(d) == 7 and d[4] == "-" and d[5:7].isdigit():
            undayed[d] += 1
            continue
        parsed = coverage.parse_milestone_date(d)
        if parsed:
            vague[str(parsed[0])] += 1
    return per_month, undayed, vague


def build_rows(sources_dir: Path, history_path: Path) -> list[dict]:
    active = active_days_by_month(sources_dir)
    per_month, undayed, vague = milestone_days_by_month(history_path)

    months = set()
    for table in active.values():
        months |= set(table)
    months |= set(per_month) | set(undayed)

    rows = []
    for ym in sorted(months):
        days = {label: active[label].get(ym, 0) for label, *_ in SIGNALS}
        active_days = max(days.values()) if days else 0
        driver = max(days, key=lambda k: days[k]) if active_days else "—"
        # Era is the capture denominator's nature, not a date range: telegram is
        # active nearly every day, email only on days mail arrived.
        era = "tg" if driver == "telegram" else "email"
        counter = per_month.get(ym, collections.Counter())
        day_dated = sum(counter.values())
        m_days = len(counter)
        no_day = undayed.get(ym, 0)
        rows.append({
            "month": ym,
            "era": era,
            "driver": driver,
            "active_days": active_days,
            "milestones": day_dated + no_day,
            "day_dated": day_dated,
            "undayed": no_day,
            "milestone_days": m_days,
            "max_per_day": max(counter.values()) if counter else 0,
            "grain": round(day_dated / m_days, 2) if m_days else None,
            "capture": round(m_days / active_days, 3) if active_days else None,
            "vague_in_year": vague.get(ym[:4], 0),
        })
    return rows


def era_baselines(rows: list[dict]) -> dict[str, dict]:
    """Median grain and capture per era, computed from the rows themselves."""
    out = {}
    for era in ("email", "tg"):
        grains = [r["grain"] for r in rows if r["era"] == era and r["grain"]]
        captures = [r["capture"] for r in rows if r["era"] == era and r["capture"] is not None]
        if not grains or not captures:
            continue
        out[era] = {
            "n_months": len([r for r in rows if r["era"] == era]),
            "grain_median": round(statistics.median(grains), 3),
            "capture_median": round(statistics.median(captures), 3),
            "bloat_at": round(statistics.median(grains) * BLOAT_GRAIN_MULTIPLE, 3),
            "under_at": round(statistics.median(captures) * UNDER_CAPTURE_MULTIPLE, 3),
        }
    return out


def verdict(row: dict, baselines: dict[str, dict]) -> str:
    base = baselines.get(row["era"])
    if not base or not row["active_days"]:
        return "NO_SIGNAL"
    if not row["milestones"]:
        return "EMPTY"
    gradable_grain = row["day_dated"] >= GRAIN_MIN_MILESTONES
    gradable_capture = row["active_days"] >= CAPTURE_MIN_ACTIVE_DAYS
    if gradable_grain and row["grain"] and row["grain"] >= base["bloat_at"]:
        return "BLOAT"
    if gradable_capture and row["capture"] is not None and row["capture"] <= base["under_at"]:
        return "UNDER"
    if not gradable_grain and not gradable_capture:
        return "THIN_SIGNAL"
    return "OK"


def runs(months: list[str]) -> list[str]:
    """Collapse a sorted month list into consecutive runs for readability."""
    out, start, prev = [], None, None
    for ym in months:
        y, m = int(ym[:4]), int(ym[5:7])
        ordinal = y * 12 + m
        if start is None:
            start, prev = ym, ordinal
            continue
        if ordinal == prev + 1:
            prev = ordinal
            continue
        out.append(start if start == _from_ordinal(prev) else f"{start}→{_from_ordinal(prev)}")
        start, prev = ym, ordinal
    if start is not None:
        out.append(start if start == _from_ordinal(prev) else f"{start}→{_from_ordinal(prev)}")
    return out


def _from_ordinal(ordinal: int) -> str:
    y, m = divmod(ordinal - 1, 12)
    return f"{y:04d}-{m + 1:02d}"


MARKERS = {"BLOAT": "🟠", "UNDER": "🔴", "OK": "🟢", "EMPTY": "  ",
           "NO_SIGNAL": "⚪", "THIN_SIGNAL": "⚪"}


def self_check(rows: list[dict], baselines: dict[str, dict]) -> int:
    """Regression assertions: the axes must be independent of the ratio, and the
    run-collapser must not lose or invent months."""
    failures = []

    for era, base in baselines.items():
        if not 0 < base["capture_median"] <= 1:
            failures.append(f"{era} capture median {base['capture_median']} outside (0, 1]")
        if base["grain_median"] < 1:
            failures.append(f"{era} grain median {base['grain_median']} < 1 (impossible: "
                            "milestones cannot be fewer than the days they fall on)")

    for r in rows:
        if r["milestone_days"] > r["day_dated"]:
            failures.append(f"{r['month']}: milestone_days > day_dated milestones")
        if r["capture"] is not None and r["capture"] < 0:
            failures.append(f"{r['month']}: negative capture")
        if r["milestones"] != r["day_dated"] + r["undayed"]:
            failures.append(f"{r['month']}: milestone total != day_dated + undayed")

    for r in rows:
        if r["verdict"] == "BLOAT" and r["day_dated"] < GRAIN_MIN_MILESTONES:
            failures.append(f"{r['month']}: BLOAT on {r['day_dated']} day-dated milestones "
                            f"(below GRAIN_MIN_MILESTONES={GRAIN_MIN_MILESTONES})")
        if r["verdict"] == "UNDER" and r["active_days"] < CAPTURE_MIN_ACTIVE_DAYS:
            failures.append(f"{r['month']}: UNDER on {r['active_days']} active days "
                            f"(below CAPTURE_MIN_ACTIVE_DAYS={CAPTURE_MIN_ACTIVE_DAYS})")

    sample = ["2019-01", "2019-02", "2019-03", "2021-07", "2022-01", "2022-02"]
    got = runs(sample)
    if got != ["2019-01→2019-03", "2021-07", "2022-01→2022-02"]:
        failures.append(f"runs() collapsed {sample} to {got}")

    print(f"months={len(rows)} eras={ {e: b['n_months'] for e, b in baselines.items()} }")
    for era, base in baselines.items():
        print(f"  {era}: grain median={base['grain_median']} bloat_at={base['bloat_at']} "
              f"capture median={base['capture_median']} under_at={base['under_at']}")
    for f in failures:
        print(f"  ! {f}")
    print(f"density_self_check={'PASS' if not failures else 'FAIL'}")
    return 0 if not failures else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--year", type=int, help="Limit the table to a single year")
    parser.add_argument("--from-year", type=int)
    parser.add_argument("--to-year", type=int)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--history", type=Path, default=paths.HISTORY)
    parser.add_argument("--sources-dir", type=Path, default=Path("sources"))
    parser.add_argument("--self-check", action="store_true")
    args = parser.parse_args()

    if not args.history.exists():
        print(f"ERROR: history not found: {args.history}", file=sys.stderr)
        return 2

    # Baselines are always computed over every month on file: a median taken
    # from a single requested year would score that year against itself.
    rows = build_rows(args.sources_dir, args.history)
    baselines = era_baselines(rows)
    for r in rows:
        r["verdict"] = verdict(r, baselines)

    if args.self_check:
        return self_check(rows, baselines)

    shown = rows
    if args.year:
        shown = [r for r in rows if r["month"].startswith(str(args.year))]
    else:
        if args.from_year:
            shown = [r for r in shown if int(r["month"][:4]) >= args.from_year]
        if args.to_year:
            shown = [r for r in shown if int(r["month"][:4]) <= args.to_year]

    if args.json:
        print(json.dumps({"baselines": baselines, "rows": shown}, indent=2, ensure_ascii=False))
        return 0

    print("\n## Density audit — underreporting vs bloat, per month\n")
    print(f"{'Month':8} {'Era':6} {'ActD':>5} {'Mils':>5} {'NoDay':>6} {'MDays':>6} {'Max/d':>6} "
          f"{'Grain':>6} {'Capture':>8}  Verdict")
    print("-" * 86)
    for r in shown:
        grain = f"{r['grain']:.2f}" if r["grain"] else "—"
        cap = f"{r['capture'] * 100:.0f}%" if r["capture"] is not None else "—"
        print(f"{r['month']:8} {r['era']:6} {r['active_days']:5} {r['milestones']:5} "
              f"{r['undayed']:6} {r['milestone_days']:6} {r['max_per_day']:6} {grain:>6} {cap:>8}  "
              f"{MARKERS.get(r['verdict'], '')} {r['verdict']}")

    print("\nEra baselines (median over every month on file, both axes):")
    for era, base in baselines.items():
        print(f"  {era:6} n={base['n_months']:3}  grain median={base['grain_median']:.2f} "
              f"→ BLOAT at ≥{base['bloat_at']:.2f}   "
              f"capture median={base['capture_median'] * 100:.0f}% "
              f"→ UNDER at ≤{base['under_at'] * 100:.0f}%")

    under = [r["month"] for r in shown if r["verdict"] == "UNDER"]
    bloat = [r["month"] for r in shown if r["verdict"] == "BLOAT"]
    print(f"\nUNDER ({len(under)} months): " + (", ".join(runs(under)) or "none"))
    print(f"BLOAT ({len(bloat)} months): " + (", ".join(runs(bloat)) or "none"))

    vague = {r["month"][:4]: r["vague_in_year"] for r in shown if r["vague_in_year"]}
    if vague:
        print("\nUndated milestones by year (in no month, so they deflate every month of that year):")
        print("  " + ", ".join(f"{y}={n}" for y, n in sorted(vague.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
