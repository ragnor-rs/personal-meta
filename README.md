# personal-meta

An extraction and validation engine for a personal knowledge base built out of your own message history.

Point it at your Telegram, WhatsApp, email, notes and calendar exports and it writes a structured profile: a timeline of life events, each one quoting the message or email it came from, and a people graph keyed on identity rather than on names. Then it checks its own work — 24 extraction gates, 13 validation gates, 8 structure gates — and tells you where the result is thin, where it is over-written, and which claims cite a row that does not say what the claim says.

**This repository contains no data.** The corpus it runs against is private and lives outside the tree. Every example in here uses an invented cast; see `docs/example-cast.md`.

## Why this exists rather than "summarise my chat logs"

An LLM handed a million messages will produce a plausible life story. The failure modes are specific and they do not announce themselves:

- **Fabricated quotes.** A paraphrase presented as verbatim reads fine to a human and fails an exact comparison instantly. `scripts/sample_citations.py` compares every sampled quote against the row it names.
- **Invented density.** One real day written up as twelve entries scores *better* on any count-based coverage metric. Gate E21 measures milestones per distinct day against the era median and catches it.
- **Silent absence.** A month whose entries all land in its first week looks complete by volume. Gate E22 measures distinct days covered against source-active days.
- **The corpus that was never opened.** A window can pass coverage, grain and capture with every milestone sourced from somewhere other than the corpus that dominates it. Gate E23 is the only check that sees this, and it is the one that found 100 of 242 months unread in the corpus this was built on.
- **Name collisions.** Two people called «Саша», one person with two Telegram accounts, a transliteration pair no string match will merge. `scripts/identity_check.py` resolves on `telegram_id` / email / phone first, and refuses to auto-merge what it cannot key.

Every gate prints its denominator, and the ones that cannot be satisfied by conforming data SKIP loudly instead of passing.

## Requirements

Python 3.11+. `telethon` only if you sync Telegram live — everything else is standard library. No build step, no package.

```bash
git clone <this repo> && cd personal-meta
pip install -r requirements.txt   # telethon, optional
python3 scripts/paths.py          # shows where it will look for data
```

## Where the data goes

Three directories, all gitignored, all configurable:

| | Default | Holds |
|---|---|---|
| `profile_dir` | `profile/` | `active.json`, `stable.json`, `people.json`, `history.json` |
| `corpus_dir` | `corpus/` | `corpus.toml` settings and `eras.md`, describing your corpus. Copy the tracked `*.example.*` starters — see `corpus/README.md` |
| `output_dir` | the job directory (`python3 scripts/paths.py --output`) | job files the writers consume — the provenance record for every change |

Copy `config.example.toml` to `config.toml` to point them elsewhere, or set `$PERSONAL_PROFILE_DIR` / `$PERSONAL_OUTPUT_DIR` for one run. Raw corpora go in `sources/`, also gitignored.

To see it work before you have a corpus, generate a synthetic one:

```bash
python3 scripts/make_sample.py              # 12 invented milestones, 7 invented people
python3 scripts/extract_gates.py --year 2019
```

```
scope=2019  scoped_milestones=12/12  people=7
E1:  PASS — 0/12 milestones with missing (0) or over-300-char (0) source_text
E10: PASS — 6/12 milestones carrying emotional content = 50.0% (floor 10%)
E17: PASS — 0/24 cross-reference defects: 0 unresolvable, 0 forward-only, 0 backward-only
E21: SKIP — density axis unavailable: sources/ not found
...
extract_gates: 13/13 PASS  SKIPPED: E21, E22, E23
```

The three SKIPs are the density gates, which need the raw corpora. They say so rather than scoring zero — a gate that cannot be satisfied by conforming data is not a gate.

The sample is **generated, not committed**: `*.json` is gitignored at any depth, and a checked-in fixture is one `git add -f` away from teaching the next person that JSON in this tree is sometimes fine.

## The pipeline

Three Claude Code skills, run in this order. Each sets `disable-model-invocation: true`, so none of them starts on its own — they write to the profile, and that is a decision you make:

1. **`/extract`** — four parallel agents, one per quarter, read the sources and return structured JSON. The orchestrator dedups across agents, assigns milestone ids, resolves person references, writes, then runs gates E1–E24.
2. **`/fix-structure`** — schema compliance and referential integrity. Repairs what is mechanically repairable; four violation classes are surfaced to a human rather than auto-fixed. Gates S1–S7.
3. **`/validate-data`** — samples the result and scores it on correctness, completeness and adherence. Gates V1–V13.

Structure runs *before* validation: referential integrity is repaired in `/fix-structure`, so validating first scores a file whose cross-references may not resolve.

Without Claude Code the scripts still stand alone — `coverage.py`, `density_audit.py`, `extract_gates.py`, `identity_check.py` and the rest are ordinary CLI tools over the profile JSONs.

## What's in here

| | |
|---|---|
| `scripts/` | The engine. Gates, importers, writers, audits. ~35 files, no framework. |
| `docs/` | Schemas for the four profile files, the source contract, the example cast. |
| `.claude/rules/` | The rules the gates enforce, each the single source of truth for its figure. `scripts/enum_drift.py` fails the build if a rule and its implementation disagree. |
| `.claude/skills/` | The pipeline itself — `/extract`, `/fix-structure`, `/validate-data` — plus `/validate-instructions` and the Telegram importer. The three that write to the profile set `disable-model-invocation: true`, so they run only when you ask for them by name. |
| `.claude/hooks/` | Guard rails: read-only SQL, approval gates, CRLF normalisation. |
| `.githooks/pre-push` | Runs `leakcheck` before every push and refuses on any finding. Enable with `git config core.hooksPath .githooks`. |
| `leakcheck-allow.txt` | Overlaps between the tracked files and the private corpus that were reviewed and accepted, each scoped to the file it was reviewed in (`path :: value`). `scripts/leakcheck.py` reads it by default; `--no-allow` audits it, and an entry no other tracked file publishes is reported as a leak in its own right. |

**Read the hooks before you enable them.** `approve-safe-commands.sh` and `approve-project-edits.sh` auto-approve a broad class of shell commands and any edit under the repository root. That is a deliberate trade for an agent doing bulk data work on a local corpus, and it is the wrong default for anything that touches a network or a shared machine. They are inert until wired into your own Claude Code settings, which this repository does not ship.

## Honest limits

- **Bring your own importers.** Telegram, WhatsApp, Google Keep, Obsidian and Evernote have working paths. Anything else needs an adapter that produces the schema in `docs/sources.md`.
- **It is built for a bilingual corpus.** The emotional-content matcher is English + Russian, and `.claude/rules/cyrillic-matching.md` exists because SQLite's `LIKE` folds ASCII only. A monolingual corpus works; a third language needs stems added.
- **The coverage weights are not calibrated.** They are settings in `corpus.toml`, and the ratio should be read as a relative signal, not an absolute one. Re-deriving it from actual milestone counts would make it self-fulfilling.
- **It assumes one person.** The profile model is singular throughout.

## License

MIT — see `LICENSE`.
