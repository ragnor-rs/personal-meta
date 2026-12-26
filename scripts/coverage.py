#!/usr/bin/env python3
"""Multi-signal extraction coverage report.

Replaces the deprecated `telegram_messages / divisor` formula. Computes expected
milestone counts from mechanical, per-day signals across all source databases:

  expected = max(
      emails / weight,              # corpus.toml: email_weights
      telegram_active_days * k,     # corpus.toml: telegram_day_weight
      notes_count,                  # 1:1 when notes dominate
      calendar_filtered_count,      # optional, from --calendar
  )

There is no `timeline * 1.2` term: timelines are Google Drive documents with no
local DB, so this tool cannot compute one. The rule file states the same single
formula (.claude/rules/extraction-standards.md ## Extraction Ratio Formula).

Rationale (replaces "EXPERIMENTAL" status):
  The old formula counted raw telegram messages and divided by a guessed divisor
  (200/400/600). Telegram is conversational stream — message volume scales with
  group chats and reactions, not with life events. Days-with-activity is event-
  shaped: a day with telegram traffic is a candidate milestone-producing day.

  The telegram day weight is UNCALIBRATED. Fitting it to actual milestone counts
  would make the ratio self-fulfilling — every year would score 100% by
  construction. Read the ratio as a relative signal, not an absolute one.

Output:
  Per-quarter table by default. --by-year aggregates to year-level, --by-month
  narrows to month-level (a `YYYY-QN` milestone is too coarse to place in a
  month, so it lands in the YYYY-?? vague bucket rather than in an invented one).
  --from-date/--to-date scores an arbitrary window, so a short top-up
  extraction is not pooled with everything already banked in its quarter.
  Each row shows which signal drove the expected count (DRIVER column), so a
  consistent driver mismatch across quarters surfaces era transitions, and any
  `flags` entry marks a signal that has gone silent (a stale source DB lowers
  expected and inflates the ratio in the passing direction).

  --self-check runs the module's regression assertions.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

# Coefficient for telegram days-with-activity signal. Legacy constant — see the
# module docstring for why it is not re-derived from current counts.
TG_DAYS_COEFFICIENT = float(paths.CORPUS["telegram_day_weight"])

# Coverage tier thresholds. Two-sided: a floor-only band scores any excess
# as GREEN, so no amount of over-extraction or window mismatch could ever be
# surfaced. OVER starts at 150% so ordinary high-variance
# years are not flagged. Mirrored in extraction-standards.md ## Extraction
# Ratio Thresholds and in quality-gates.md E6.
GREEN_THRESHOLD = 0.80
YELLOW_THRESHOLD = 0.50
OVER_THRESHOLD = 1.50

# Bucket granularities. The grid is keyed (year, bucket) either way, so every
# collector and the tier arithmetic are shared — only the bucket width and the
# row label change.
QUARTER = "quarter"
MONTH = "month"


def bucket_of(month: int, granularity: str = QUARTER) -> int:
    return month if granularity == MONTH else (month - 1) // 3 + 1


def tier(ratio: float | None, actual: int) -> str:
    """Single definition of the coverage tier, used at quarter, year and window
    level so the three cannot disagree."""
    if ratio is None:
        return "PRE_DIGITAL" if actual > 0 else "EMPTY"
    if ratio >= OVER_THRESHOLD:
        return "OVER"
    if ratio >= GREEN_THRESHOLD:
        return "GREEN"
    if ratio >= YELLOW_THRESHOLD:
        return "YELLOW"
    return "RED"


def email_weight(annual_emails: int) -> int:
    """Email weight, from corpus.toml. Higher volume = more noise per signal."""
    for below, weight in paths.CORPUS["email_weights"]:
        if annual_emails < below:
            return weight
    return paths.CORPUS["email_weight_max"]


@dataclass
class QuarterStats:
    year: int
    quarter: int  # bucket index within the year: 1-4 by quarter, 1-12 by month
    emails: int = 0
    tg_msgs: int = 0
    tg_days: int = 0
    notes: int = 0
    calendar: int = 0
    actual: int = 0
    annual_emails: int = 0  # for weight calculation
    label_override: str | None = None  # set for arbitrary date windows
    granularity: str = QUARTER

    @property
    def label(self) -> str:
        if self.label_override:
            return self.label_override
        if self.granularity == MONTH:
            return f"{self.year}-{self.quarter:02d}"
        return f"{self.year}-Q{self.quarter}"

    @property
    def quarter_start(self) -> str:
        m = (self.quarter - 1) * 3 + 1
        return f"{self.year}-{m:02d}-01"

    @property
    def quarter_end(self) -> str:
        if self.quarter == 4:
            return f"{self.year + 1}-01-01"
        m = self.quarter * 3 + 1
        return f"{self.year}-{m:02d}-01"

    def expected_signals(self) -> dict[str, float]:
        signals = {}
        if self.annual_emails > 0:
            w = email_weight(self.annual_emails)
            signals["email"] = self.emails / w
        if self.tg_days > 0:
            signals["tg_days"] = self.tg_days * TG_DAYS_COEFFICIENT
        if self.notes > 0:
            signals["notes"] = float(self.notes)
        if self.calendar > 0:
            signals["calendar"] = float(self.calendar)
        return signals

    def expected_max(self) -> tuple[float, str]:
        signals = self.expected_signals()
        if not signals:
            return 0.0, "—"
        driver, value = max(signals.items(), key=lambda kv: kv[1])
        return value, driver

    def ratio(self) -> float | None:
        exp, _ = self.expected_max()
        if exp <= 0:
            return None
        return self.actual / exp

    def status(self) -> str:
        return tier(self.ratio(), self.actual)


def parse_milestone_date(date_str: str) -> tuple[int, int] | None:
    """Return (year, quarter) for a milestone date. Returns None if unparseable.
    Vague dates (year-only, YYYY-YYYY range, decade) return (year, 0) — caller
    counts these in a separate year-only bucket."""
    if not date_str:
        return None
    d = date_str.lstrip("~")
    if not (len(d) >= 4 and d[:4].isdigit()):
        return None
    year = int(d[:4])
    # Year-only
    if len(d) == 4:
        return (year, 0)
    if d[4] != "-":
        return (year, 0)
    # YYYY-YYYY range
    if len(d) == 9 and d[5:9].isdigit():
        return (year, 0)
    # YYYY-QN
    if len(d) >= 7 and d[5] == "Q" and d[6].isdigit():
        q = int(d[6])
        if 1 <= q <= 4:
            return (year, q)
        return (year, 0)
    # YYYY-MM or YYYY-MM-DD
    if len(d) >= 7 and d[5:7].isdigit():
        month = int(d[5:7])
        if 1 <= month <= 12:
            return (year, (month - 1) // 3 + 1)
    return (year, 0)


def parse_milestone_bucket(date_str: str, granularity: str = QUARTER) -> tuple[int, int] | None:
    """(year, bucket) for a milestone date at the requested granularity.

    Bucket 0 means "dated too vaguely to place in this bucket width", and what
    counts as vague depends on the width: a `YYYY-QN` date places fine in a
    quarter grid and not at all in a month grid. Assigning such a milestone to
    a month would invent a numerator the date does not support.
    """
    parsed = parse_milestone_date(date_str)
    if parsed is None or granularity != MONTH:
        return parsed
    year, quarter = parsed
    if quarter == 0:
        return (year, 0)
    d = date_str.lstrip("~")
    if len(d) >= 7 and d[4] == "-" and d[5:7].isdigit():
        return (year, int(d[5:7]))
    return (year, 0)  # YYYY-QN — a quarter is not a month


def collect_email_stats(db_path: Path, quarters: dict[tuple[int, int], QuarterStats],
                        granularity: str = QUARTER) -> None:
    if not db_path.exists():
        return
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    cur = conn.cursor()
    # Annual totals for weight
    cur.execute("SELECT substr(date_parsed,1,4), COUNT(*) FROM emails WHERE date_parsed IS NOT NULL GROUP BY 1")
    annual = {int(y): n for y, n in cur.fetchall() if y and y.isdigit()}
    # Per-quarter
    cur.execute("SELECT substr(date_parsed,1,7), COUNT(*) FROM emails WHERE date_parsed IS NOT NULL GROUP BY 1")
    for ym, n in cur.fetchall():
        if not ym or len(ym) < 7:
            continue
        try:
            y, m = int(ym[:4]), int(ym[5:7])
        except ValueError:
            continue
        key = (y, bucket_of(m, granularity))
        if key in quarters:
            quarters[key].emails += n
            quarters[key].annual_emails = annual.get(y, 0)
    conn.close()


def collect_telegram_stats(db_path: Path, quarters: dict[tuple[int, int], QuarterStats],
                           granularity: str = QUARTER) -> None:
    if not db_path.exists():
        return
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    cur = conn.cursor()
    cur.execute(
        "SELECT substr(date,1,7), COUNT(*), COUNT(DISTINCT substr(date,1,10)) "
        "FROM messages WHERE date IS NOT NULL GROUP BY 1"
    )
    for ym, total, days in cur.fetchall():
        if not ym or len(ym) < 7:
            continue
        try:
            y, m = int(ym[:4]), int(ym[5:7])
        except ValueError:
            continue
        key = (y, bucket_of(m, granularity))
        if key in quarters:
            quarters[key].tg_msgs += total
            quarters[key].tg_days += days
    conn.close()


def collect_notes_stats(db_path: Path, quarters: dict[tuple[int, int], QuarterStats],
                        granularity: str = QUARTER) -> None:
    if not db_path.exists():
        return
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    cur = conn.cursor()
    cur.execute(
        "SELECT substr(created_date,1,7), COUNT(*) FROM notes WHERE created_date IS NOT NULL GROUP BY 1"
    )
    for ym, n in cur.fetchall():
        if not ym or len(ym) < 7:
            continue
        try:
            y, m = int(ym[:4]), int(ym[5:7])
        except ValueError:
            continue
        key = (y, bucket_of(m, granularity))
        if key in quarters:
            quarters[key].notes += n
    conn.close()


def collect_calendar_stats(json_path: Path, quarters: dict[tuple[int, int], QuarterStats],
                           granularity: str = QUARTER) -> None:
    if not json_path or not json_path.exists():
        return
    with open(json_path) as f:
        data = json.load(f)
    # Accept either list of milestone-candidate dicts (from calendar_filter.py)
    # or a {"events": [...]} shape (raw gcal output).
    items = data if isinstance(data, list) else data.get("events", [])
    for item in items:
        date_str = item.get("date") or item.get("start", {}).get("dateTime") or item.get("start", {}).get("date")
        if not date_str:
            continue
        date_str = date_str[:10]
        try:
            y, m = int(date_str[:4]), int(date_str[5:7])
        except (ValueError, IndexError):
            continue
        key = (y, bucket_of(m, granularity))
        if key in quarters:
            quarters[key].calendar += 1


def collect_milestone_counts(
    history_path: Path, quarters: dict[tuple[int, int], QuarterStats],
    granularity: str = QUARTER
) -> dict[int, int]:
    """Returns the vague-date bucket (bucket 0) for dates too coarse to place."""
    with open(history_path) as f:
        data = json.load(f)
    year_only = defaultdict(int)
    for m in data.get("milestones", []):
        parsed = parse_milestone_bucket(m.get("date", ""), granularity)
        if parsed is None:
            continue
        y, q = parsed
        if q == 0:
            year_only[y] += 1
            continue
        if (y, q) in quarters:
            quarters[(y, q)].actual += 1
    return year_only


def collect_window(
    sources_dir: Path,
    history_path: Path,
    calendar_path: Path | None,
    from_date: str,
    to_date: str,
) -> tuple[QuarterStats, int]:
    """Signals and milestones for an arbitrary [from_date, to_date] window.

    The quarter grid pools a short top-up extraction with every milestone
    already banked in that quarter, so with a two-sided band the newest window
    still cannot be scored on its own. This collects both sides of the ratio on
    the same day bounds instead.

    Milestones whose date is too vague to fall inside the window (year-only,
    month-only, YYYY-QN) are NOT counted — they are returned as an excluded
    count, because assigning them to the window would inflate the numerator
    with work that may predate it.
    """
    y_from, y_to = int(from_date[:4]), int(to_date[:4])
    ws = QuarterStats(
        year=y_from,
        quarter=(int(from_date[5:7]) - 1) // 3 + 1,
        label_override=f"{from_date}→{to_date}",
    )

    emails_db = sources_dir / "emails.db"
    if emails_db.exists():
        conn = sqlite3.connect(f"file:{emails_db}?mode=ro", uri=True)
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) FROM emails WHERE date_parsed IS NOT NULL "
            "AND substr(date_parsed,1,10) BETWEEN ? AND ?",
            (from_date, to_date),
        )
        ws.emails = cur.fetchone()[0]
        # Weight is an annual property; use the busiest year the window spans.
        cur.execute(
            "SELECT substr(date_parsed,1,4), COUNT(*) FROM emails WHERE date_parsed IS NOT NULL "
            "GROUP BY 1"
        )
        annual = {int(y): n for y, n in cur.fetchall() if y and y.isdigit()}
        ws.annual_emails = max((annual.get(y, 0) for y in range(y_from, y_to + 1)), default=0)
        conn.close()

    tg_db = sources_dir / "telegram.db"
    if tg_db.exists():
        conn = sqlite3.connect(f"file:{tg_db}?mode=ro", uri=True)
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*), COUNT(DISTINCT substr(date,1,10)) FROM messages "
            "WHERE date IS NOT NULL AND substr(date,1,10) BETWEEN ? AND ?",
            (from_date, to_date),
        )
        ws.tg_msgs, ws.tg_days = cur.fetchone()
        conn.close()

    notes_db = sources_dir / "notes.db"
    if notes_db.exists():
        conn = sqlite3.connect(f"file:{notes_db}?mode=ro", uri=True)
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) FROM notes WHERE created_date IS NOT NULL "
            "AND substr(created_date,1,10) BETWEEN ? AND ?",
            (from_date, to_date),
        )
        ws.notes = cur.fetchone()[0]
        conn.close()

    if calendar_path and calendar_path.exists():
        with open(calendar_path) as f:
            data = json.load(f)
        items = data if isinstance(data, list) else data.get("events", [])
        for item in items:
            date_str = item.get("date") or item.get("start", {}).get("dateTime") or item.get("start", {}).get("date")
            if date_str and from_date <= date_str[:10] <= to_date:
                ws.calendar += 1

    excluded = 0
    with open(history_path) as f:
        history = json.load(f)
    for m in history.get("milestones", []):
        d = (m.get("date") or "").lstrip("~")
        if len(d) == 10 and d[4] == "-" and d[7] == "-":
            if from_date <= d <= to_date:
                ws.actual += 1
            continue
        parsed = parse_milestone_date(d)
        if parsed is None:
            continue
        # Vaguer than a day: count as excluded when its year could overlap.
        if y_from <= parsed[0] <= y_to:
            excluded += 1
    return ws, excluded


def build_quarter_grid(min_year: int, max_year: int,
                       granularity: str = QUARTER) -> dict[tuple[int, int], QuarterStats]:
    grid = {}
    buckets = 12 if granularity == MONTH else 4
    for y in range(min_year, max_year + 1):
        for b in range(1, buckets + 1):
            grid[(y, b)] = QuarterStats(year=y, quarter=b, granularity=granularity)
    return grid


def determine_year_range(history_path: Path) -> tuple[int, int]:
    with open(history_path) as f:
        data = json.load(f)
    years = []
    for m in data.get("milestones", []):
        parsed = parse_milestone_date(m.get("date", ""))
        if parsed:
            years.append(parsed[0])
    if not years:
        from datetime import date
        return (date.today().year, date.today().year)
    return (min(years), max(years))


def format_quarter_row(qs: QuarterStats) -> dict:
    exp, driver = qs.expected_max()
    ratio = qs.ratio()
    return {
        "label": qs.label,
        "signals": {k: round(v, 1) for k, v in qs.expected_signals().items()},
        "emails": qs.emails,
        "tg_msgs": qs.tg_msgs,
        "tg_days": qs.tg_days,
        "notes": qs.notes,
        "calendar": qs.calendar,
        "expected": round(exp, 1) if exp else 0,
        "driver": driver,
        "actual": qs.actual,
        "ratio": f"{ratio * 100:.0f}%" if ratio is not None else "—",
        "status": qs.status(),
    }


def aggregate_year(quarters: list[QuarterStats], year_only_count: int = 0) -> dict:
    """Aggregate four quarters into a year-level row. year_only_count handles
    vague-dated milestones (date == 'YYYY' without month/quarter)."""
    if not quarters:
        return {}
    y = quarters[0].year
    emails = sum(q.emails for q in quarters)
    tg_msgs = sum(q.tg_msgs for q in quarters)
    tg_days = sum(q.tg_days for q in quarters)
    notes = sum(q.notes for q in quarters)
    cal = sum(q.calendar for q in quarters)
    actual = sum(q.actual for q in quarters) + year_only_count
    # max(), not quarters[0]: annual_emails is stamped onto a quarter only when
    # that quarter itself has email traffic, so reading Q1 dropped the email
    # signal entirely for any year whose Q1 was silent (expected 0 ->
    # PRE_DIGITAL -> E6 FAIL). Every non-zero value here is the same number by
    # construction, so max() is exact rather than a heuristic.
    annual_emails = max((q.annual_emails for q in quarters), default=0)
    # Recompute expected at year level
    signals = {}
    if annual_emails > 0:
        signals["email"] = annual_emails / email_weight(annual_emails)
    if tg_days > 0:
        signals["tg_days"] = tg_days * TG_DAYS_COEFFICIENT
    if notes > 0:
        signals["notes"] = float(notes)
    if cal > 0:
        signals["calendar"] = float(cal)
    if signals:
        driver, expected = max(signals.items(), key=lambda kv: kv[1])
    else:
        driver, expected = "—", 0.0
    ratio = actual / expected if expected > 0 else None
    status = tier(ratio, actual)
    return {
        "label": str(y),
        "signals": {k: round(v, 1) for k, v in signals.items()},
        "emails": emails,
        "tg_msgs": tg_msgs,
        "tg_days": tg_days,
        "notes": notes,
        "calendar": cal,
        "expected": round(expected, 1) if expected else 0,
        "driver": driver,
        "actual": actual,
        "ratio": f"{ratio * 100:.0f}%" if ratio is not None else "—",
        "status": status,
    }


STATUS_COLORS = {
    "GREEN": "🟢",
    "YELLOW": "🟡",
    "OVER": "🟠",
    "RED": "🔴",
    "PRE_DIGITAL": "⚪",
    "STALE": "⚫",
    "VAGUE_DATE": "🔵",
    "EMPTY": "  ",
}


STALE_SIGNAL_SHARE = 0.25


def annotate_stale_signals(rows: list[dict]) -> None:
    """Flag a row where a signal that materially drove the previous period now
    contributes 0. A stale source DB lowers
    `expected`, which inflates the ratio in the passing direction — the one
    direction a coverage gate cannot notice on its own.

    A flagged row is downgraded to STALE **only when the missing signal would
    have decided `expected`** — that is, when its last known value exceeds the
    surviving maximum. `expected` is a max(), so a signal that was never the
    largest term changes nothing by disappearing, and marking such a row
    unscored would discard a ratio that is in fact sound. When the missing
    signal WOULD have dominated, the denominator is provably too small and the
    ratio is not a measurement at all, so it must not be scored GREEN or OVER.
    """
    prev = None
    for row in rows:
        row.setdefault("flags", [])
        sig = row.get("signals") or {}
        # A vague-date row is a bucket for undated milestones, not a period: it
        # has no signals by construction, so every signal reads as "dropped to
        # 0" and the row is relabelled STALE over a source that never stopped.
        # It is skipped as `prev` too — otherwise it stands between one period
        # and the next and no real drop is ever compared across it.
        if row.get("status") == "VAGUE_DATE":
            continue
        # A period with no signals AND no milestones has not happened yet (or
        # predates every source); that is not a stale DB.
        if not sig and not row.get("actual"):
            continue
        if prev is not None:
            prev_sig = prev.get("signals") or {}
            prev_expected = prev.get("expected") or 0
            for name, value in prev_sig.items():
                if sig.get(name, 0) == 0 and prev_expected and value / prev_expected >= STALE_SIGNAL_SHARE:
                    decisive = value > (row.get("expected") or 0)
                    row["flags"].append(
                        f"{name} signal dropped to 0 (was {value} in {prev['label']}) — "
                        "stale source DB lowers expected and inflates the ratio"
                        + ("; it would have set expected, so this ratio is unscored"
                           if decisive else "; it was not the deciding signal, ratio still stands")
                    )
                    if decisive:
                        row["status"] = "STALE"
        prev = row


def self_check(history: Path, sources_dir: Path) -> int:
    """Regression assertions for the arithmetic this module got wrong before.

    Run: python3 scripts/coverage.py --self-check
    """
    failures = []
    # Reads a real corpus: a year whose email traffic starts mid-year must not be
    # reported PRE_DIGITAL, so the year under test is the one holding the first email. With no emails.db there is
    # no signal to stamp, so the assertion would fail on its own premise rather than
    # on the arithmetic it guards. Skipped visibly — never silently dropped, and
    # never counted as a pass.
    corpus = (sources_dir / "emails.db").exists()

    # Quarters before the first email carry no annual_emails stamp. Reading
    # quarters[0] drops the email signal for the whole year and
    # reports the year PRE_DIGITAL with expected=0, failing gate E6.
    first, last = determine_year_range(history)
    if corpus:
        con = sqlite3.connect(f"file:{sources_dir / 'emails.db'}?mode=ro", uri=True)
        row = con.execute("SELECT MIN(date_parsed) FROM emails").fetchone()
        con.close()
        first = int(row[0][:4]) if row and row[0] else first
    quarters = build_quarter_grid(first, first)
    collect_email_stats(sources_dir / "emails.db", quarters)
    collect_telegram_stats(sources_dir / "telegram.db", quarters)
    collect_notes_stats(sources_dir / "notes.db", quarters)
    year_only = collect_milestone_counts(history, quarters)
    qs = [quarters[(first, q)] for q in range(1, 5)]
    year_row = aggregate_year(qs, year_only.get(first, 0))
    q_drivers = {q.expected_max()[1] for q in qs if q.expected_max()[0] > 0}
    if corpus:
        if year_row["expected"] <= 0:
            failures.append(f"{first} year row expected={year_row['expected']} (must be > 0)")
        if year_row["driver"] not in q_drivers:
            failures.append(
                f"{first} year driver {year_row['driver']!r} not among quarter drivers {sorted(q_drivers)}"
            )
    if year_row["actual"] != sum(q.actual for q in qs) + year_only.get(first, 0):
        failures.append("first-year actual != sum of quarter actuals + year-only bucket")

    # Month width must conserve both sides of the ratio: the same milestones and
    # the same signal totals, only redistributed into narrower buckets. A month
    # grid that quietly drops a `YYYY-QN` milestone (unplaceable in a month) or
    # double-counts one would make every monthly ratio unreadable.
    year = last
    q_grid = build_quarter_grid(year, year)
    m_grid = build_quarter_grid(year, year, MONTH)
    for grid, gran in ((q_grid, QUARTER), (m_grid, MONTH)):
        collect_email_stats(sources_dir / "emails.db", grid, gran)
        collect_telegram_stats(sources_dir / "telegram.db", grid, gran)
        collect_notes_stats(sources_dir / "notes.db", grid, gran)
    q_vague = collect_milestone_counts(history, q_grid, QUARTER).get(year, 0)
    m_vague = collect_milestone_counts(history, m_grid, MONTH).get(year, 0)
    q_total = sum(s.actual for s in q_grid.values()) + q_vague
    m_total = sum(s.actual for s in m_grid.values()) + m_vague
    if q_total != m_total:
        failures.append(f"{year} milestones quarter-width={q_total} month-width={m_total} (must match)")
    for field in ("emails", "tg_msgs", "tg_days", "notes"):
        q_sum = sum(getattr(s, field) for s in q_grid.values())
        m_sum = sum(getattr(s, field) for s in m_grid.values())
        if q_sum != m_sum:
            failures.append(f"{year} {field} quarter-width={q_sum} month-width={m_sum} (must match)")
    if m_vague < q_vague:
        failures.append(f"{year} month-width vague bucket {m_vague} < quarter-width {q_vague}")

    # Two-sided band: the tier function must not call 500% GREEN.
    for ratio, expect in ((0.30, "RED"), (0.60, "YELLOW"), (1.30, "GREEN"),
                          (1.49, "GREEN"), (1.50, "OVER"), (5.00, "OVER")):
        got = tier(ratio, 1)
        if got != expect:
            failures.append(f"tier({ratio}) = {got}, expected {expect}")

    print(f"{first} year row: expected={year_row['expected']} driver={year_row['driver']} "
          f"actual={year_row['actual']} ratio={year_row['ratio']} status={year_row['status']}"
          + ("" if corpus else "   [signal assertions SKIPPED — no corpus]"))
    print(f"{first} quarter drivers: {sorted(q_drivers)}")
    print(f"{year} bucket conservation: quarter-width={q_total} month-width={m_total} "
          f"(vague {q_vague} -> {m_vague})")
    for f in failures:
        print(f"  ! {f}")
    print(f"coverage_self_check={'PASS' if not failures else 'FAIL'}")
    return 0 if not failures else 1


def print_table(rows: list[dict], title: str) -> None:
    print(f"\n## {title}\n")
    headers = ["Period", "Emails", "TG_msgs", "TG_days", "Notes", "Cal", "Actual", "Expected", "Driver", "Ratio", "Status"]
    widths = [max(9, *(len(r["label"]) + 1 for r in rows)) if rows else 9, 7, 9, 8, 6, 5, 7, 9, 9, 6, 12]
    print(" ".join(h.ljust(w) for h, w in zip(headers, widths)))
    print("-" * (sum(widths) + len(widths)))
    for r in rows:
        marker = STATUS_COLORS.get(r["status"], "")
        cells = [
            r["label"],
            str(r["emails"]),
            str(r["tg_msgs"]),
            str(r["tg_days"]),
            str(r["notes"]),
            str(r["calendar"]),
            str(r["actual"]),
            str(r["expected"]),
            r["driver"],
            r["ratio"],
            f"{marker} {r['status']}",
        ]
        print(" ".join(c.ljust(w) for c, w in zip(cells, widths)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--year", type=int, help="Limit to a single year")
    parser.add_argument("--from-year", type=int, help="Start year (inclusive)")
    parser.add_argument("--to-year", type=int, help="End year (inclusive)")
    parser.add_argument("--from-date", help="Window start, YYYY-MM-DD (inclusive) — scores an arbitrary extraction window instead of the enclosing quarter")
    parser.add_argument("--to-date", help="Window end, YYYY-MM-DD (inclusive)")
    parser.add_argument("--by-year", action="store_true", help="Aggregate to year level instead of per-quarter")
    parser.add_argument("--by-month", action="store_true", help="Bucket by month instead of per-quarter")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of human table")
    parser.add_argument("--calendar", type=Path, help="Path to gcal events JSON (raw or filtered)")
    parser.add_argument("--history", type=Path, default=paths.HISTORY)
    # paths.SOURCES_DIR, not a cwd-relative "sources": run from anywhere else the
    # relative path finds nothing, every signal collector returns silently, and
    # every row reports expected=0 — PRE_DIGITAL or EMPTY, which reads as a verdict
    # rather than as "the corpus was never opened".
    parser.add_argument("--sources-dir", type=Path, default=paths.SOURCES_DIR)
    parser.add_argument("--self-check", action="store_true", help="Run the module's regression assertions and exit")
    args = parser.parse_args()

    if not args.history.exists():
        print(f"ERROR: history not found: {args.history}", file=sys.stderr)
        return 2

    if args.self_check:
        return self_check(args.history, args.sources_dir)

    if args.by_month and args.by_year:
        print("ERROR: --by-month and --by-year are different bucket widths; pass one", file=sys.stderr)
        return 2

    if bool(args.from_date) != bool(args.to_date):
        print("ERROR: --from-date and --to-date must be given together", file=sys.stderr)
        return 2
    for flag, value in (("--from-date", args.from_date), ("--to-date", args.to_date)):
        if value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            print(f"ERROR: {flag} must be YYYY-MM-DD, got {value!r}", file=sys.stderr)
            return 2

    if args.from_date and not (args.year or args.from_year or args.to_year):
        # Default the grid to the years the window spans.
        args.from_year = int(args.from_date[:4])
        args.to_year = int(args.to_date[:4])

    if args.year:
        min_year = max_year = args.year
    else:
        detected_min, detected_max = determine_year_range(args.history)
        min_year = args.from_year or detected_min
        max_year = args.to_year or detected_max

    # One extra year on the left: it is never printed, it only gives
    # annotate_stale_signals a previous period to compare against, so a
    # single-year run (`--year 2026`) still surfaces "emails dropped to 0".
    context_year = min_year - 1
    granularity = MONTH if args.by_month else QUARTER
    buckets = 12 if args.by_month else 4
    quarters = build_quarter_grid(context_year, max_year, granularity)
    collect_email_stats(args.sources_dir / "emails.db", quarters, granularity)
    collect_telegram_stats(args.sources_dir / "telegram.db", quarters, granularity)
    collect_notes_stats(args.sources_dir / "notes.db", quarters, granularity)
    if args.calendar:
        collect_calendar_stats(args.calendar, quarters, granularity)
    year_only = collect_milestone_counts(args.history, quarters, granularity)

    if args.by_year:
        rows = []
        for y in range(context_year, max_year + 1):
            qs = [quarters[(y, q)] for q in range(1, 5)]
            rows.append(aggregate_year(qs, year_only.get(y, 0)))
    else:
        rows = []
        for y in range(context_year, max_year + 1):
            for b in range(1, buckets + 1):
                row = format_quarter_row(quarters[(y, b)])
                rows.append(row)
            if year_only.get(y):
                rows.append({
                    "label": f"{y}-??",
                    "emails": 0, "tg_msgs": 0, "tg_days": 0, "notes": 0, "calendar": 0,
                    "expected": 0, "driver": "—",
                    "actual": year_only[y], "ratio": "—", "status": "VAGUE_DATE",
                })

    annotate_stale_signals(rows)
    rows = [r for r in rows if not r["label"].startswith(str(context_year))]

    window_row = None
    window_excluded = 0
    if args.from_date:
        ws, window_excluded = collect_window(
            args.sources_dir, args.history, args.calendar, args.from_date, args.to_date
        )
        window_row = format_quarter_row(ws)
        window_row["flags"] = []
        rows = rows + [window_row]

    if args.json:
        out = {
            "coefficient_tg_days": TG_DAYS_COEFFICIENT,
            "thresholds": {"green": GREEN_THRESHOLD, "yellow": YELLOW_THRESHOLD, "over": OVER_THRESHOLD},
            "rows": rows,
        }
        if window_row is not None:
            out["window"] = {
                "from": args.from_date,
                "to": args.to_date,
                "row": window_row,
                "excluded_vague_dated_milestones": window_excluded,
            }
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        title = "Coverage by year" if args.by_year else ("Coverage by month" if args.by_month else "Coverage by quarter")
        if args.year:
            title += f" ({args.year})"
        elif args.from_year or args.to_year:
            title += f" ({min_year}-{max_year})"
        print_table(rows, title)
        # Summary tallies
        tallies = defaultdict(int)
        for r in rows:
            tallies[r["status"]] += 1
        print()
        print("Tally:", " · ".join(f"{STATUS_COLORS.get(k, '')} {k}={v}" for k, v in sorted(tallies.items())))
        flagged = [(r["label"], f) for r in rows for f in r.get("flags", [])]
        if flagged:
            print()
            print("Signal flags:")
            for label, note in flagged:
                print(f"  ! {label}: {note}")
        if window_row is not None:
            print()
            print(f"Window {args.from_date}→{args.to_date}: milestones excluded as too vague to place "
                  f"in the window = {window_excluded} (not counted in the window ratio)")
        print(f"\nTG-days coefficient: {TG_DAYS_COEFFICIENT} (legacy constant, see "
              f".claude/rules/extraction-standards.md ## Extraction Ratio Formula)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
