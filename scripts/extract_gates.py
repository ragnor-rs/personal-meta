#!/usr/bin/env python3
"""Extraction gates E1-E23 that can be evaluated from the profile files, in one pass.

Why this exists
---------------
Every one of these gates used to be an inline snippet in
`.claude/rules/quality-gates.md` carrying a literal `YEAR` placeholder. Six of
them (E1, E2, E5, E7, E12, E13) select milestones with
`startswith("YEAR")`, which selects nothing and then reports PASS over the
empty set — and their output was a bare `0` with no denominator, so a reported
`0` could not be told apart from "nothing was examined". Partial substitution
was the realistic failure: the year is buried mid-string in four ~200-char jq
one-liners and inside a quoted python heredoc.

This script takes the scope as an argument instead, selects the in-scope
milestones ONCE, and hard-FAILs on an empty selection before scoring anything.
Every gate line prints its denominator.

Read-only: it opens profile/*.json and never writes them.

Usage
-----
    python3 scripts/extract_gates.py --year 2019
    python3 scripts/extract_gates.py --quarter 2026-Q3

Exit code is 0 only when every gate PASSes.

Gates covered here: E1, E2, E5, E8, E9, E10, E12, E13, E16, E17, E18, E19, E20,
E21, E22, E23. The last three additionally read the source DBs under
--sources-dir, via scripts/density_audit.py, and SKIP visibly if it is absent.
Not covered (they need inputs outside the profile files): E3/E4 (jq one-liners
in quality-gates.md), E6 (scripts/coverage.py), E7 (per-agent metadata in
$JOBS/), E14 (agent self-review flags).
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import importlib.util
import json
import re
import statistics
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent

DEFAULT_HISTORY = paths.HISTORY
DEFAULT_PEOPLE = paths.PEOPLE
DEFAULT_ACTIVE = paths.ACTIVE

# --------------------------------------------------------------------------
# Enum literals. Authoritative copies live in the schema markdown; these are
# registered in scripts/enum_drift.py, which compares them against the schema
# on every run, so a schema edit that is not mirrored here fails loudly instead
# of letting a gate accept an invalid value.
# --------------------------------------------------------------------------

# .claude/rules/categories.md -> ## Categories
VALID_CATEGORIES = {
    "career", "relationship", "family", "health", "education", "finances",
    "relocation", "travel", "recreation", "personal", "context",
}

# .claude/rules/extraction-standards.md -> ## Verification Levels
VALID_VL = {"HIGH", "MEDIUM", "LOW", "UNVERIFIED"}

# docs/people-schema.md -> ## Dunbar Layer Enum
VALID_LAYERS = {
    "support_5", "sympathy_15", "affinity_50", "active_150",
    "acquaintances_500", "recognized_1500", "dormant",
}

# docs/people-schema.md -> ## Sources Enum
VALID_SOURCES = {
    "telegram", "whatsapp", "emails", "notes", "usenet", "social", "timeline",
    "instagram", "vk", "facebook", "twitter", "drive", "calendar", "contacts",
    "obsidian", "session", "user-memory",
    "user-photos", "web-search",
}
VALID_SOURCES |= set(paths.CORPUS["extra_sources"])  # corpus.toml

# /extract permits compound source values ("emails + telegram"), so a source
# is split before membership testing.
SOURCE_SPLIT = re.compile(r"[+,;]")

# .claude/rules/extraction-standards.md -> ## Source Text Requirement
SOURCE_TEXT_CAP = 300

EMOTIONAL_FLOOR_PCT = 10.0
# Smallest scope the emotional-content floor can be applied to without demanding more
# than it states. At N milestones the cheapest way to satisfy a 10% floor is one
# affect-bearing milestone, which is 100/N percent — above the floor for every N below
# 10, and exactly the floor at N=10. See extraction-standards.md ## Emotional Content
# Requirement, which owns this figure.
EMOTIONAL_MIN_N = 10


def _load_sibling(name: str):
    """Import a sibling script by path (avoids clashing with any installed
    package of the same name, e.g. the `coverage` PyPI package)."""
    spec = importlib.util.spec_from_file_location(f"_gate_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolves annotations via sys.modules
    spec.loader.exec_module(module)
    return module


emotional_keywords = _load_sibling("emotional_keywords")
_coverage = _load_sibling("coverage")
_density = _load_sibling("density_audit")
parse_milestone_date = _coverage.parse_milestone_date

DEFAULT_SOURCES_DIR = ROOT / "sources"

# E23 floor. The question the gate asks is "was the dominant source actually
# read?", and the answer must not depend on which source happens to dominate —
# so the reference is the healthiest driver distribution on file, not the
# same-driver one. Deriving it per-driver would be circular here in a way it is
# not for grain: a driver that goes unread has a low median citation
# share, so a same-era floor would ratify exactly what the gate exists to catch. The 0.6 multiple is the one
# density_audit.py already uses to turn a median into a floor.
CITATION_FLOOR_MULTIPLE = _density.UNDER_CAPTURE_MULTIPLE
CITATION_MIN_MILESTONES = 10


# --------------------------------------------------------------------------
# Scope
# --------------------------------------------------------------------------

class Scope:
    def __init__(self, year: int, quarter: int | None):
        self.year = year
        self.quarter = quarter

    @property
    def label(self) -> str:
        return f"{self.year}-Q{self.quarter}" if self.quarter else str(self.year)

    def contains(self, milestone: dict) -> bool:
        parsed = parse_milestone_date(milestone.get("date", ""))
        if parsed is None:
            return False
        y, q = parsed
        if y != self.year:
            return False
        if self.quarter is None:
            return True
        return q == self.quarter

    def vague(self, milestone: dict) -> bool:
        """In-year but too vague to place in a quarter — excluded, not counted."""
        if self.quarter is None:
            return False
        parsed = parse_milestone_date(milestone.get("date", ""))
        return parsed is not None and parsed[0] == self.year and parsed[1] == 0

    def months(self) -> list[str]:
        """The YYYY-MM labels this scope covers — the unit E21/E22/E23 grade on.

        A quarter is graded month by month, not as one pooled bucket: a bloated
        month beside two thin ones averages to something unremarkable, which is
        the averaging-away the per-month audit exists to prevent.
        """
        span = range(1, 13) if self.quarter is None else range(
            (self.quarter - 1) * 3 + 1, (self.quarter - 1) * 3 + 4)
        return [f"{self.year}-{m:02d}" for m in span]


def parse_scope(args) -> Scope:
    if args.quarter:
        m = re.fullmatch(r"(\d{4})-Q([1-4])", args.quarter.strip().upper())
        if not m:
            raise SystemExit("ERROR: --quarter must look like 2026-Q3")
        return Scope(int(m.group(1)), int(m.group(2)))
    return Scope(args.year, None)


# --------------------------------------------------------------------------
# Result plumbing
# --------------------------------------------------------------------------

class Report:
    def __init__(self):
        self.lines: list[tuple[str, str, str]] = []

    def add(self, gate: str, ok: bool, count, denominator, detail: str,
            skip: bool = False) -> None:
        """skip=True records the gate as unscorable for this scope.

        A SKIP still prints its numerator and denominator, so a waived gate stays
        visible rather than silently vanishing from the report, and it does not
        contribute to the exit status.
        """
        status = "SKIP" if skip else ("PASS" if ok else "FAIL")
        self.lines.append((gate, status, f"{count}/{denominator} {detail}"))

    def emit(self) -> bool:
        for gate, status, body in self.lines:
            print(f"{gate}: {status} — {body}")
        return all(s != "FAIL" for _, s, _ in self.lines)


# --------------------------------------------------------------------------
# Gates
# --------------------------------------------------------------------------

def gate_e1(rep: Report, scoped: list[dict]) -> None:
    missing = [m for m in scoped if not (m.get("source_text") or "").strip()]
    over = [m for m in scoped if len(m.get("source_text") or "") > SOURCE_TEXT_CAP]
    bad = len(missing) + len(over)
    rep.add(
        "E1", bad == 0, bad, len(scoped),
        f"milestones with missing ({len(missing)}) or over-{SOURCE_TEXT_CAP}-char ({len(over)}) source_text"
        " — surfaced only, never auto-truncated",
    )


def gate_e2(rep: Report, scoped: list[dict]) -> None:
    bad = [m for m in scoped if not (m.get("verification_level") or "").strip()]
    rep.add("E2", not bad, len(bad), len(scoped), "milestones missing verification_level")


def gate_e5(rep: Report, scoped: list[dict], people: list[dict]) -> None:
    npi = sum(1 for m in scoped if m.get("people_involved") is None)
    nse = sum(1 for p in people if p.get("shared_events") is None)
    rep.add(
        "E5", npi == 0 and nse == 0, npi + nse, len(scoped) + len(people),
        f"null arrays (people_involved {npi}/{len(scoped)}, shared_events {nse}/{len(people)})",
    )


def _date_key(date_str: str) -> tuple[int, int, int]:
    if not date_str:
        return (9999, 12, 31)
    d = date_str.lstrip("~")
    if re.fullmatch(r"\d{4}-\d{4}", d):
        return (int(d[:4]), 1, 1)
    m = re.fullmatch(r"(\d{4})-Q(\d)", d)
    if m:
        return (int(m.group(1)), (int(m.group(2)) - 1) * 3 + 1, 1)
    m = re.fullmatch(r"(\d{4})-(\d{2})", d)
    if m:
        return (int(m.group(1)), int(m.group(2)), 1)
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", d)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.fullmatch(r"\d{4}", d)
    if m:
        return (int(d), 1, 1)
    return (9999, 12, 31)


def gate_e8(rep: Report, milestones: list[dict]) -> None:
    keys = [_date_key(m.get("date", "")) for m in milestones]
    pairs = max(len(keys) - 1, 0)
    ooo = sum(1 for i in range(pairs) if keys[i] > keys[i + 1])
    rep.add("E8", ooo == 0, ooo, pairs, "adjacent milestone pairs out of chronological order (whole file)")


def gate_e9(rep: Report, scope: Scope, scoped: list[dict], history: dict) -> None:
    qc = history.get("quarterly_context", {})
    written = {parse_milestone_date(m.get("date", ""))[1] for m in scoped
               if parse_milestone_date(m.get("date", ""))}
    written.discard(0)
    if scope.quarter:
        required = {scope.quarter}
    else:
        today = dt.date.today()
        last_q = (today.month - 1) // 3 + 1 if scope.year == today.year else 4
        required = set(range(1, last_q + 1)) | written
    missing = sorted(f"{scope.year}-Q{q}" for q in required if f"{scope.year}-Q{q}" not in qc)
    rep.add(
        "E9", not missing, len(missing), len(required),
        f"quarterly_context entries missing for the quarters this scope covers {missing or ''}".strip(),
    )


def gate_e10(rep: Report, scoped: list[dict]) -> None:
    hits = sum(1 for m in scoped if emotional_keywords.matches(emotional_keywords.milestone_text(m)))
    pct = hits / len(scoped) * 100
    detail = (
        f"milestones carrying emotional content = {pct:.1f}% (floor {EMOTIONAL_FLOOR_PCT:.0f}%,"
        f" stems from vocab/emotional ({emotional_keywords.VOCAB_ORIGIN}),"
        f" fields {'+'.join(emotional_keywords.SCANNED_FIELDS)})"
    )
    if len(scoped) < EMOTIONAL_MIN_N:
        # Below the minimum, one affect-bearing milestone is worth more than the floor,
        # so enforcing the floor would demand a share strictly greater than the stated
        # rule — 100% at N=1. Report the count and decline to score it.
        rep.add(
            "E10", True, hits, len(scoped),
            f"{detail} — NOT SCORED: scope has fewer than {EMOTIONAL_MIN_N} milestones,"
            f" where the {EMOTIONAL_FLOOR_PCT:.0f}% floor demands a higher share than it states."
            " Review against the enclosing era instead",
            skip=True,
        )
        return
    rep.add("E10", pct >= EMOTIONAL_FLOOR_PCT, hits, len(scoped), detail)


def gate_e12(rep: Report, scoped: list[dict]) -> None:
    bad = collections.Counter(m.get("category") for m in scoped if m.get("category") not in VALID_CATEGORIES)
    rep.add("E12", not bad, sum(bad.values()), len(scoped),
            f"milestones with a category outside the 11-value enum {dict(bad) or ''}".strip())


def gate_e13(rep: Report, scoped: list[dict]) -> None:
    bad = collections.Counter(m.get("verification_level") for m in scoped
                              if m.get("verification_level") not in VALID_VL)
    rep.add("E13", not bad, sum(bad.values()), len(scoped),
            f"milestones with a verification_level outside the 4-value enum {dict(bad) or ''}".strip())


def gate_e16(rep: Report, scoped: list[dict], milestones: list[dict]) -> None:
    missing = sum(1 for m in scoped if not (m.get("id") or "").strip())
    counts = collections.Counter((m.get("id") or "").strip() for m in milestones if (m.get("id") or "").strip())
    dupes = {i: n for i, n in counts.items() if n > 1}
    rep.add(
        "E16", missing == 0 and not dupes, missing + sum(dupes.values()),
        f"{len(scoped)} scoped / {len(milestones)} file",
        f"milestones with a missing id ({missing} in scope) or a duplicated id"
        f" ({len(dupes)} distinct, file-wide) {sorted(dupes)[:5] or ''}".strip(),
    )


def gate_e17(rep: Report, scoped: list[dict], milestones: list[dict], people: list[dict],
             folded: list[dict] | None = None) -> None:
    """Three things at once: people_involved resolvability (in scope),
    shared_events resolvability (whole file — a back-reference can point at a
    milestone written in an earlier run), and reciprocity in both directions.

    A `shared_events` value naming a folded milestone still resolves: the entry
    is in `folded_milestones[]`, verbatim, so the person's link to that change is
    intact. Folded ids are therefore resolvable but NOT reciprocal — the
    milestone is no longer live, so nothing can point forward from it, and
    demanding reciprocity would force the ref to be deleted. Deleting a
    back-reference to make this gate green is the one remedy the schema forbids.
    """
    names = {p.get("name") for p in people if p.get("name")}
    variants: dict[str, set[str]] = collections.defaultdict(set)
    for p in people:
        for v in (p.get("name_variants") or []):
            if isinstance(v, str):
                variants[v.lower()].add(p["name"])

    by_id = {p["id"]: p for p in people if p.get("id")}

    def canonical(ref) -> str | None:
        """Resolve a people_involved ref to a canonical people[].name.

        Since the person-id migration a ref is {"id","name"} with the id
        authoritative; legacy bare-name strings still resolve by name.
        """
        if isinstance(ref, dict):
            pid = ref.get("id")
            if pid is not None:
                person = by_id.get(pid)
                return person["name"] if person else None
            ref = ref.get("name")
        if ref in names:
            return ref
        claimants = variants.get((ref or "").lower())
        if claimants and len(claimants) == 1:
            return next(iter(claimants))
        if claimants:
            return sorted(claimants)[0]
        return None

    scoped_ids = {(m.get("id") or "").strip() for m in scoped if (m.get("id") or "").strip()}
    folded_ids = {(m.get("id") or "").strip() for m in (folded or []) if (m.get("id") or "").strip()}
    all_ids = {(m.get("id") or "").strip() for m in milestones if (m.get("id") or "").strip()}
    all_ids |= folded_ids

    pi_total = 0
    unresolved: list = []
    stale_names: list[tuple[str, str]] = []
    forward: set[tuple[str, str]] = set()
    for m in scoped:
        for ref in (m.get("people_involved") or []):
            pi_total += 1
            who = canonical(ref)
            if who is None:
                unresolved.append(ref)
                continue
            # The embedded name is a display copy of an id-keyed ref. If it has
            # drifted from the person's current name, the id still resolves but
            # the file now reads wrong to a human — which is the only reason the
            # name is carried at all. rename_person.py refreshes both.
            if isinstance(ref, dict) and ref.get("id") and ref.get("name") != who:
                stale_names.append((ref.get("name"), who))
            if m.get("id"):
                forward.add((m["id"], who))

    backward: set[tuple[str, str]] = set()
    se_total = 0
    se_dangling: list[tuple[str, str]] = []
    for p in people:
        for ev in (p.get("shared_events") or []):
            se_total += 1
            if ev not in all_ids:
                se_dangling.append((p.get("name", "?"), ev))
            if ev in scoped_ids and ev not in folded_ids:
                backward.add((ev, p["name"]))

    fwd_only = sorted(forward - backward)
    bwd_only = sorted(backward - forward)
    total_refs = pi_total + se_total
    defects = (len(unresolved) + len(se_dangling) + len(fwd_only) + len(bwd_only)
               + len(stale_names))
    rep.add(
        "E17", defects == 0, defects, total_refs,
        f"cross-reference defects: {len(unresolved)} unresolvable people_involved (in scope),"
        f" {len(se_dangling)} shared_events resolving to no milestone id (whole file),"
        f" {len(fwd_only)} forward-only, {len(bwd_only)} backward-only,"
        f" {len(stale_names)} stale display names"
        f" — remedy is additive (append the missing id / name, never remove a ref)"
        + (f" fwd e.g. {fwd_only[:3]}" if fwd_only else "")
        + (f" bwd e.g. {bwd_only[:3]}" if bwd_only else "")
        + (f" dangling e.g. {se_dangling[:3]}" if se_dangling else ""),
    )


def gate_e18(rep: Report, people: list[dict]) -> None:
    bad = [p.get("name") for p in people if p.get("dunbar_layer") not in VALID_LAYERS]
    rep.add(
        "E18", not bad, len(bad), len(people),
        f"people with a missing or invalid dunbar_layer {bad[:5] or ''}".strip()
        + " — /fix-structure has no default for this field and cannot auto-fix it",
    )


def gate_e19(rep: Report, scoped: list[dict]) -> None:
    offenders = collections.Counter()
    bad = 0
    for m in scoped:
        parts = [p.strip() for p in SOURCE_SPLIT.split(m.get("source") or "") if p.strip()]
        outside = [p for p in parts if p not in VALID_SOURCES]
        if outside or not parts:
            bad += 1
            offenders.update(outside or ["(empty)"])
    top = ", ".join(f"{v!r}×{n}" for v, n in offenders.most_common(3))
    rep.add(
        "E19", bad == 0, bad, len(scoped),
        f"milestones whose source has a part outside the {len(VALID_SOURCES)}-value enum"
        f" ({len(offenders)} distinct parts{'; top: ' + top if top else ''})",
    )


def density_context(scope: Scope, history_path: Path, sources_dir: Path):
    """Per-month density rows for the scope, plus era baselines that EXCLUDE it.

    Excluding the scope from its own baseline is the whole point: density_audit
    computes medians over every month on file, so a run large enough to move the
    median would raise its own bar and pass. A gate must be graded against the
    file as it stood before the run.
    """
    rows = _density.build_rows(sources_dir, history_path)
    in_scope = set(scope.months())
    baselines = _density.era_baselines([r for r in rows if r["month"] not in in_scope])
    scoped_rows = [r for r in rows if r["month"] in in_scope]
    for r in scoped_rows:
        r["verdict"] = _density.verdict(r, baselines)
    return scoped_rows, baselines


def gate_e21(rep: Report, scoped_rows: list[dict], baselines: dict) -> None:
    """Grain — the month is cut finer than the rest of its own era."""
    gradable = [r for r in scoped_rows
                if r["day_dated"] >= _density.GRAIN_MIN_MILESTONES and r["grain"]]
    bad = [r for r in gradable if r["verdict"] == "BLOAT"]
    named = ", ".join(
        "{} grain={:.2f}>={:.2f}".format(r["month"], r["grain"], baselines[r["era"]]["bloat_at"])
        for r in bad)
    detail = ("months written at a finer grain than their era"
              + (f" [{named}]" if bad else
                 " — thresholds re-derived from the file excluding this scope"))
    if not gradable:
        rep.add("E21", True, 0, len(scoped_rows),
                "months gradable for grain — every in-scope month is below"
                f" GRAIN_MIN_MILESTONES={_density.GRAIN_MIN_MILESTONES} day-dated milestones,"
                " where grain describes the arithmetic rather than the data", skip=True)
        return
    rep.add("E21", not bad, len(bad), len(gradable), detail)


def gate_e22(rep: Report, scoped_rows: list[dict], baselines: dict) -> None:
    """Capture — the month's milestones cluster on a few days and the rest is blank."""
    gradable = [r for r in scoped_rows
                if r["active_days"] >= _density.CAPTURE_MIN_ACTIVE_DAYS and r["capture"] is not None]
    bad = [r for r in gradable if r["verdict"] == "UNDER"]
    named = ", ".join(
        "{} capture={:.0%}<={:.0%}".format(r["month"], r["capture"], baselines[r["era"]]["under_at"])
        for r in bad)
    detail = ("months representing too small a share of their source-active days"
              + (f" [{named}]" if bad else ""))
    if not gradable:
        rep.add("E22", True, 0, len(scoped_rows),
                "months gradable for capture — every in-scope month is below"
                f" CAPTURE_MIN_ACTIVE_DAYS={_density.CAPTURE_MIN_ACTIVE_DAYS}", skip=True)
        return
    rep.add("E22", not bad, len(bad), len(gradable), detail)


def _citation_reference(rows: list[dict], milestones: list[dict], exclude: set[str]) -> tuple[float, str]:
    """Highest per-driver median citation share on file, and which driver set it.

    See CITATION_FLOOR_MULTIPLE for why the reference is cross-driver.
    """
    driver = {r["month"]: r["driver"] for r in rows}
    tally: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    for m in milestones:
        d = (m.get("date") or "").lstrip("~")
        ym = d[:7]
        if len(d) < 7 or ym in exclude:
            continue
        tok = driver.get(ym)
        if not tok or tok == "—":
            continue
        tally[ym][1] += 1
        if tok in (m.get("source") or "").lower():
            tally[ym][0] += 1
    shares: dict[str, list[float]] = collections.defaultdict(list)
    for ym, (cited, total) in tally.items():
        if total >= CITATION_MIN_MILESTONES:
            shares[driver[ym]].append(cited / total)
    if not shares:
        return 0.0, "—"
    best = max(shares, key=lambda k: statistics.median(shares[k]))
    return statistics.median(shares[best]), best


def gate_e23(rep: Report, scope: Scope, scoped_rows: list[dict],
             milestones: list[dict], all_rows: list[dict]) -> None:
    """Was the dominant source actually read?

    coverage.py sets `expected` from whichever signal dominates the window. If
    that signal barely appears in the milestones' `source` field, the extraction
    drew from somewhere else and the window is underreported at the source level
    — a hole neither the coverage ratio nor capture can see, because both are
    satisfied by milestones sourced from anywhere.
    """
    in_scope = set(scope.months())
    driver = {r["month"]: r["driver"] for r in scoped_rows}
    cited = total = 0
    for m in milestones:
        d = (m.get("date") or "").lstrip("~")
        ym = d[:7]
        if len(d) < 7 or ym not in in_scope:
            continue
        tok = driver.get(ym)
        if not tok or tok == "—":
            continue
        total += 1
        if tok in (m.get("source") or "").lower():
            cited += 1
    reference, ref_driver = _citation_reference(all_rows, milestones, in_scope)
    floor = reference * CITATION_FLOOR_MULTIPLE
    drivers = sorted({d for d in driver.values() if d and d != "—"})
    if total < CITATION_MIN_MILESTONES:
        rep.add("E23", True, cited, total,
                f"milestones citing the dominant source ({'/'.join(drivers) or '—'})"
                f" — NOT SCORED: fewer than {CITATION_MIN_MILESTONES} in scope", skip=True)
        return
    share = cited / total
    rep.add(
        "E23", share >= floor, cited, total,
        f"milestones citing the dominant source ({'/'.join(drivers)}) = {share:.0%}"
        f" (floor {floor:.0%} = {reference:.0%} median of the healthiest driver on file,"
        f" {ref_driver}, x{CITATION_FLOOR_MULTIPLE})"
        " — a low share means the window was extracted from something other than"
        " the signal that set its expected count",
    )


def gate_e20(rep: Report, people: list[dict]) -> None:
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "identity_check.py"), "--strict"],
        cwd=str(ROOT), capture_output=True, text=True,
    )
    out = proc.stdout
    m = re.search(r"identity_defects=(\d+)", out)
    defects = int(m.group(1)) if m else -1
    blocking = [re.sub(r"\s+", " ", ln.strip()) for ln in out.splitlines()
                if re.match(r"^C\d .*:\s*\d+\s*$", ln.strip())]
    rep.add(
        "E20", proc.returncode == 0 and defects == 0, defects, len(people),
        "identity defects from scripts/identity_check.py --strict"
        f" [{'; '.join(blocking)}]"
        " — C6 blocks when the ambiguous variant is an entry's only identity handle,"
        " advisory otherwise (same precedent as C4)",
    )


# --------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    scope_group = ap.add_mutually_exclusive_group(required=True)
    scope_group.add_argument("--year", type=int, help="Whole calendar year, e.g. 2019")
    scope_group.add_argument("--quarter", help="Single quarter, e.g. 2026-Q3")
    ap.add_argument("--history", type=Path, default=DEFAULT_HISTORY)
    ap.add_argument("--people", type=Path, default=DEFAULT_PEOPLE)
    ap.add_argument("--active", type=Path, default=DEFAULT_ACTIVE)
    ap.add_argument("--sources-dir", type=Path, default=DEFAULT_SOURCES_DIR,
                    help="Source DBs, for the E21/E22/E23 density axes")
    args = ap.parse_args()

    scope = parse_scope(args)

    # require() rather than open(): a fresh clone has no profile, and a
    # traceback is a worse answer than the one sentence that fixes it.
    missing = [p for p in (args.history, args.people, args.active) if not p.exists()]
    if missing:
        print(f"no profile found — missing {', '.join(str(p.name) for p in missing)}"
              f" under {args.history.parent}", file=sys.stderr)
        print("Generate a synthetic one with:  python3 scripts/make_sample.py\n"
              "Or point at a real one in config.toml / $PERSONAL_PROFILE_DIR"
              " (python3 scripts/paths.py shows what resolved).", file=sys.stderr)
        return 1

    with open(args.history, encoding="utf-8") as f:
        history = json.load(f)
    with open(args.people, encoding="utf-8") as f:
        people_doc = json.load(f)
    with open(args.active, encoding="utf-8") as f:
        json.load(f)  # parsed to prove readability; no gate here reads it

    milestones = history.get("milestones", [])
    people = people_doc.get("people", [])
    scoped = [m for m in milestones if scope.contains(m)]
    excluded = [m for m in milestones if scope.vague(m)]

    print(f"scope={scope.label}  scoped_milestones={len(scoped)}/{len(milestones)}"
          f"  people={len(people)}"
          + (f"  excluded_vague_dates={len(excluded)}" if excluded else ""))

    if not scoped:
        print("FAIL: scope selected 0 milestones — nothing was examined, so no gate below can mean anything.")
        return 2

    rep = Report()
    gate_e1(rep, scoped)
    gate_e2(rep, scoped)
    gate_e5(rep, scoped, people)
    gate_e8(rep, milestones)
    gate_e9(rep, scope, scoped, history)
    gate_e10(rep, scoped)
    gate_e12(rep, scoped)
    gate_e13(rep, scoped)
    gate_e16(rep, scoped, milestones)
    gate_e17(rep, scoped, milestones, people, history.get("folded_milestones", []))
    gate_e18(rep, people)
    gate_e19(rep, scoped)
    gate_e20(rep, people)

    # E21/E22/E23 need the source DBs. Their absence is reported, never silently
    # skipped: a density gate that vanishes when its input is missing is exactly
    # the kind of un-runnable gate the E9/E10 SKIP convention exists to make visible.
    if args.sources_dir.exists():
        all_rows = _density.build_rows(args.sources_dir, args.history)
        scoped_rows, baselines = density_context(scope, args.history, args.sources_dir)
        gate_e21(rep, scoped_rows, baselines)
        gate_e22(rep, scoped_rows, baselines)
        gate_e23(rep, scope, scoped_rows, milestones, all_rows)
    else:
        for g in ("E21", "E22", "E23"):
            rep.add(g, True, 0, 0,
                    f"density axis unavailable: {args.sources_dir} not found", skip=True)

    ok = rep.emit()
    # Compare against the status STRING, not its truthiness: every non-empty string is
    # truthy, so a bool-era `if not status` silently counts nothing as failed and the
    # summary reads 13/13 PASS over a failing run.
    failed = [g for g, status, _ in rep.lines if status == "FAIL"]
    skipped = [g for g, status, _ in rep.lines if status == "SKIP"]
    scored = len(rep.lines) - len(skipped)
    print()
    print(f"extract_gates: {scored - len(failed)}/{scored} PASS"
          f"{f'  SKIPPED: ' + ', '.join(skipped) if skipped else ''}"
          f"{'  FAILED: ' + ', '.join(failed) if failed else ''}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
