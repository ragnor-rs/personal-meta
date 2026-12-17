# Matcher vocabularies

The word lists the matchers run on, kept out of the published tree.

| File | Read by | Rule it serves |
|---|---|---|
| `emotional.toml` | `scripts/emotional_keywords.py` | `.claude/rules/extraction-standards.md` → Emotional Content Requirement; gate E10 |
| `calendar.toml` | `scripts/calendar_filter.py` | the `calendar_filtered_count` term in the extraction ratio formula |

Each has a tracked `*.example.toml` beside it. Everything else in this directory is gitignored.

## Why the lists are not published

A tuned vocabulary is a description of the corpus it was tuned against, not a property of the engine. Every stem in a real affect list is there because its absence lost something in one particular set of messages, and every word in a real calendar list is a word that one particular diary uses — its clinics, its venues, its routines. Publish the list and you publish the shape of the life it indexes, one inferable noun at a time, which is what `scripts/leakcheck.py` exists to prevent.

The matching logic is not sensitive in that way and stays in the scripts, where it can be read and reviewed. The split is deliberate: **logic public, words private.**

Named entities — a specific clinic, a specific bank, a named venue — do not belong here at all. Those come from the taxonomy file in the profile directory (`social_signal.json`), which is further out still.

## How loading works

`paths.load_vocab(name)` reads `vocab/<name>.toml`, falls back to `vocab/<name>.example.toml`, and returns the table together with which of the two it used. There is no third fallback: a missing vocabulary raises rather than matching nothing, because a matcher with an empty list reports every milestone as free of affect and every calendar entry as uncategorised — an answer indistinguishable from a clean one.

**Callers must print the origin.** A run against the starter and a run against a tuned list produce identically shaped output with very different coverage, so `example` has to appear in the verdict rather than be inferred from the numbers. Gate E10 prints it; `calendar_filter.py` prints it on stderr every run.

## Starting a vocabulary

Copy the example, then grow it by running the checker and reading what it missed:

```bash
cp vocab/emotional.example.toml vocab/emotional.toml
python3 scripts/emotional_keywords.py        # self-test; reports which vocabulary loaded
```

Values in `calendar.toml` are regex **fragments** joined with `|`, so `\b`, `\s` and `$` are available and used. Matching is case-insensitive throughout. An empty list compiles to a pattern that never matches, never to one that matches everything.

The self-test fixtures each name the stem they depend on and SKIP when the loaded vocabulary lacks it, reporting the count both ways. A thin vocabulary therefore passes honestly — `positives=11/20` — instead of either failing or appearing to have been fully exercised.
