#!/usr/bin/env python3
"""Emotional-content keyword matcher — one stem list, used by every checker.

Why this exists
---------------
Every checker that asks "does this milestone carry affect?" must ask it with
one list, or the same milestone gets two verdicts depending on which file the
reader consulted. This module owns the matching; it owns no words.

The words live in `vocab/emotional.toml`, which is gitignored, because a tuned
stem list is a fact about one corpus rather than about the engine: each stem
is there because something in the corpus collided with its absence.
`vocab/emotional.example.toml` is the published starter and the fallback, and
`VOCAB_ORIGIN` records which of the two was loaded.

Matching rules
--------------
- Stems are anchored at a word start (``\\b``), never mid-word. The old regex
  used bare substrings, so ``anger`` matched "danger" and scored a logistics
  milestone as emotional.
- Suffixes are free: ``frustrat`` matches frustrated / frustration, ``reject``
  matches rejected / rejection.
- ``numb`` carries an explicit exclusion for "number", the one collision a
  word-start anchor does not resolve.
- Scanning covers `event` + `impact` + `source_text`. `source_text` is the most
  affect-dense field and is often the only place the feeling is
  stated at all.

Usage
-----
    from emotional_keywords import matches, stem_hits
    matches("Felt anxious about the move")      # -> True

    python3 scripts/emotional_keywords.py       # self-test
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

# The words are data, not code. See `paths.load_vocab` for why the tuned list
# is not published and why the origin has to be reported rather than assumed.
_VOCAB, VOCAB_ORIGIN = paths.load_vocab("emotional")

EMOTIONAL_STEMS = frozenset(_VOCAB["stems"])
# Continuations that turn a stem into an unrelated word. A word-start anchor
# already kills danger/surge/enjoy; these are the ones that survive it.
NEGATIVE_SUFFIX = dict(_VOCAB.get("negative_suffix", {}))

# Fields scanned by callers. Kept in the vocabulary so every checker agrees.
SCANNED_FIELDS = tuple(_VOCAB.get("scanned_fields", ("event", "impact", "source_text")))


def _pattern(stem: str) -> str:
    tail = NEGATIVE_SUFFIX.get(stem)
    return rf"\b{stem}(?!{tail})" if tail else rf"\b{stem}"


_RE = re.compile("|".join(_pattern(s) for s in sorted(EMOTIONAL_STEMS)), re.I)
_PER_STEM = {s: re.compile(_pattern(s), re.I) for s in EMOTIONAL_STEMS}


def matches(text: str) -> bool:
    """True if `text` contains any emotional stem."""
    return bool(text) and _RE.search(text) is not None


def stem_hits(text: str) -> set[str]:
    """Which stems fired — for explaining a verdict, not for counting."""
    if not text:
        return set()
    return {s for s, rx in _PER_STEM.items() if rx.search(text)}


def milestone_text(milestone: dict) -> str:
    """The concatenation E10 scans for one milestone."""
    return " ".join(str(milestone.get(f) or "") for f in SCANNED_FIELDS)


def _self_test() -> int:
    """Exercise the matching mechanics against whichever vocabulary is loaded.

    Each fixture names the stem it depends on, because the shipped example list
    is deliberately thinner than a tuned one. A fixture whose stem is absent is
    SKIPPED and counted, never silently dropped: the printed line says how many
    of each kind actually ran, so a vocabulary that exercises almost nothing
    cannot read as a clean pass.
    """
    # (text, stem the fixture depends on)
    positives = [
        ("Felt anxious about the move", "anxious"),
        ("Angry at the delay", "angry"),
        ("A breakthrough in therapy", "breakthrough"),
        ("Grieving the loss", "grieving"),
        ("Burnout after the launch", "burnout"),
        ("Overwhelmed by the workload", "overwhelm"),
        ("Numb for weeks afterwards", "numb"),
        ("Urge to quit", "urge"),
        ("Sadness lingered", "sad"),
        ("Deep relief when it closed", "relief"),
        ("Humiliated in front of the team", "humiliat"),
        ("Rejection stung", "reject"),
        ("Тревога перед выступлением", "тревог"),
        ("Жизнь без цели утомляет и кажется невыносимой", "невыносим"),
        ("Одиночество - это отсутствие принятия", "одиночеств"),
        ("Он очень устал от работы", "устал"),
        ("Мне жаль упущенного шанса", "жаль"),
        ("Сердце колотилось от страха", "страх"),
        ("Я горжусь законченной теплицей", "горж"),
        ("Сильное разочарование", "разочаров"),
    ]
    # (text, stem whose presence makes the test meaningful; None = always)
    negatives = [
        ("Renewed the danger-pay clause", "anger"),
        ("A surge in traffic", "urge"),
        ("Enjoyed the trip", "joy"),            # must not fire mid-word
        ("Invoice number 4471 sent", "numb"),   # the one case an anchor misses
        ("Signed the lease and moved boxes", None),
        ("", None),
        # Russian collisions a word-start anchor alone does not resolve. Each
        # names a stem deliberately ABSENT from the list, or one carrying a
        # negative suffix; see docs/example-cast.md -> two linguistic exceptions.
        ("Оформил договор страхования на год", "страх"),   # страхование != страх
        ("Встретил Владимира Горецкого на улице", None),    # Горецкий != горе
        ("Поздравил Надежду с днем рождения", None),       # Надежда != надежд
        ("Заказал бокал вина", None),                      # вина (wine) != вина (guilt)
        ("Любой каталог запчастей годится", None),         # любой != любовь
        ("Переехал в новый город", None),                  # город != гордость
    ]

    failures, ran_pos, ran_neg, skipped = [], 0, 0, []
    for text, stem in positives:
        if stem not in EMOTIONAL_STEMS:
            skipped.append(stem); continue
        ran_pos += 1
        if not matches(text):
            failures.append(f"expected match via {stem!r}: {text!r}")
    for text, stem in negatives:
        if stem is not None and stem not in EMOTIONAL_STEMS:
            skipped.append(stem); continue
        ran_neg += 1
        if matches(text):
            failures.append(f"unexpected match: {text!r} via {sorted(stem_hits(text))}")

    print(f"stems={len(EMOTIONAL_STEMS)} vocab={VOCAB_ORIGIN} "
          f"positives={ran_pos}/{len(positives)} negatives={ran_neg}/{len(negatives)}"
          + (f" skipped_stems={sorted(set(skipped))}" if skipped else ""))
    for fail in failures:
        print(f"  ! {fail}")
    ok = not failures
    print(f"emotional_keywords_self_test={'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_self_test())
