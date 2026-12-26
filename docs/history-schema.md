# History Profile Schema

**Single source of truth for `profile/history.json` structure.**

## Overview

| Property | Value |
|----------|-------|
| File | `profile/history.json` |
| Update frequency | Append-only |
| Access | Query by date range, never load fully |

## Schema

```yaml
lifetime_periods: [{start, end, description}]

quarterly_context:          # Historical context stored per quarter (not per milestone)
  "2010-Q1": "Major national and world events..."
  "2010-Q2": "..."

milestones:
  - id: ""                # STABLE ID: "{date}_{event_slug}" — unique across all milestones.
                          # Target of people.json shared_events[]. Required on every milestone.
                          # Bare dates are NOT sufficient: a single date routinely carries several milestones.
    date: ""
    event: ""
    category: ""            # One of 11 values (see .claude/rules/categories.md)
    impact: ""
    source: ""              # PROVENANCE ONLY: one or more canonical tokens from docs/people-schema.md "## Sources Enum", joined by " + " when a milestone draws on several — e.g. "emails", "timeline + emails". Legacy per-platform tokens (instagram|vk|facebook|twitter|obsidian|meta-csv|old-archive) remain valid for historical entries predating the Apr 2026 migration. Free-text detail (row ids, file names, document titles, attendee counts) belongs in source_text, never here.
    source_text: ""         # MANDATORY: Verbatim quote from source (max 300 chars)
    verification_level: ""  # HIGH|MEDIUM|LOW|UNVERIFIED (see .claude/rules/extraction-standards.md)
    people_involved: []     # Person refs: [{"id": "p_0042", "name": "Ngozi Okonkwo"}] — id authoritative, name display-only
    # Note: `verified` field deprecated — use verification_level instead
    # HIGH = multi-source verified, MEDIUM = single source explicit, LOW = inferred

folded_milestones:      # Entries removed from milestones[] by a grain repair, kept verbatim
  - folded_into: ""     # id of the milestone that now carries this change. "" when the entry
                        # was not a life event at all (ledger row, repo self-reference) and has
                        # no parent — the record of the removal is the point, not a redirect
    folded_reason: ledger|session_turn|repo_self_reference|fragment_of_change|execution_under_engagement
    date: ""            # every remaining field is the milestone exactly as it stood
    event: ""
    category: ""
    impact: ""
    source: ""
    source_text: ""
    verification_level: ""
    people_involved: []



```

## Field Notes

### Milestones
- `id` is MANDATORY and must be unique across the whole `milestones` array
- Category must be one of 11 values from `.claude/rules/categories.md`
- `source_text` is MANDATORY — verbatim quote max 300 chars
- `verification_level` follows `.claude/rules/extraction-standards.md`

### Folded Milestones

A grain repair removes entries from `milestones[]` when several of them describe one change, or when an entry is not a life event at all. Every removed entry is **moved here verbatim**, never deleted.

- **Move, not trim.** The array shrinks, the record does not. `milestones[]` is what every count, ratio and gate reads, so folding is what makes those numbers honest; `folded_milestones[]` is what makes the fold reversible
- **Why a separate array rather than a merge into the parent.** `source_text` is capped at 300 chars, so eleven folded entries cannot have their quotes carried by one parent. A fold that promises preservation and silently drops ten quotes is data loss wearing the word "merge"
- **`folded_into` may be empty.** A ledger row or a repo-self-reference entry has no parent to redirect to; it was never a change. The entry is still kept, because "this was written and then judged not to be a milestone" is itself worth being able to audit
- **`execution_under_engagement`** is the reason for work performed inside an arrangement that already has a milestone of its own — hours billed, a sprint task, a reply in a negotiation. `.claude/rules/extraction-standards.md` → Milestone Unit lists that shape under Skip, so an entry carrying it failed the change test rather than merely being too fine. It is distinct from `fragment_of_change`, which marks a real change written in pieces
- **The parent carries the narrative.** Fold the folded entries' substance into the parent's `impact`, which has no cap, and keep the single most decisive quote in the parent's `source_text`
- **`people_involved` refs survive the move**, so a person's `shared_events` may point at a folded id. Repoint it at the parent when `folded_into` is set; leave it when the fold had no parent. Never delete the back-reference to make E17 green — the gate resolves `shared_events` against `milestones[]` **and** `folded_milestones[]`, because a folded entry is still in the file and the person's link to it is still true. Folded ids are exempt from the reciprocity half of E17: nothing can point forward from a milestone that is no longer live
- Entries here are outside the scope of every E gate: they are not milestones

### Milestone `id` Convention
Format: `{date}_{event_slug}` — e.g. `2026-04-21_harbour_walk_with_marek`.

- `date` is the milestone's own `date` value verbatim, including imprecise forms
  (`2017`, `~2014`, `2001-Q3`); `~` is dropped from the id (`2014_annual_budget_review`)
- `event_slug` is derived from the first meaningful words of `event`: lowercased,
  transliterated to ASCII, non-alphanumerics collapsed to `_`
- Collisions get a numeric suffix (`_2`, `_3`) so ids stay unique
- **Never reuse or renumber an existing id** — `shared_events` points at it. If an
  event is corrected, keep the id and change the other fields
- If a milestone's `date` is corrected, the id keeps its original date prefix.
  The id is an identifier, not a date field; rewriting it silently breaks back-refs

**Why ids and not bare dates:** a large share of dates carry more than one milestone, some of them dozens. A bare-date `shared_events` value cannot say *which* event on that date the person was part of.

### Milestone `source` Convention

`source` is provenance, not description: one or more of the 21 canonical tokens defined in `docs/people-schema.md` `## Sources Enum`, joined by ` + ` when a milestone draws on more than one, and nothing else.

- Legal: `emails`, `telegram`, `timeline`, `timeline + emails`, `calendar + whatsapp`
- Illegal: `emails.db`, `Google Calendar`, `Timeline.txt`, `session`
- Everything the illegal forms carry — row ids, file names, document titles, attendee counts — goes in `source_text`, which already takes a trailing source reference: `"Welcome to the team!" (emails.db:rowid=12345)`
- Tokens are lowercase and compared exactly; the separator is exactly space-plus-space

**Normalising a non-conforming value is a reviewed operation, never a silent rewrite.** Those strings carry information — which export, which timeline document, which row — that a blind rewrite would discard. Any mapping run therefore:

- **Preserves the original string before replacing it.** Append it to `source_text` when the result stays inside the 300-char cap, and to `impact` when it does not. Growing the over-cap set to repair a `source` value trades an E19 defect for an E1 one, and E1 forbids shortening a verbatim quote to undo that
- **Classifies the whole `source` string, never a separator-split fragment.** A compound value embeds parenthesised prose and row-id lists, so splitting first shreds them into tokens (`4367`, `19:47:52`) that match nothing and inflate the count of what looks unmappable
- **Reports what it cannot map instead of guessing.** A value citing no corpus at all — `calculated`, `inferred from school records`, `implied from context` — has no canonical token, so it stays as it stands and is listed in the report. `verification_level` is the field that already records a claim as a derivation
- **Is approved by the user before it writes**

`/fix-structure` Phase 4 → Source Enum Remap carries the procedure and the signature table. This paragraph is the rule that procedure implements.

### people_involved Convention

A ref is an object, and the **id is the reference**:

```json
"people_involved": [{"id": "p_0042", "name": "Ngozi Okonkwo"}]
```

- `id` MUST be an existing `people[].id` from `people.json` (`docs/people-schema.md` → Person `id` Convention). It is what every join, gate and repair resolves on
- `name` is a **denormalised display copy**, carried because `history.json` is read directly by a human and a bare `p_0042` would destroy that. It joins nothing. It MUST equal that person's current `people[].name`; when it drifts, the id still resolves but the file reads wrong, and gate E17 counts it as a stale display name
- **Never hand-edit one side.** `scripts/rename_person.py` changes `people[].name` and refreshes every ref's display copy in the same run
- **Read both shapes, write only this one.** Pre-migration refs are bare name strings; every reader still accepts them, and nothing new is written that way
- Read and build refs through `scripts/people_refs.py` — `ref_id`, `ref_name`, `resolve`, `index`, `make`. That module is the single owner of the shape, for the same reason the category and source enums have single owners. A raw ref value is not a name and is not hashable; treating it as one raises `TypeError: unhashable type: 'dict'`
- Extraction agents return bare names; `/extract` Step 4.6 resolves them against `people.json` and attaches the ids centrally. An agent cannot know an id, and for a genuinely new person the entry does not exist until Step 3.4 writes it

### Quarterly Context
- Store historical context per quarter, not per milestone
- Include major world/local events affecting the period
- WebSearch in an entity's own language

