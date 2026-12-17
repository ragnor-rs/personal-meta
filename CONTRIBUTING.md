# Contributing

## Before anything else: no real people

This repository is the engine for a corpus of private personal data. The corpus is not here and must never arrive.

- **No real names, emails, phone numbers, message IDs, chat titles, file IDs or home paths** in code, docs, commits, issues or pull requests — yours or anyone else's.
- **Every example uses the cast in `docs/example-cast.md`.** Add to it rather than inventing a fresh name: an unfamiliar invented name beside a real one is indistinguishable, which is how a real one survives review.
- **No JSON.** `*.json` is gitignored at any depth, deliberately — the profile, the writer job files and the agent metadata are all JSON, and each has already been one directory away from a path-shaped rule. Anything that must ship is un-ignored by name.
- **Never attach a sample of your own corpus to an issue.** Describe the shape; synthesise a case.

**Turn the gate on, once per clone:**

```bash
git config core.hooksPath .githooks
```

`.githooks/pre-push` then runs the scan before every push and refuses the push on any finding. It uses the ~9-second metadata tier rather than `--deep`, because a four-minute pre-push gate gets bypassed and a bypassed gate is decoration. With no corpus present it prints a visible SKIP and allows the push — it says it did not check rather than reporting a clean it never established.

If you have a corpus wired up, `python3 scripts/leakcheck.py --deep` is the mechanical version of this rule: it reports every string that occurs both in a tracked file and in your private data, where "your private data" includes the host project's own notes and not just the profile files and source databases. The reviewed, accepted overlaps are listed with their reasons in `leakcheck-allow.txt`, each scoped to the file it was reviewed in (`path :: value`) so an exemption cannot quietly cover a file written later; anything else is a finding. An entry whose string no other tracked file publishes is a finding too — the allowlist is tracked, so a value copied from the corpus into it is published by the act of listing it. Each pattern-based check has a floor a pattern cannot see past — this one does not guess what private data looks like, so run it in addition to reading your diff, not instead.

**One class of finding is not a corpus overlap, and it is the one a differential scan cannot reach.** A value the engine *invented* to describe private data occurs in no corpus, so comparing against the corpus can never surface it: a skip-list entry naming one person's recurring appointment is this repository's own vocabulary. The ANCHORED check reports those by shape instead — a matcher literal anchoring a complete multi-word match asserts that this exact string occurs in the author's data, because a generic filter is written `workout`, not `^monday workout`. Only a genuine data format may be allowlisted; a calendar title, a venue or an appointment gets a generic pattern, or moves to the taxonomy file that lives beside the corpus.

Two of the checks are broad and report an **advisory** count that does not fail the run: the lowercase half of the matcher-vocabulary pass, and the host notes' proper nouns. Neither can tell a venue from an ordinary word by itself — there is no Russian word list, and an English one holds lemmas — so blocking on them would mean a gate that never goes green, which gets bypassed. Review them to zero before making a repository public, the same way `--deep` is a pre-publication step. The count is always printed, so a PASS can never be mistaken for having read them.

## Reporting a bug

Say what you ran, what it printed, and what you expected. Gate output is the useful artifact — it prints its denominator, so paste the whole line:

```
E22: FAIL — 1/12 months representing too small a share of their source-active days [2019-08 capture=29%<=31%]
```

A gate verdict you disagree with is a legitimate bug report. Several of these gates are deliberately two-sided, and a false positive is as much a defect as a miss.

## Making a change

```bash
python3 -m py_compile scripts/*.py
python3 scripts/enum_drift.py              # rules and code must agree
python3 scripts/history_check.py           # instruction files carry no history
python3 scripts/coverage.py --self-check
python3 scripts/milestone_overlap.py --self-check
python3 scripts/milestone_ids.py
python3 scripts/emotional_keywords.py
python3 scripts/extract_gates.py --year <a year in your corpus>
python3 scripts/leakcheck.py --deep         # refuses to run without a corpus, rather than reporting a false clean
```

All must pass. `extract_gates` may legitimately FAIL on data grounds — say which gates and why in the PR.

### Four rules this codebase enforces on itself

**A figure lives in exactly one place.** The 300-character `source_text` cap, the 11 categories, the source enum — each is stated once in `.claude/rules/`, and `scripts/enum_drift.py` reads the rule and compares it to the implementation on every run. Change the rule, not the copy; a copy that disagrees fails D1–D4.

**A word list is not a figure.** The matcher vocabularies are installation data, not engine constants: they live in `vocab/`, unpublished, with tracked `*.example.toml` starters. See `vocab/README.md` — logic public, words private.

**Instructions carry the current rule, never its history.** No "the previous version did X", no dated incident reports, no counts that decay. Keep the rationale, drop the tense. `scripts/history_check.py` checks the common shapes mechanically; a line that genuinely needs a date opts out with `<!-- history-ok: why -->`.

**A gate that cannot be satisfied by conforming data is not a gate.** If a threshold is arithmetic rather than a finding — a 10% floor applied to 4 milestones, a quarter that has not happened yet — emit SKIP with the numerator and denominator intact. A waived verdict must never read as a met one.

**Never silently cap coverage.** If a run samples, truncates or defers, print what it dropped. A sampled PASS is a statement about the draw and says nothing about the scope.

### Data paths

Always `from paths import HISTORY, PEOPLE, OUTPUT_DIR`. Never build a data path from `__file__` — there are two layouts in use and the module resolves both, plus the environment overrides.

### Style

Match the file you are editing. Comments explain *why a rule holds*, not what the line does; most of the comments in here record a failure mode that was paid for once already, so do not delete one without understanding what it is protecting.

No hard-wrapped prose in markdown — a paragraph is one line. Line breaks are structural only.

## Commit messages

Describe the mechanism, not the finding. Imperative, 1–2 lines. If the change is a data correction, name the file and the class of defect, never the corrected content.

## Security

See `SECURITY.md`. A vulnerability here almost certainly means a path by which private data could reach a public artifact — report it privately.
