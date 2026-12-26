#!/usr/bin/env python3
"""Detect enum drift between the schema files and the literals hardcoded in
command / rule scripts.

Why this exists
---------------
Schema files are authoritative, but the checker scripts embedded in
`.claude/skills/*/SKILL.md` and `.claude/rules/quality-gates.md` re-declare those
enums as inline literals, and nothing else keeps the two in sync. A validator
carrying a superseded vocabulary reports PASS over exactly the violations it
was written to catch, and does so silently.

A stale enum list inside a validator is worse than no validator: it reports
PASS over real violations, and a stale *key set* is worse still — a schema
field missing from `SCHEMA_TOP_KEYS` gets classified `EXTRA_FIELD` and merged
away, which is data loss.

This script therefore derives every authoritative set from the schema markdown
at runtime. It deliberately hardcodes no enum values of its own; doing so would
just create a third copy free to drift. What it does hardcode is the *registry*
below: which literal maps to which location in which schema.

Usage
-----
    python3 scripts/enum_drift.py            # full report
    python3 scripts/enum_drift.py --strict   # exit 1 on any drift

Findings
--------
    D1  Registered literal != authoritative schema set (hard drift)
    D2  Registered literal not found in any scanned script (the check vanished)
    D3  Unregistered literal strongly resembling an enum but not equal to it
        (heuristic; catches unnamed jq/JSON arrays such as quality-gates E12/E13)
    D4  Registered scalar restated with the wrong value, or restated in too few
        places (a copy reworded out of the patterns stops being checked)
    D5  A compiled regex held by two scripts no longer agrees between them, or a
        holder could not be read and its copy is therefore unchecked

D1, D2, D4, D5 and schema-parse failures count as defects; D3 is advisory. The rule is
that anything meaning "this enum is no longer being checked" must fail, while a
fuzzy resemblance must not -- a false positive there would block an unrelated
command. An earlier revision had this backwards: D2 was advisory, so making a
block's target unresolvable moved a genuinely stale enum into an advisory note
and --strict still exited 0.
"""

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# --root repoints every path below, so the checker can be run against a mutated
# copy of the tree to prove it still detects drift. A validator nobody has seen
# fail is not known to work.
if "--root" in sys.argv:
    ROOT = Path(sys.argv[sys.argv.index("--root") + 1]).resolve()

ACTIVE = ROOT / ".claude/rules/active-schema.md"
CATEGORIES = ROOT / ".claude/rules/categories.md"
EXTRACTION = ROOT / ".claude/rules/extraction-standards.md"
QUALITY_GATES = ROOT / ".claude/rules/quality-gates.md"
PEOPLE = ROOT / "docs/people-schema.md"
HISTORY = ROOT / "docs/history-schema.md"
STABLE = ROOT / "docs/stable-schema.md"
FIX_STRUCTURE = ROOT / ".claude/skills/fix-structure/SKILL.md"

# Gate logic that moved out of the markdown and into a script is still a copy of
# an enum, so the scripts holding those copies are scanned too. A .py file has
# no fenced blocks; scan() treats the whole file as one block.
SCAN_GLOBS = [
    ".claude/skills/*/SKILL.md",
    ".claude/rules/quality-gates.md",
    "scripts/extract_gates.py",
    # The writers. These are where an enum is enforced at write time, so a stale
    # copy here admits bad data rather than merely misdescribing it — the one
    # place drift does damage instead of causing confusion.
    "scripts/ingest_corrections.py",
    "scripts/ingest_backfill.py",
    "scripts/patch_person.py",
]

# Heuristic threshold for D3. Two sets are flagged when they overlap this much
# but are not identical. MIN_HEURISTIC_SIZE keeps small sets out of it: a
# 2-element example array like `"options": ["A", "B"]` scores 0.67 against a
# 3-element enum purely by chance. Small enums are all registered anyway, so
# they are compared exactly rather than by resemblance.
SIMILARITY = 0.6
MIN_HEURISTIC_SIZE = 4


# --------------------------------------------------------------------------
# Schema parsing — everything authoritative is read from the markdown itself
# --------------------------------------------------------------------------

def _read(path):
    return path.read_text(encoding="utf-8")


def _yaml_blocks(text):
    """Return the contents of every ```yaml fenced block."""
    return re.findall(r"^```yaml\n(.*?)^```", text, re.S | re.M)


_LINE = re.compile(r"^(\s*)(-\s+)?(\"[^\"]+\"|[A-Za-z_][\w\-]*)\s*:\s*(.*)$")


def yaml_paths(path):
    """Map dotted path -> raw value for every key in the schema's yaml blocks.

    Indentation-driven, so `interests.hobbies.status` and
    `identity.big_five.openness` stay distinct even though both are
    spelled with a shared leaf name. A leading `- ` counts toward indentation, which puts a
    list item's fields under the list's own key (`milestones.date`).
    """
    paths = {}
    for block in _yaml_blocks(_read(path)):
        stack = []
        for raw in block.splitlines():
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            m = _LINE.match(raw)
            if not m:
                continue
            indent = len(m.group(1)) + (len(m.group(2)) if m.group(2) else 0)
            key = m.group(3).strip('"')
            value = m.group(4).split("#")[0].strip()
            while stack and stack[-1][0] >= indent:
                stack.pop()
            dotted = ".".join([k for _, k in stack] + [key])
            stack.append((indent, key))
            paths.setdefault(dotted, value)
    return paths


def children(path, parent):
    """Direct children of `parent` ('' = top level) as a set of key names."""
    paths = yaml_paths(path)
    prefix = f"{parent}." if parent else ""
    out = set()
    for dotted in paths:
        if not dotted.startswith(prefix):
            continue
        rest = dotted[len(prefix):]
        if rest and "." not in rest:
            out.add(rest)
    if not out:
        raise LookupError(f"no children for {parent!r} in {path.name}")
    return out


def pipe(path, dotted):
    """Values of a `key: a|b|c` schema line, as a set."""
    value = yaml_paths(path).get(dotted)
    if not value:
        raise LookupError(f"no value at {dotted!r} in {path.name}")
    return {v.strip() for v in value.split("|") if v.strip()}


def _section(text, heading):
    """Text from `heading` up to the next same-or-higher-level heading."""
    level = len(heading) - len(heading.lstrip("#"))
    start = text.index(heading)
    tail = text[start + len(heading):]
    stop = re.search(r"^#{1,%d} " % level, tail, re.M)
    return tail[: stop.start()] if stop else tail


def fenced_pipe(path, heading):
    """First fenced block under `heading`, split on `|`."""
    body = _section(_read(path), heading)
    block = re.search(r"^```[a-z]*\n(.*?)^```", body, re.S | re.M)
    if not block:
        raise LookupError(f"no fenced block under {heading!r} in {path.name}")
    return {v.strip() for v in block.group(1).replace("\n", " ").split("|") if v.strip()}


def table_first_col(path, heading, pattern):
    """First-column values of markdown tables under `heading`."""
    body = _section(_read(path), heading)
    out = set(re.findall(pattern, body, re.M))
    if not out:
        raise LookupError(f"no table rows under {heading!r} in {path.name}")
    return out


BOLD_COL = r"^\|\s*\*\*([A-Z_]+)\*\*\s*\|"
CODE_COL = r"^\|\s*`([a-z0-9\-]+)`\s*\|"
UPPER_CODE_COL = r"^\|\s*`([A-Z_]+)`\s*\|"


# --------------------------------------------------------------------------
# Registry: literal -> where the truth lives
#
# Keyed by (profile target, variable name). The target disambiguates the three
# different `SCHEMA_TOP_KEYS` blocks, which is why the scanner records which
# profile/*.json each script block opens.
# --------------------------------------------------------------------------

REGISTRY = {
    ("history", "SCHEMA_TOP_KEYS"): (lambda: children(HISTORY, ""), "history-schema.md top-level"),
    ("history", "MILESTONE_SCHEMA_KEYS"): (lambda: children(HISTORY, "milestones"), "history-schema.md milestones.*"),
    ("history", "VALID_CATEGORIES"): (lambda: fenced_pipe(CATEGORIES, "## Categories"), "categories.md ## Categories"),
    ("history", "VALID_VL"): (lambda: table_first_col(EXTRACTION, "## Verification Levels", BOLD_COL), "extraction-standards.md ## Verification Levels"),
    # milestones[].source is the same enum as people[].sources — registered a
    # second time under the history target because gate E19 checks the milestone
    # side and must not be allowed to drift from the people side.
    ("history", "VALID_SOURCES"): (lambda: table_first_col(PEOPLE, "## Sources Enum", CODE_COL), "people-schema.md ## Sources Enum"),
    ("history", "VALID_FOLD_REASONS"): (lambda: pipe(HISTORY, "folded_milestones.folded_reason"), "history-schema.md folded_milestones.folded_reason"),
    
    ("people", "PERSON_SCHEMA_KEYS"): (lambda: children(PEOPLE, "people"), "people-schema.md people.*"),
    ("people", "VALID_LAYERS"): (lambda: fenced_pipe(PEOPLE, "## Dunbar Layer Enum"), "people-schema.md ## Dunbar Layer Enum"),
    ("people", "VALID_SOURCES"): (lambda: table_first_col(PEOPLE, "## Sources Enum", CODE_COL), "people-schema.md ## Sources Enum"),

    ("active", "SCHEMA_TOP_KEYS"): (lambda: children(ACTIVE, ""), "active-schema.md top-level"),
    ("active", "INIT_SCHEMA_KEYS"): (lambda: children(ACTIVE, "initialization"), "active-schema.md initialization.*"),
    ("active", "VALID_GOAL_STATUS"): (lambda: pipe(ACTIVE, "goals.status"), "active-schema.md goals.status"),
    ("active", "VALID_TIERS"): (lambda: pipe(ACTIVE, "goals.tier"), "active-schema.md goals.tier"),

    ("stable", "SCHEMA_TOP_KEYS"): (lambda: children(STABLE, ""), "stable-schema.md top-level"),
    ("stable", "IDENTITY_KEYS"): (lambda: children(STABLE, "identity"), "stable-schema.md identity.*"),
    ("stable", "BIG_FIVE_DOMAINS"): (lambda: children(STABLE, "identity.big_five"), "stable-schema.md identity.big_five.*"),
    ("stable", "INTERESTS_KEYS"): (lambda: children(STABLE, "interests"), "stable-schema.md interests.*"),
    ("stable", "HOBBY_STATUSES"): (lambda: pipe(STABLE, "interests.hobbies.status"), "stable-schema.md interests.hobbies.status"),
    ("stable", "PROFILE_STATUSES"): (lambda: pipe(STABLE, "online_profiles.platform_name.status"), "stable-schema.md online_profiles.*.status"),

    ("fix-structure", "VIOLATION_TYPES"): (lambda: table_first_col(FIX_STRUCTURE, "## Violation Types", UPPER_CODE_COL), "fix-structure/SKILL.md ## Violation Types"),
}


# Unnamed lists worth checking hard rather than by resemblance. A jq gate or a
# prose enumeration has no variable name to key on, so it is anchored to the
# heading it lives under. Without this the quality-gates category list is only
# ever a D3 advisory, and a dropped category there would let E12 accept an
# invalid milestone category.
#
# The fourth element names how the list is written under that heading:
#   "json_array" — a `["a", "b"]` array inside a code block (jq gates)
#   "pipe_fence" — a fenced block of `a | b | c` (prose enumerations)
#
# S2 is the reason "pipe_fence" exists: its list of violation types stated 11
# where fix-structure/SKILL.md defines 13 (CHRONO and STRUCTURAL were missing since
# the initial commit) while its own PASS criterion said 7. That divergence is
# now mechanical rather than a standing instruction to keep two lists in sync.
ANCHORED = [
    (QUALITY_GATES, "### E12", ("history", "VALID_CATEGORIES"), "json_array"),
    (QUALITY_GATES, "### S2", ("fix-structure", "VIOLATION_TYPES"), "pipe_fence"),
]


# --------------------------------------------------------------------------
# Scalars: a numeric limit is an enum of one, and drifts the same way.
#
# The source_text cap is restated in eight prose sentences across the rules,
# schemas and command files, plus one script constant. Nine copies with no
# owner: changing the figure in the schema and missing quality-gates E1 leaves
# the gate enforcing a number the schema no longer states, and nothing says so.
# That is the same failure mode as a stale enum literal, so it is reported the
# same way.
#
# As with REGISTRY, the authoritative value is parsed from the schema and never
# written down here -- hardcoding it would just create one more copy free to
# drift.
# --------------------------------------------------------------------------

SCALARS = {
    "source_text cap": (
        lambda: scalar_in(EXTRACTION, r"verbatim quote \(max (\d+) chars\)"),
        "extraction-standards.md ## Source Text Requirement",
        # Every spelling the figure is restated in. The trailing number is a
        # FLOOR on how many restatements must still be visible to these
        # patterns, not an inventory: rewording one into prose ("no more than
        # three hundred characters") removes it from the check silently, which
        # is the scalar form of D2. Adding a restatement is fine; losing one is
        # not. Raise the floor when a site is deliberately added or retired.
        [r"max (\d+) chars", r"(\d+)-char cap", r"^SOURCE_TEXT_CAP = (\d+)"],
        10,
    ),
}

SCALAR_SURFACES = [
    ".claude/rules/*.md",
    ".claude/skills/*/SKILL.md",
    "docs/*.md",
    "scripts/extract_gates.py",
]


# Compiled regexes that exist in more than one script and must stay identical.
# These have no markdown authority to derive from — the pattern *is* the rule, and
# it lives in code because a regex restated in prose would be a fourth copy free to
# drift. So the check is mutual agreement rather than agreement with a schema: no
# file is the source of truth, and a disagreement names every holder.
#
# NON_DB classifies provenance that has no local corpus row. `ingest_backfill.py`
# uses it to accept a citation at write time and `sample_citations.py` to classify
# one in gate V13, so a divergence means the writer admits a shape the gate reports
# as a defect, or refuses one the gate would pass.
PATTERNS = {
    "NON_DB": [
        "scripts/ingest_backfill.py",
        "scripts/sample_citations.py",
    ],
}


def _compiled_pattern(path, name):
    """The (pattern, flags) source of `name = re.compile(...)` in `path`.

    Parsed with `ast` rather than matched with a regex: the assignments are
    multi-line implicit concatenations, which the parser folds into one constant
    and a line-oriented pattern cannot read at all. Raises when the assignment is
    absent or is not a literal `re.compile` call — either way there is nothing to
    compare, which is the scalar D2 case and must not pass quietly.
    """
    import ast

    tree = ast.parse(_read(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            continue
        call = node.value
        if not (isinstance(call, ast.Call) and call.args):
            raise LookupError(f"{name} in {path.name} is not a call")
        try:
            pattern = ast.literal_eval(call.args[0])
        except ValueError as exc:
            raise LookupError(f"{name} in {path.name} is not a literal: {exc}") from exc
        flags = ast.unparse(call.args[1]) if len(call.args) > 1 else ""
        flags += "".join(sorted(f"{kw.arg}={ast.unparse(kw.value)}"
                                for kw in call.keywords))
        return pattern, flags, node.lineno
    raise LookupError(f"no `{name} = ...` assignment in {path.name}")


def duplicated_patterns():
    """Check every registered regex for mutual agreement across its holders.

    Returns (findings, resolved_count). A finding is a pattern whose holders
    disagree, or one whose holders cannot all be read -- an unreadable holder is
    an unchecked copy, the same silent-skip failure D2 exists to catch.
    """
    findings, resolved = [], 0
    for name, rels in PATTERNS.items():
        seen, broken = {}, []
        for rel in rels:
            path = ROOT / rel
            if not path.exists():
                broken.append((rel, "file not found"))
                continue
            try:
                pattern, flags, line = _compiled_pattern(path, name)
            except (LookupError, SyntaxError) as exc:
                broken.append((rel, str(exc)))
                continue
            seen[f"{rel}:{line}"] = (pattern, flags)
        if broken:
            findings.append({
                "name": name,
                "note": "holder could not be read, so its copy is unchecked",
                "detail": [f"{rel}: {err}" for rel, err in broken],
            })
        if len(set(seen.values())) > 1:
            findings.append({
                "name": name,
                "note": "holders disagree — no file is authoritative, so fix both",
                "detail": [f"{at}: {p!r} flags={f or '(none)'}"
                           for at, (p, f) in sorted(seen.items())],
            })
        if not broken and len(set(seen.values())) <= 1:
            resolved += 1
    return findings, resolved


def scalar_in(path, pattern):
    """The one integer `pattern` matches in `path`.

    Raises when absent, and when a single file states the figure two different
    ways -- an internally inconsistent file is drift that has already happened.
    """
    values = {int(v) for v in re.findall(pattern, _read(path), re.M)}
    if not values:
        raise LookupError(f"no match for {pattern!r} in {path.name}")
    if len(values) > 1:
        raise LookupError(
            f"{path.name} states {sorted(values)} for {pattern!r} — inconsistent within one file"
        )
    return values.pop()


def scalars():
    """Check every restatement of a registered scalar against its schema value.

    Returns (findings, resolved_count, broken). A finding is either a copy that
    disagrees with the schema, or a copy count that has fallen below the
    expected minimum -- the scalar equivalent of D2, where a restatement was
    reworded into a form the patterns no longer see and stopped being checked.
    """
    findings, resolved, broken = [], 0, []
    files = []
    for pattern in SCALAR_SURFACES:
        files.extend(sorted(ROOT.glob(pattern)))
    for label, (getter, provenance, patterns, min_copies) in SCALARS.items():
        try:
            expected = getter()
        except Exception as exc:  # noqa: BLE001 - reported, not swallowed
            broken.append((label, provenance, str(exc)))
            continue
        resolved += 1
        copies = 0
        for path in files:
            if path.relative_to(ROOT).as_posix() == ".claude/skills/validate-instructions/SKILL.md":
                continue
            text = _read(path)
            for line_no, line in enumerate(text.splitlines(), 1):
                for pat in patterns:
                    for found in re.findall(pat, line):
                        copies += 1
                        if int(found) != expected:
                            findings.append({
                                "at": f"{path.relative_to(ROOT)}:{line_no}",
                                "label": label,
                                "provenance": provenance,
                                "found": int(found),
                                "expected": expected,
                            })
        if copies < min_copies:
            findings.append({
                "at": "(repo-wide)",
                "label": label,
                "provenance": provenance,
                "found": None,
                "expected": expected,
                "note": (f"found {copies} restatements, expected at least {min_copies} — "
                         "a copy was reworded out of the patterns and is no longer checked"),
            })
    return findings, resolved, broken


# --------------------------------------------------------------------------
# Scanning the scripts embedded in markdown
# --------------------------------------------------------------------------

SET_LITERAL = re.compile(
    r"^([A-Z][A-Z0-9_]*)\s*=\s*\{\s*((?:'[^']*'|\"[^\"]*\")(?:\s*,\s*(?:'[^']*'|\"[^\"]*\"))*)\s*,?\s*\}",
    re.M | re.S,
)
JSON_ARRAY = re.compile(r"\[\s*((?:\"[^\"]*\")(?:\s*,\s*\"[^\"]*\")+)\s*\]")
STRING = re.compile(r"'([^']*)'|\"([^\"]*)\"")
# Which profile file a script block is about. Two spellings, because the data
# location is configurable: a block may name the file literally, or resolve it
# through `paths` (paths.HISTORY, paths.PEOPLE, …). Matching only the literal
# path silently drops every block that was migrated to the resolver — and a
# block with no target registers as "unscanned", so the registry reports a
# missing literal that is in fact right there.
TARGET = re.compile(r"profile/(\w+)\.json|paths\.(HISTORY|PEOPLE|ACTIVE|STABLE)\b")


def _target_name(match: re.Match) -> str:
    """Normalise either spelling to the bare file stem: 'history', 'people', …"""
    return (match.group(1) or match.group(2).lower())


def _strings(blob):
    return {a or b for a, b in STRING.findall(blob)}


def strip_comments(body):
    """Drop `#` comments while preserving line count (findings carry line numbers).

    Quote-aware, so a `'#1'` value survives. Needed because the real literals
    carry comments *inside* the braces (`# Dormant-only fields:`,
    `# Legacy (pre-migration)`), which otherwise defeat the literal regex and
    make a checked enum look unchecked.
    """
    out = []
    for line in body.splitlines():
        quote, kept = None, []
        for ch in line:
            if quote:
                kept.append(ch)
                if ch == quote:
                    quote = None
            elif ch in "'\"":
                quote = ch
                kept.append(ch)
            elif ch == "#":
                break
            else:
                kept.append(ch)
        out.append("".join(kept))
    return "\n".join(out)


def _blocks(text):
    """Fenced code blocks as (start_line, body), so findings carry line numbers."""
    out = []
    for m in re.finditer(r"^```[a-z]*\n(.*?)^```", text, re.S | re.M):
        out.append((text[: m.start()].count("\n") + 2, m.group(1)))
    return out


def scan():
    """Collect every set/array literal in the scanned markdown scripts."""
    named, unnamed = [], []
    files = []
    for pattern in SCAN_GLOBS:
        files.extend(sorted(ROOT.glob(pattern)))
    for path in files:
        rel = path.relative_to(ROOT)
        if path.relative_to(ROOT).as_posix() == ".claude/skills/validate-instructions/SKILL.md":
            continue
        text = _read(path)
        # A .py file is not markdown: the whole file is the block.
        blocks = [(1, text)] if path.suffix == ".py" else _blocks(text)
        for start, raw_body in blocks:
            body = strip_comments(raw_body)
            targets = [_target_name(m) for m in TARGET.finditer(body)]
            target = targets[0] if targets else None
            for m in SET_LITERAL.finditer(body):
                named.append({
                    "file": str(rel),
                    "line": start + body[: m.start()].count("\n"),
                    "name": m.group(1),
                    "target": target,
                    "values": _strings(m.group(2)),
                })
            for m in JSON_ARRAY.finditer(body):
                unnamed.append({
                    "file": str(rel),
                    "line": start + body[: m.start()].count("\n"),
                    "name": None,
                    "target": target,
                    "values": _strings(m.group(1)),
                })
    return named, unnamed


def jaccard(a, b):
    return len(a & b) / len(a | b) if (a or b) else 1.0


PIPE_FENCE = re.compile(r"^```[a-z]*\n(.*?)^```", re.S | re.M)


def anchored(truth):
    """Check heading-anchored unnamed lists.

    Returns (D1-shaped findings, covered lines, keys checked). The keys are
    returned so a registry entry whose only copy is anchored — S2's violation
    types have no variable name anywhere — is not also reported as D2
    "registered but unscanned"."""
    findings, covered, checked = [], set(), set()
    for path, heading, key, kind in ANCHORED:
        rel = str(path.relative_to(ROOT))
        expected, provenance = truth.get(key, (None, None))
        if expected is None:
            continue
        checked.add(key)
        text = _read(path)
        if heading not in text:
            findings.append({
                "at": f"{rel}:?", "name": f"(anchor {heading})", "target": key[0],
                "provenance": provenance, "missing": sorted(expected), "extra": [],
                "note": "anchor heading not found — gate removed or renamed",
            })
            continue
        body = _section(text, heading)
        offset = text.index(heading) + len(heading)
        arrays = []
        matcher = JSON_ARRAY if kind == "json_array" else PIPE_FENCE
        for m in matcher.finditer(body):
            line = text[: offset + m.start()].count("\n") + 1
            if kind == "json_array":
                values = _strings(m.group(1))
            else:
                values = {v.strip() for v in m.group(1).replace("\n", " ").split("|") if v.strip()}
            arrays.append((values, line))
            covered.add((rel, line))
        if not arrays:
            findings.append({
                "at": f"{rel}:?", "name": f"(anchor {heading})", "target": key[0],
                "provenance": provenance, "missing": sorted(expected), "extra": [],
                "note": "no array found under anchor — gate no longer enumerates values",
            })
            continue
        if any(values == expected for values, _ in arrays):
            continue
        values, line = max(arrays, key=lambda a: jaccard(a[0], expected))
        findings.append({
            "at": f"{rel}:{line}", "name": f"(array under {heading})", "target": key[0],
            "provenance": provenance,
            "missing": sorted(expected - values), "extra": sorted(values - expected),
        })
    return findings, covered, checked


# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--strict", action="store_true", help="exit 1 on any drift")
    ap.add_argument("--root", default=None, help="run against a copy of the tree (testing)")
    args = ap.parse_args()

    # Resolve the authoritative sets first: a schema we cannot parse is itself
    # a failure, not something to silently skip.
    truth, broken = {}, []
    for key, (getter, provenance) in REGISTRY.items():
        try:
            truth[key] = (getter(), provenance)
        except Exception as exc:  # noqa: BLE001 - reported, not swallowed
            broken.append((key, provenance, str(exc)))

    d4, scalars_resolved, scalar_broken = scalars()
    broken.extend(scalar_broken)
    d5, patterns_resolved = duplicated_patterns()

    named, unnamed = scan()
    d1, d2, d3 = [], [], []

    # Most literal names are unique across the registry, so they can be resolved
    # without knowing which profile file the block opens. Only SCHEMA_TOP_KEYS is
    # ambiguous (history/active/stable). Without this fallback, a block that reads
    # its path from a variable loses target detection and its literals stop being
    # compared at all -- turning a hard check into a silent skip.
    by_name = {}
    for target, name in REGISTRY:
        by_name.setdefault(name, []).append(target)
    unique = {name: targets[0] for name, targets in by_name.items() if len(targets) == 1}

    seen = set()
    for lit in named:
        key = (lit["target"], lit["name"])
        if key not in truth and lit["name"] in unique:
            key = (unique[lit["name"]], lit["name"])
        if key not in truth:
            continue
        seen.add(key)
        expected, provenance = truth[key]
        if lit["values"] != expected:
            d1.append({
                "at": f"{lit['file']}:{lit['line']}",
                "name": lit["name"],
                "target": lit["target"],
                "provenance": provenance,
                "missing": sorted(expected - lit["values"]),
                "extra": sorted(lit["values"] - expected),
            })

    anchor_findings, anchor_covered, anchor_checked = anchored(truth)
    d1.extend(anchor_findings)
    seen |= anchor_checked

    for key in truth:
        if key not in seen:
            d2.append({"target": key[0], "name": key[1], "provenance": truth[key][1]})

    for lit in named + unnamed:
        key = (lit["target"], lit["name"])
        if key not in truth and lit["name"] in unique:
            key = (unique[lit["name"]], lit["name"])
        if key in truth:
            continue
        if (lit["file"], lit["line"]) in anchor_covered:
            continue  # already checked exactly; don't also report by resemblance
        # A registered name under an unknown target still gets heuristic review.
        for (_, tname), (expected, provenance) in truth.items():
            if lit["values"] == expected:
                break
            if min(len(lit["values"]), len(expected)) < MIN_HEURISTIC_SIZE:
                continue
            if jaccard(lit["values"], expected) >= SIMILARITY:
                d3.append({
                    "at": f"{lit['file']}:{lit['line']}",
                    "name": lit["name"] or "(unnamed array)",
                    "resembles": tname,
                    "provenance": provenance,
                    "missing": sorted(expected - lit["values"]),
                    "extra": sorted(lit["values"] - expected),
                })
                break

    print(f"scanned literals: {len(named)} named, {len(unnamed)} unnamed"
          f"   registry: {len(REGISTRY)}   resolved: {len(truth)}"
          f"   scalars: {len(SCALARS)}   resolved: {scalars_resolved}"
          f"   patterns: {len(PATTERNS)}   resolved: {patterns_resolved}")
    print()

    if broken:
        print("SCHEMA PARSE FAILURES (registry no longer matches schema layout):")
        for key, provenance, err in broken:
            # REGISTRY keys are (target, name) tuples; SCALARS keys are plain
            # labels. Indexing a string here spells the label 's.o'.
            name = f"{key[0]}.{key[1]}" if isinstance(key, tuple) else str(key)
            print(f"  ! {name:<26} <- {provenance}: {err}")
        print()

    print(f"D1 stale literal vs schema   : {len(d1)}")
    for f in d1:
        print(f"  ! {f['at']}  {f['name']} (target={f['target']})")
        if f.get("note"):
            print(f"      {f['note']}")
        print(f"      authoritative: {f['provenance']}")
        if f["missing"]:
            print(f"      missing from literal: {f['missing']}")
        if f["extra"]:
            print(f"      stale in literal    : {f['extra']}")

    print(f"D2 registered but unscanned  : {len(d2)}")
    for f in d2:
        print(f"  ! {f['target']}.{f['name']} — expected in a script block, not found ({f['provenance']})")

    print(f"D4 scalar restated wrongly   : {len(d4)}")
    for f in d4:
        print(f"  ! {f['at']}  {f['label']}")
        if f.get("note"):
            print(f"      {f['note']}")
        else:
            print(f"      states {f['found']}, authoritative is {f['expected']} ({f['provenance']})")

    print(f"D5 duplicated regex diverged : {len(d5)}")
    for f in d5:
        print(f"  ! {f['name']} — {f['note']}")
        for line in f["detail"]:
            print(f"      {line}")

    print(f"D3 suspect unregistered list : {len(d3)}  (advisory)")
    for f in d3:
        print(f"  ? {f['at']}  {f['name']} resembles {f['resembles']} ({f['provenance']})")
        if f["missing"]:
            print(f"      missing: {f['missing']}")
        if f["extra"]:
            print(f"      extra  : {f['extra']}")

    # D2 counts. A registered literal that cannot be found means the check no
    # longer runs, which is indistinguishable from the check having always
    # passed -- the exact failure this tool exists to catch, so it must not be
    # advisory. D3 does NOT count: it is a resemblance heuristic and a false
    # positive there would block an unrelated command.
    defects = len(d1) + len(d2) + len(d4) + len(d5) + len(broken)
    print()
    print(f"enum_drift_defects={defects}  {'FAIL' if defects else 'PASS'}"
          f"   (D3={len(d3)} advisory)")
    if args.strict and defects:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
