#!/usr/bin/env python3
"""Filter + score Google Calendar events into milestone candidates.

Input: raw output from gcal_list_events MCP call (as a saved file or piped JSON).
       Handles both the MCP wrapper `[{"type":"text","text":"<json>"}]` and the
       inner `{"events":[...]}` shape directly.
Output: JSON array of milestone candidates conforming to history.json schema
        (date, event, category, impact, source, source_text, verification_level,
        people_involved). Each entry also carries review-only fields prefixed
        with `_`: `_score`, `_tier` (why the candidate qualified) and
        `_ambiguous` (name tokens the script refused to resolve).

Filters applied before scoring (drop):
  - auto-generated birthdays
  - noise keywords (routines, meals, workouts, meditation, study, grocery runs)
  - numeric trackers ("200 + 150 = 350", "2.0")
  - domain work slots ("1. Health", "2. Meta")
  - recurring 2-4 letter uppercase acronyms (project shortcodes)

Scoring (sum; tier A >=3, B 1-2, C <1):
  +2 location present
  +2 known person from people.json matched in summary
  +2 travel prefix (To/На/К/Встреча/Meet/Call)
  +1 non-recurring / -2 recurring (a recurringEventId is a standing slot, not an event)
  +1 all-day event
  -2 errand patterns (cleaning/delivery/docs/check/shopping)
  -3 study patterns (recurring prep blocks)

Category inference (in order):
  travel | family | relationship | health | finances | recreation | career | personal

Cross-reference:
  people_involved holds canonical people[].name values, never bare name tokens.
  A token is resolved only when exactly one people.json entry claims it (via
  name or name_variants). Shared first names ("Oskar", "Glasha"
  claimed by several entries) resolve to nobody: they land in `_ambiguous` with the candidate
  owners so the merge step disambiguates by hand instead of the script guessing.
  Single-owner is NOT a correctness guarantee -- a calendar title carries no
  identity key, and most single-token labels have exactly one claimant, so an
  owner-count test accepts nearly all of them. `_people_evidence` records which
  token produced each name (`token:Leo` vs a full canonical match) so the merge
  step can tell a full-name match from a nickname once the canonical name has
  replaced the token.
  Family tokens derived from people.json entries whose context contains
  father/mother/brother/sister/parent (case-insensitive).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

# ---------------------------------------------------------------------------
# Noise patterns
# ---------------------------------------------------------------------------

# Installation-specific vocabulary — the banks, clinics, venues and recurring
# calendar labels of one particular person. Those name the subject's life, not
# the shape of a calendar, so they live beside the corpus in the taxonomy file
# and never in this repository. An absent taxonomy costs recall only: an
# unrecognised token scores lower and lands in a lower tier for review, which
# is the safe direction for a filter whose output a human reads anyway.
TAXONOMY_PATH = paths.PROFILE_DIR / "social_signal.json"


def _taxonomy() -> dict:
    if not TAXONOMY_PATH.exists():
        return {}
    try:
        return json.loads(TAXONOMY_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"  ! unreadable taxonomy {TAXONOMY_PATH}: {exc}", file=sys.stderr)
        return {}


_TAX = _taxonomy()


def _alt(key: str) -> str:
    """Taxonomy terms as a regex alternation fragment, or '' when absent.

    Terms are stored as plain text, never as patterns: the taxonomy is data and
    a regex in it would be escaped into a literal here, matching nothing. A run
    of whitespace inside a term becomes `\\s+` after escaping, so a two-word
    term still matches a line-wrapped or double-spaced calendar title.
    """
    terms = [re.sub(r"(?:\\\s)+", r"\\s+", re.escape(t.strip()))
             for t in _TAX.get(key, []) if t and t.strip()]
    return ("|" + "|".join(terms)) if terms else ""


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------
# The category words are data, not logic: they are the vocabulary one diary
# uses, so a list of them describes the life it indexes. The tuned file is
# gitignored and `vocab/calendar.example.toml` is the published starter — see
# `paths.load_vocab`. `VOCAB_ORIGIN` is reported by the CLI, because a run
# categorised with the thin starter is a different claim from one categorised
# with the tuned list and the output looks identical either way.
#
# Named entities — specific providers, venues, institutions — are NOT here.
# They come from the taxonomy file in the profile directory, via `_alt()`.
_VOC, VOCAB_ORIGIN = paths.load_vocab("calendar")

# A group built from an empty vocabulary must never match. `()` matches the
# empty string, so an absent key would otherwise categorise everything.
NEVER = r"(?!)"


def _terms(key: str) -> list[str]:
    return [str(x) for x in _VOC.get(key, []) if str(x).strip()]


def _grp(key: str, taxonomy_key: str = "") -> str:
    """`(a|b|c)` from a vocabulary key, with taxonomy terms appended."""
    frags = "|".join(_terms(key))
    extra = _alt(taxonomy_key) if taxonomy_key else ""
    return f"({frags}{extra})" if frags or extra else NEVER


NOISE_KEYWORDS = set(_terms("noise_keywords")) | set(_TAX.get("calendar_noise_keywords", []))

NOISE_RE = [
    re.compile(r"^\d+(\.\d+)?$"),                                # "2", "2.0"
    re.compile(r"^\d+\s*[+\-*=]"),                               # "200 + 150 = 350"
]
# A title ENDING in one of these is a routine, not an event.
NOISE_RE += [re.compile(rf"{s}$", re.IGNORECASE) for s in _terms("noise_suffixes")]
if _domains := _terms("noise_domain_prefixes"):
    # "1. Health", "2. Career" — a numbered life-domain heading.
    NOISE_RE.append(re.compile(r"^\d+\.\s*(" + "|".join(_domains) + ")", re.IGNORECASE))

RECURRING_ACRONYM_RE = re.compile(r"^[A-Z]{2,4}$")

# ---------------------------------------------------------------------------
# Scoring patterns
# ---------------------------------------------------------------------------

TRAVEL_PREFIX_RE = re.compile(r"^" + _grp("travel_prefixes"), re.IGNORECASE)
ERRAND_RE = re.compile("|".join(_terms("errand_terms")) or NEVER, re.IGNORECASE)
STUDY_RE = re.compile(r"^Study(\s|$)", re.IGNORECASE)

# ---------------------------------------------------------------------------
# Category inference
# ---------------------------------------------------------------------------

TRAVEL_RE = re.compile(r"^" + _grp("travel_terms"), re.IGNORECASE)
HEALTH_RE = re.compile(_grp("health_terms", "health_providers"), re.IGNORECASE)
FINANCES_RE = re.compile(_grp("finance_terms", "finance_institutions"), re.IGNORECASE)
RECREATION_RE = re.compile(_grp("recreation_terms", "recreation_venues"), re.IGNORECASE)
CAREER_RE = re.compile(_grp("career_terms"), re.IGNORECASE)
# Used to mark people.json entries as direct family (parents / siblings only).
FAMILY_CONTEXT_RE = re.compile(r"^" + _grp("family_context_terms") + r"\b", re.IGNORECASE)
# Summary-level family keywords (catches references like "Meet bro", "Dad's b-day",
# a summary naming a relative even when no name token matches).
_fam_alts = []
if _w := _terms("family_summary_words"):
    _fam_alts.append(r"\b(" + "|".join(_w) + r")\b")
if _s := _terms("family_summary_stems"):
    _fam_alts.append(r"(" + "|".join(_s) + r")\w*")
FAMILY_SUMMARY_RE = re.compile("|".join(_fam_alts) or NEVER, re.IGNORECASE)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

TOKEN_SPLIT_RE = re.compile(r"[\s,;:.()?!\[\]{}\"'/\\]+")
NAME_TOKEN_RE = re.compile(r"^[A-ZА-ЯЁ][a-zа-яё\-]+$")
# people.json uses a trailing parenthetical as a disambiguating qualifier, and it
# is not part of the name: "Marek (Birdwatching Club)", "Marlena (Trondheim)",
# "Marek Halvorsen (recruiter)". Tokenising it turns venue and job words into name
# tokens — "Flight to Trondheim" then resolves to Marlena. Strip it before splitting.
PAREN_QUALIFIER_RE = re.compile(r"\([^)]*\)")

# Russian case endings for crude stemming so "Эмиля"/"Эмилем" match "Эмиль",
# "Глаше" matches "Глаша", etc. Stem the WORD (from calendar summary) and compare
# to raw tokens (from people.json which stores nominative).
RUSSIAN_ENDING_RE = re.compile(
    r"(ами|ями|ыми|ими|ого|его|ому|ему|ой|ей|ою|ею|ом|ем|ым|им|ах|ях|ов|ев|"
    r"а|я|у|ю|е|и|ы|о)$"
)


def russian_stem(word: str) -> str:
    """Strip up to two layers of common Russian case endings."""
    if not word or not any("а" <= ch.lower() <= "я" or ch.lower() == "ё" for ch in word):
        return word
    current = word
    for _ in range(2):
        match = RUSSIAN_ENDING_RE.search(current)
        if not match:
            break
        trimmed = current[: len(current) - len(match.group())]
        if len(trimmed) < 3:
            break
        current = trimmed
    return current


def load_name_tokens(people_path: Path):
    """Build (token_owners, family_tokens) from people.json.

    token_owners  — capitalised token (>=3 chars, from name + name_variants)
                    mapped to the SET of canonical people[].name values that
                    claim it. A token with several owners is ambiguous and must
                    not be resolved to any one of them: "Oskar" may be
                    claimed by several entries. Callers resolve only single-owner
                    tokens; see build_milestone().
    family_tokens — tokens that appear ONLY in direct-family entries (parents,
                    siblings) and nowhere else. Shared first names like "Glasha"
                    are excluded here because they also match unrelated people.
    """
    data = paths.load_json(people_path)
    token_owners: dict[str, set[str]] = {}
    fam_candidates: set[str] = set()
    non_family: set[str] = set()

    for person in data.get("people", []):
        canonical = person.get("name") or ""
        context = (person.get("context") or "").strip()
        is_direct_family = bool(FAMILY_CONTEXT_RE.match(context))
        target = fam_candidates if is_direct_family else non_family
        names = [canonical] + (person.get("name_variants") or [])
        for raw in names:
            if not raw:
                continue
            raw = PAREN_QUALIFIER_RE.sub(" ", raw)
            for token in TOKEN_SPLIT_RE.split(raw):
                token = token.strip()
                if len(token) >= 3 and NAME_TOKEN_RE.match(token):
                    if canonical:
                        token_owners.setdefault(token, set()).add(canonical)
                    else:
                        token_owners.setdefault(token, set())
                    target.add(token)
    family_tokens = fam_candidates - non_family
    return token_owners, family_tokens


def resolve_tokens(matched_tokens: set[str], token_owners: dict[str, set[str]]):
    """Split matched tokens into (canonical names, ambiguous token -> owners).

    A token resolves only when exactly one people.json entry claims it. Anything
    claimed by two or more entries is reported, not guessed — emitting the bare
    token would pass the REF_DANGLING gate while silently attributing the event
    to whichever namesake happens to hold that spelling.
    """
    resolved: set[str] = set()
    ambiguous: dict[str, list[str]] = {}
    evidence: dict[str, str] = {}
    for token in matched_tokens:
        owners = token_owners.get(token) or set()
        if len(owners) == 1:
            owner = next(iter(owners))
            resolved.add(owner)
            # Record WHICH token resolved this person. A calendar title carries no
            # identity key, so every name here rests on a label and nothing else --
            # but a full canonical-name match ("Nikita Barsov") and a bare nickname
            # ("Leo") are not equal evidence, and once the token is replaced by the
            # canonical name downstream they become indistinguishable. Single-owner
            # is NOT a safety property: most single-token labels have exactly one
            # claimant, so an owner-count test accepts nearly all of them.
            evidence[owner] = token if token == owner else f"token:{token}"
        elif owners:
            ambiguous[token] = sorted(owners)
    return sorted(resolved), ambiguous, evidence


def unwrap_mcp_payload(raw: str):
    """Accept either MCP tool-result wrapper or raw gcal JSON."""
    data = json.loads(raw)
    if (
        isinstance(data, list)
        and data
        and isinstance(data[0], dict)
        and data[0].get("type") == "text"
        and "text" in data[0]
    ):
        data = json.loads(data[0]["text"])
    return data


def is_noise(summary: str, recurring: bool) -> bool:
    if not summary:
        return True
    if summary in NOISE_KEYWORDS:
        return True
    for pat in NOISE_RE:
        if pat.search(summary):
            return True
    if recurring and RECURRING_ACRONYM_RE.match(summary):
        return True
    return False


def find_known_names(summary: str, token_owners: dict[str, set[str]]) -> set[str]:
    """Return the raw name TOKENS present in the summary (not canonical names)."""
    found: set[str] = set()
    for raw in TOKEN_SPLIT_RE.split(summary):
        word = raw.strip()
        if len(word) < 3:
            continue
        if word in token_owners:
            found.add(word)
            continue
        stemmed = russian_stem(word)
        if len(stemmed) >= 3 and stemmed != word and stemmed in token_owners:
            found.add(stemmed)
    return found


def score_event(summary: str, location: str, recurring: bool, all_day: bool,
                matched_names: set[str]) -> int:
    score = 0
    if location:
        score += 2
    if not recurring:
        score += 1
    else:
        # A recurringEventId marks a standing slot, not an occurrence. One instance
        # of a weekly "Parents" call slot is not a visit, and a name match alone
        # (+2) must not carry it into tier B, where it reads as corroborate-me
        # rather than skip-me.
        score -= 2
    if all_day:
        score += 1
    if TRAVEL_PREFIX_RE.match(summary):
        score += 2
    if matched_names:
        score += 2
    if ERRAND_RE.search(summary):
        score -= 2
    if STUDY_RE.match(summary):
        score -= 3
    return score


def infer_category(summary: str, location: str, matched_names: set[str],
                   family_tokens: set[str]) -> str:
    if TRAVEL_RE.match(summary):
        return "travel"
    # Family detection: either a family-distinctive name token matched, OR the
    # summary itself uses an explicit family keyword (bro/dad/mom/братом/...).
    if matched_names & family_tokens:
        return "family"
    if FAMILY_SUMMARY_RE.search(summary):
        return "family"
    blob = f"{summary} {location}"
    if RECREATION_RE.search(blob):
        return "recreation"
    if HEALTH_RE.search(blob):
        return "health"
    if FINANCES_RE.search(blob):
        return "finances"
    if matched_names:
        return "relationship"
    if CAREER_RE.search(summary):
        return "career"
    return "personal"


def extract_date(event: dict) -> str:
    start = event.get("start") or {}
    raw = start.get("dateTime") or start.get("date") or ""
    return raw[:10]


def build_milestone(event: dict, score: int, matched_names: set[str],
                    family_tokens: set[str],
                    token_owners: dict[str, set[str]]) -> dict:
    summary = event.get("summary") or ""
    location = event.get("location") or ""
    date = extract_date(event)

    event_text = f"{summary} at {location}" if location else summary
    category = infer_category(summary, location, matched_names, family_tokens)
    source_text = f'"{summary}" (Google Calendar: {date} "{summary}")'
    people_involved, ambiguous, evidence = resolve_tokens(matched_names, token_owners)

    # No `id` here on purpose: history-schema ids need a file-global collision
    # suffix, which only the merge step (with history.json in hand) can compute.
    # Candidates are pre-merge, so the id is assigned there, not here.
    return {
        "date": date,
        "event": event_text[:300],
        "category": category,
        "impact": "",
        # Canonical enum value (docs/people-schema.md -> Sources Enum). The verbose
        # "Google Calendar" name belongs in source_text above, for human readability,
        # and nowhere else -- emitting it here produced milestones that fail gate E19.
        "source": "calendar",
        "source_text": source_text[:200],
        "verification_level": "MEDIUM",
        "people_involved": people_involved,
        "_score": score,
        "_tier": tier_for(score),
        "_ambiguous": ambiguous,
        "_people_evidence": evidence,
    }


def tier_for(score: int) -> str:
    return "A" if score >= 3 else ("B" if score >= 1 else "C")


def process(events: list, token_owners: dict[str, set[str]],
            family_tokens: set[str], min_tier: str) -> list:
    """Return schema-compliant milestone candidates at or above min_tier."""
    thresholds = {"A": 3, "B": 1, "C": -999}
    min_score = thresholds[min_tier]

    out: list[dict] = []
    for event in events:
        summary = event.get("summary") or ""
        location = event.get("location") or ""
        recurring = bool(event.get("recurringEventId"))
        all_day = bool(event.get("allDay"))

        if is_noise(summary, recurring):
            continue

        matched = find_known_names(summary, token_owners)
        score = score_event(summary, location, recurring, all_day, matched)
        if score < min_score:
            continue
        out.append(build_milestone(event, score, matched, family_tokens, token_owners))
    return out


def tier_counts(events: list, token_owners: dict[str, set[str]],
                family_tokens: set[str]):
    """Return (input_total, excluded, A_count, B_count, C_count) without building
    the full milestone objects — used by --stats."""
    counts = {"A": 0, "B": 0, "C": 0}
    excluded = 0
    ambiguous_events = 0
    for event in events:
        summary = event.get("summary") or ""
        location = event.get("location") or ""
        recurring = bool(event.get("recurringEventId"))
        all_day = bool(event.get("allDay"))
        if is_noise(summary, recurring):
            excluded += 1
            continue
        matched = find_known_names(summary, token_owners)
        score = score_event(summary, location, recurring, all_day, matched)
        if resolve_tokens(matched, token_owners)[1]:
            ambiguous_events += 1
        counts[tier_for(score)] += 1
    return (len(events), excluded, counts["A"], counts["B"], counts["C"],
            ambiguous_events)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--events", type=Path,
                    help="Path to events JSON file (MCP output or raw gcal result). "
                         "Reads stdin if omitted.")
    ap.add_argument("--people", type=Path, required=True,
                    help="Path to profile/people.json")
    ap.add_argument("--min-tier", choices=["A", "B", "C"], default="A",
                    help="Minimum tier to include in output (default: A).")
    ap.add_argument("--stats", action="store_true",
                    help="Print tier counts to stderr and no JSON output.")
    args = ap.parse_args()

    if args.events and not args.events.exists():
        print(f"error: events file not found: {args.events}", file=sys.stderr)
        return 2
    if not args.people.exists():
        print(f"error: people file not found: {args.people}", file=sys.stderr)
        return 2

    raw = args.events.read_text() if args.events else sys.stdin.read()
    data = unwrap_mcp_payload(raw)
    events = data.get("events", data) if isinstance(data, dict) else data

    token_owners, family_tokens = load_name_tokens(args.people)

    # Which vocabulary categorised this run, always. The starter list and a
    # tuned one produce output of the same shape and very different coverage,
    # so a run that silently used the starter would read as a tuned one.
    print(f"vocabulary={VOCAB_ORIGIN} (vocab/calendar)", file=sys.stderr)

    if args.stats:
        total, excluded, a, b, c, amb = tier_counts(events, token_owners, family_tokens)
        print(
            f"input={total} excluded={excluded} A={a} B={b} C={c} "
            f"ambiguous_name_events={amb}",
            file=sys.stderr,
        )
        return 0

    candidates = process(events, token_owners, family_tokens, args.min_tier)
    json.dump(candidates, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
