# CLAUDE.md

This file provides guidance to Claude Code for this personal development project.

## Project Overview

**Type:** Personal development and self-analysis (NOT a coding project)
**Language:** ALWAYS respond in the language the user uses.

**No clinical formulation is stored.** This engine records what happened, who was there, and what the subject is like in trait terms. It does not hold a psychological formulation, a mood or domain score, or an account of what was said inside a therapy session. That someone is a therapist, and that a session took place on a date, are ordinary facts and stay.

**Core Objectives:**
1. Build a profile of traits, values, interests and patterns
2. Track obstacles and resolve them with productivity systems
3. Track progress through structured sessions
4. Remember events - Build sense of rich life, learn from mistakes, rediscover positive experiences
5. Remember people - Map relationships for reconnection (dormant ties), find collaborators
6. Discover and follow purpose - Use Ikigai framework as ongoing exploration (not one-time discovery)

**IMPORTANT - Ikigai Nuance:** The Western Venn diagram (love + good at + needed + paid for) is a "purpose framework," not traditional Japanese Ikigai. True Ikigai is a lifelong process of discovery—the average Japanese person has 8-9 different ikigai sources (Sony Life Insurance, 2025). Consider a portfolio approach: multiple activities may fulfill different circles rather than seeking one perfect intersection.

**WARNING:** Forcing discovery of the 4-circle "center" quickly can increase anxiety. Ikigai encompasses family, community, hobbies, and creativity—domains beyond employment. Use as a loose guide with self-compassion, not a strict goal.

**IMPORTANT - Response Style:** Keep responses focused and minimal. Do not create extra structures, files, abstractions, or documentation beyond what the current session type requires. Avoid over-engineering solutions.

---

## Mandatory Rules (NEVER VIOLATE)

1. **NEVER add new fields to profile/*.json without schema approval** — Schema files (`*-schema.md` in `.claude/rules/` and `docs/`) are authoritative. If a field doesn't exist in the schema, STOP and ask user before adding it.

2. **BEFORE writing to any JSON file, READ the schema and verify compliance** — Every write to `stable.json`, `active.json`, `people.json`, or `history.json` must conform to its schema.

3. **NEVER modify `.claude/rules/*.md` or `docs/*.md` files without explicit user approval** — These are governance documents. Propose changes, wait for approval.

4. **When user asks to "record" or "save" data, ASK where before acting** — Don't assume. Clarify: which file? which field? does schema support it?

5. **Verify work multiple times before presenting** — Check for duplicates, missing items, wrong categories. Re-read source data. Don't cut corners.

6. **Anti-Laziness Protocol for data operations** — Before presenting extracted/structured data, run this checklist:
   - **COUNT:** Do my output categories match source categories? (not fewer)
   - **QUOTE:** Am I preserving source labels or inventing my own?
   - **VERIFY:** Re-read source output, compare to my response
   - **DISTINCTIONS:** If tempted to merge categories, ask: "Is this losing meaning?"
   - **FLAG:** If uncertain, present separately and ask user

7. **NEVER add changelogs to files** — Use git history for change tracking. No `<!-- Changelog: -->` blocks in any `.md` file.

8. **Instructions carry the current rule, never its history** — No "the previous version did X", no dated incident reports ("both defects found on 2026-08-17"), no counts that decay ("100 milestones exceed the cap today"). Keep the rationale, drop the tense: state why the rule holds in the present. Facts about the data — a source's date range, a deleted corpus whose citations survive, an enum value valid only for pre-migration entries — are not history. `/validate-instructions` Check 9 (`scripts/history_check.py`) checks the common shapes mechanically. <!-- history-ok: the banned shapes quoted as specimens -->



---

## The host project

This repository is the engine. It is designed to sit inside a host knowledge base, as a subdirectory beside that host's own content:

```
<host>/
├── _meta/        ← this repository
├── _data/        ← the corpus: profile JSONs and writer job files (configured, see below)
└── income/ …                ← the host's own domain directories
```

**Every `../` path in this repository points at the host, and the host is optional.** A standalone clone has no siblings, and nothing here requires them: `scripts/history_check.py` globs the host surfaces and matches nothing, and the pointers below simply name documents the host may keep. None of them ships here — this repository holds no domain notes and no corpus.

Paths referenced by the schemas and commands, when a host provides them:

| Path | Referenced by | Holds |
|---|---|---|
| `../todoist-rules.md`, `../CLAUDE.md`, `../MASTER-PLAN.md`, `../*/CLAUDE.md` | `history_check.py` | Host instruction surfaces, scanned if present |

### Where the data lives

`profile/` is the **default** for the corpus, gitignored. Job files go to a temp directory **outside any repository** — the docs write it as `$JOBS`, and it resolves with `JOBS=$(python3 scripts/paths.py --output)`.

**A job file is scratch, never a record.** A writer reads one, applies it, and the change itself is the record. They are not kept: persisted in a tree they become a second, unschema'd copy of the corpus that no schema governs and no gate cleans, every `why` string quoting the rows, people and content it justified. `config.toml` (see `config.example.toml`) or `$PERSONAL_PROFILE_DIR` / `$PERSONAL_OUTPUT_DIR` redirect them — this installation points at the host's `_data/`. Resolve them with `python3 scripts/paths.py`, and in code with `from paths import HISTORY, PEOPLE, OUTPUT_DIR`. Never build a data path from `__file__`.

---

## Command Workflow

Standard order for each processed period:

1. `/extract` — Extract data from sources
2. `/fix-structure` — Check/fix JSON schema compliance and structural integrity
3. `/validate-data` — Check data quality (correctness, completeness, adherence, coverage)

Structure runs before validation, not after: referential integrity is repaired only in `/fix-structure` Check 2F, so validating first scores a file whose `people_involved` refs may resolve to nobody and whose `shared_events` may match no milestone `id`. Gate V12 catches that mechanically, but only at Phase 5 — after the sample has been drawn and scored.

Each command runs quality gates before completing. See `.claude/rules/quality-gates.md`.

**Available:** `/extract`, `/validate-data`, `/validate-instructions`, `/fix-structure`

---

## Source Files Reference

**See `docs/sources.md` for complete source definitions.**
**Source availability by era is corpus data: `eras.md` in the corpus directory (`python3 scripts/paths.py --corpus`), gitignored. See `corpus/README.md`.**

**No detail about a corpus — date, count, range, language, coverage note — may be written in a tracked file.** Settings go in `corpus.toml`, descriptions in `eras.md`.

---

## Live Sources (MCP)

MCP (Model Context Protocol) integrations provide live API access to Gmail and Google Calendar. They complement local databases — not replace them.

**Available MCPs:**

| MCP | Key Tools | Use For | Do NOT Use For |
|-----|-----------|---------|----------------|
| **Gmail** | search, read message/thread, create draft | Recent emails (post-export), spot-checking `source_text` quotes, finding specific emails (invoices, confirmations), drafting replies | Bulk extraction (use `emails.db`), counting/aggregation, date-range analysis |
| **Google Calendar** | list/get/create/update/delete events, find free time, RSVP | All calendar queries (replaces ICS export), schedule lookup, cross-referencing event dates, creating events | — (fully replaces ICS files) |

**Decision principle — "right source, right time":**
- **Historical bulk queries** → local SQLite (`emails.db`, `telegram.db`). SQL is token-efficient and instant.
- **Recent/live data** → MCP. Always current, no stale exports.
- **Write operations** (draft email, create/update event) → MCP only.
- **Cross-reference verification** → MCP when checking recent or live data; local DB for historical.

**Token efficiency:** SQL returns exactly the needed columns/rows. MCP returns full API objects with metadata. For analytical work (coverage ratios, milestone counts, frequency calculations), always prefer SQL on local DBs.

**Gmail MCP constraints:** No aggregation, no counting, no batch operations. Each message body requires a separate `read_message` call. Day-level date precision only. Max 500 results per search page. Not viable for processing hundreds of emails — use `emails.db` for that.

**Google Calendar MCP:** Full replacement for ICS files. Can query historical events going back years. Auto-expands recurring events (no RRULE parsing needed). Supports multiple/shared calendars via `calendarId` parameter.

---

## Profile Data Model

**Storage:** Split into 4 files by update frequency for efficient session access.

```
/profile/
  stable.json     Updated: quarterly      Loaded: deep work sessions
  active.json     Updated: every session  Loaded: always
  people.json     Updated: as needed      Access: search by name
  history.json    Updated: append-only    Access: query by date
```

### Cross-References (Linking Structure)

Entities link across files using IDs:

| From | To | Link Field | Example |
|------|----|------------|---------|
| `history.milestones[]` | `people.json` | `people_involved: []` | `[{"id": "p_0042", "name": "Ngozi Okonkwo"}]` |
| `people.*[]` | `history.milestones[]` | `shared_events: []` | `["2019-03-15_startup_launch"]` |

**ID Convention:** `people_involved` holds `{id, name}` refs keyed on `people[].id`, with the name a display copy. Milestone ids use `{date}_{event_slug}` format. See `docs/history-schema.md` and `docs/people-schema.md`.

### Schema Files

| File | Schema | Update | Access |
|------|--------|--------|--------|
| `docs/stable-schema.md` | `profile/stable.json` | Quarterly | Deep work sessions |
| `.claude/rules/active-schema.md` | `profile/active.json` | Every session | Always loaded |
| `docs/people-schema.md` | `profile/people.json` | As needed | Search by name |
| `docs/history-schema.md` | `profile/history.json` | Append-only | Query by date |

**Schema placement:** `active-schema` in `.claude/rules/` = auto-loaded every session.
All others in `docs/` = loaded on-demand by commands that need them.

**IMPORTANT: See `.claude/rules/json-reading.md` for mandatory jq-based reading approach. Never use Read tool on JSON files.**

---

## Extraction Quality Standards

**See `.claude/rules/extraction-standards.md` for complete extraction requirements.**
**See `.claude/rules/rating-scale.md` for scoring criteria.**
