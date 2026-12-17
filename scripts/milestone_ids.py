#!/usr/bin/env python3
"""The milestone `id` convention, in code, once.

`docs/history-schema.md` -> Milestone `id` Convention and `/extract` Step 4.6
both state the format `{date}_{event_slug}`, and gate E16 enforces presence and
uniqueness — but until now nothing implemented it, so every batch hand-rolled a
slugifier and they could not agree. This module is the implementation the prose
describes; import it rather than writing a second one.

Rules, from the schema:
  - `date` is the milestone's own `date` verbatim, including imprecise forms
    (`2017`, `2001-Q3`), with a leading `~` dropped
  - `event_slug` comes from the first meaningful words of `event`: lowercased,
    transliterated to ASCII, non-alphanumerics collapsed to `_`
  - on collision, append `_2`, `_3`, ... checked against BOTH the ids already in
    history.json and the ids assigned earlier in the same batch
  - an id is never reused or renumbered; if a date is later corrected the id
    keeps its original prefix, because `people.json` `shared_events` points at it
"""

from __future__ import annotations

import re
import unicodedata

# Cyrillic -> ASCII. Longest-first so multi-char mappings win over their prefixes.
CYRILLIC = {
    "щ": "sch", "ш": "sh", "ч": "ch", "ц": "ts", "ю": "yu", "я": "ya",
    "ж": "zh", "х": "kh", "ё": "yo", "й": "y", "ъ": "", "ь": "",
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "з": "z",
    "и": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p",
    "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "ы": "y", "э": "e",
    "і": "i", "ї": "i", "є": "e", "ґ": "g",
}

SLUG_WORDS = 8          # "the first meaningful words of event"
SLUG_MAXLEN = 60


def transliterate(text: str) -> str:
    out = []
    for ch in text.lower():
        if ch in CYRILLIC:
            out.append(CYRILLIC[ch])
        else:
            # strip accents from Latin text; anything still non-ASCII drops out
            d = unicodedata.normalize("NFKD", ch)
            out.append("".join(c for c in d if not unicodedata.combining(c)))
    return "".join(out).encode("ascii", "ignore").decode("ascii")


def slugify(event: str) -> str:
    words = [w for w in re.split(r"[^a-z0-9]+", transliterate(event)) if w]
    slug = "_".join(words[:SLUG_WORDS])[:SLUG_MAXLEN].rstrip("_")
    return slug or "milestone"


def date_prefix(date: str) -> str:
    return (date or "").lstrip("~")


def make_id(milestone: dict, taken: set[str]) -> str:
    """Assign a unique id and record it in `taken` (mutated, so a batch cannot
    collide with itself — a history-only check is the documented failure)."""
    base = f"{date_prefix(milestone.get('date', ''))}_{slugify(milestone.get('event', ''))}"
    candidate, n = base, 1
    while candidate in taken:
        n += 1
        candidate = f"{base}_{n}"
    taken.add(candidate)
    return candidate


def self_check() -> int:
    failures = []
    taken: set[str] = set()
    cases = [
        # An apostrophe is a non-alphanumeric and collapses to "_", which is what
        # ids already on file do (…_marek_s_birthday_dinner).
        ({"date": "2013-06-08", "event": "Replied to Marek's thread about the keynote"},
         "2013-06-08_replied_to_marek_s_thread_about_the_keynote"),
        ({"date": "~2014", "event": "Annual budget review"}, "2014_annual_budget_review"),
        ({"date": "2001-Q3", "event": "Купил новый велосипед"},
         "2001-Q3_kupil_novyy_velosiped"),
    ]
    for milestone, expected in cases:
        got = make_id(milestone, taken)
        if got != expected:
            failures.append(f"{milestone['event']!r} -> {got!r}, expected {expected!r}")
    # collision suffixing
    a = make_id({"date": "2013-06-12", "event": "Same event"}, taken)
    b = make_id({"date": "2013-06-12", "event": "Same event"}, taken)
    if not (a == "2013-06-12_same_event" and b == "2013-06-12_same_event_2"):
        failures.append(f"collision suffix wrong: {a}, {b}")
    for f in failures:
        print(f"  ! {f}")
    print(f"milestone_ids_self_check={'PASS' if not failures else 'FAIL'}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(self_check())
