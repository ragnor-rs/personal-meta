# People Schema

**Single source of truth for `profile/people.json` structure.**

## Overview

| Property | Value |
|----------|-------|
| File | `profile/people.json` |
| Update frequency | When relationships change |
| Access | Search by name (jq/grep), never load fully |

## Schema

```yaml
people:
  - id: ""                  # STABLE ID: opaque "p_0042" — unique across all entries. REQUIRED on every entry.
                            # Encodes NOTHING about the person, deliberately: a name changes, an identifier must not.
                            # Target of history.json people_involved[].
                            # Never reused, never renumbered — see "Person `id` Convention" below.
    name: ""                # Full name (required) — display value, not a join key
    dunbar_layer: ""        # ENUM: support_5|sympathy_15|affinity_50|active_150|acquaintances_500|recognized_1500|dormant
    name_variants: []       # Alternative names/aliases only (NO emails/phones/@handles here)
    context: ""             # How you know them / relationship type
    first_contact: flex_date # When relationship started (REQUIRED) - see Date Formats below
    last_contact: flex_date  # Most recent contact - see Date Formats below
    frequency: N            # Message count from primary source for last 12 months (REQUIRED). For dormant: peak 12-month count. Source: the primary message corpus for that person.

    # Identity fields - for cross-source linking (see Identity Precedence below)
    telegram_id: N          # PRIMARY Telegram user ID (integer) = telegram.db messages.from_user_id
    telegram_ids: []        # Additional Telegram accounts, if the person has more than one
    telegram: ""            # Telegram username (without @)
    emails: []              # Email addresses ["primary@x.com", "work@y.com"]
    phones: []              # Phone numbers ["+1234567890"]
    instagram: ""           # Instagram username (without @)
    facebook: ""            # Facebook display name
    vk: ""                  # VK id or username
    twitter: ""             # Twitter/X username (without @)

    birthday: ""            # Format: YYYY-MM-DD or --MM-DD (month-day only)
    location: ""            # Current city/country (e.g., "Porto, Portugal", "Kraków")
    notes: ""               # Relationship notes
    sources: []             # Array of source enums (see Sources Enum below)
    shared_events: []       # IDs of milestones involving this person

    # Dormant fields (see Dormant-Only Fields below)
    peak_layer: null        # Which layer were they in at peak? Kept when a dormant person becomes active again
    why_reconnect: null     # Reason to reconnect
    reconnection_status: null  # {remembered: bool, caught_up: bool, perceive_similarly: bool}
```

## Person `id` Convention

Format: `p_0001`, `p_0002`, … — a zero-padded sequence number assigned in file order. `scripts/migrate_person_ids.py` owns the format (`ID_FMT`) and assigns ids to any entry lacking one; it is idempotent.

**The id is opaque on purpose: it encodes nothing about the person.** A name is semantic, so it changes as you learn more — a placeholder acquires a real surname, a transliteration is fixed, someone marries. A name-derived id would then either misdescribe the person or have to move, and it may not move. Names also collide: a single first name is shared by dozens of entries.

- **Never reuse or renumber an existing id.** When a name is corrected, the id keeps its value and `name` changes
- The id is not an identity key. Matching and merging resolve by `telegram_id` / `emails` / `phones` first — see Identity Precedence below. The id is the *reference* handle, a different job
- Human readability is not the id's job. `milestones[].people_involved` carries a denormalised `name` alongside the id for that, and `scripts/rename_person.py` keeps it fresh

`history.json` `milestones[].people_involved` holds `{"id", "name"}` objects with the **id authoritative** and the name a display copy. See `docs/history-schema.md` → people_involved Convention for the reference rules, and read or build refs through `scripts/people_refs.py`.

## Dunbar Layer Enum

```
support_5 | sympathy_15 | affinity_50 | active_150 | acquaintances_500 | recognized_1500 | dormant
```

## Date Formats (flex_date)

Contact dates support flexible formats to accommodate varying precision of historical data:

| Format | Example | Use When |
|--------|---------|----------|
| Full ISO | `2019-03-15` | Exact date known |
| Year-month | `2019-03` | Month known, day unknown |
| Year only | `2019` | Only year known |
| Quarterly | `2008-Q1` | Quarter known from business context |
| Approximate | `~2000` | Estimated/uncertain year |
| Undatable | `unknown` | No datable first/last contact exists in any corpus — e.g. kin known off-record since birth. Sentinel string, never `null`: `first_contact` is REQUIRED and gate E3 fails on null or empty |

**`first_contact` is the first *direct* exchange, not the first co-presence.** A message addressed to or sent by the subject, a 1:1 chat, a reply — that is contact. Standing in a shared room is not: being in the same supergroup, or a co-recipient on someone else's multi-recipient email, dates the channel rather than the relationship. The distinction is load-bearing because group corpora reach years further back than direct ones, so the co-presence reading would silently move a large share of entries and make the field mean "earliest trace in any corpus", which is a different fact and already recoverable by query.

Where only co-presence exists, the entry still takes the earliest direct exchange it has; if it has none, use the co-presence date and say so in `context`, so the two readings stay distinguishable by reading the entry rather than by guessing.

**Validation rules:**
- `first_contact` MUST be ≤ `last_contact` when comparing by year
- Approximate dates (`~YYYY`) compare by the year value
- Quarterly dates (`YYYY-QN`) compare as: Q1=01, Q2=04, Q3=07, Q4=10
- `unknown` carries no year, so it is excluded from ordering comparisons rather than failing them

**`last_contact` carries two different facts under one field name.** For an entry whose `sources` include a message corpus (`telegram`, `emails`, `whatsapp`, …) it is an *observed* date — the last message that exists. For an entry sourced from `user-memory` it is a *recalled* date, which tracks when the person was written down at least as much as when contact actually stopped. The two are indistinguishable by reading the value; only `sources` separates them.

Any analysis that treats `last_contact` as a measure of when ties went dormant **must partition by source first**. Pooled, the recalled entries dominate whole years and manufacture spikes that look like life events and are extraction artifacts.

## Dunbar Layers

Based on Dunbar research with typical energy allocation (Li et al., 2025):

| Layer | Size | Contact Frequency | Energy Share |
|-------|------|-------------------|--------------|
| `support_5` | ~5 | Weekly | ~58% |
| `sympathy_15` | ~15 | Monthly | ~25% |
| `affinity_50` | ~50 | Bi-annual | ~16% |
| `active_150` | ~150 | Annual | - |
| `acquaintances_500` | ~500 | Occasional | - |
| `recognized_1500` | ~1500 | Rare | - |
| `dormant` | variable | No current contact | - |

## Layer Assignment Criteria

**These are guidance, not an invariant.** `dunbar_layer` is a judgement about the relationship, not a field derived from `frequency`. The table below is a starting floor that a human decision may override in either direction, and entries sitting outside it are common and usually deliberate. Nothing — no script, no gate — moves a person between layers automatically.

| Layer | Guideline |
|-------|-----------|
| `support_5` | frequency ≥52/year AND emotional depth in notes |
| `sympathy_15` | frequency ≥12/year AND meaningful exchanges |
| `affinity_50` | frequency ≥6/year |
| `active_150` | frequency ≥1/year |
| `acquaintances_500` | <1/year but recognized |
| `recognized_1500` | Single mention, no ongoing contact |
| `dormant` | Was in higher layer, now no contact; has reconnection potential |

**Note:** Frequency guidelines use 12-month message counts from primary source.

### Documented overrides

| Override | Why | What it looks like |
|----------|-----|--------------------|
| Volume alone never promotes | Message count is not a closeness signal. A heavy work or group chat inflates `frequency` without emotional depth, so a high count sitting in `acquaintances_500` or `recognized_1500` is a decision, not drift. `scripts/refresh_people.py` refreshes `frequency` and `last_contact` but deliberately never touches `dunbar_layer` | Entries sitting lower than their count suggests |
| Off-corpus contact keeps their layer | A person reachable only outside the message corpora can never be scored by any count. `frequency: 0` is then a fact about the corpus, not about the relationship, and the layer stands | An entry with no message-corpus key sitting in an inner layer at 0 |
| Score on the channel actually used | A contact may use only one channel, so a count from another understates them. Count every message corpus before calling an entry over-ranked | Entries whose volume elsewhere is many times their `frequency` |

## Context Field Conventions

Use prefixes for relationship types:
- `ROMANTIC:` — romantic relationships (girlfriends, unrequited, missed opportunities)
- `SEXUAL:` — sexual-only relationships (FWB, one-time)
- No prefix — professional, friendship, family, etc.

## Sources Enum

Valid values for the `sources` array (from `docs/sources.md`):

### Database Sources
| Value | Description |
|-------|-------------|
| `telegram` | telegram.db messages |
| `whatsapp` | whatsapp.db messages |
| `emails` | emails.db correspondence |
| `notes` | notes.db entries (Google Keep + Evernote + Obsidian — filter by `source` column) |
| `usenet` | usenet.db newsgroup posts |
| `social` | social.db rows (Twitter/Facebook/Instagram/VK — filter by `source` + `type` columns) |

### Timeline Sources
| Value | Description |
|-------|-------------|
| `timeline` | Timeline documents via Google Drive MCP (user-authored life history) |

### Per-Platform Social (legacy)
| Value | Description |
|-------|-------------|
| `instagram` | Legacy — data now in `social.db` with `source='instagram'`. Kept for historical entries. |
| `vk` | Legacy — data now in `social.db` with `source='vk'`. Kept for historical entries. |
| `facebook` | Legacy — data now in `social.db` with `source='facebook'`. Kept for historical entries. |
| `twitter` | Legacy — data now in `social.db` with `source='twitter'`. Kept for historical entries. |

**Rule:** For new extractions, use `social`. For milestone/person records extracted under the legacy scheme, the per-platform values remain valid (historical provenance).

### Other File Sources
| Value | Description |
|-------|-------------|
| `drive` | Drive-backed Docs/Sheets via Google Drive MCP |
| `calendar` | Google Calendar events via MCP (replaces former ICS export) |
| `contacts` | contacts.csv export (local) |
| `obsidian` | Legacy — Obsidian content now in `notes.db` with `source='obsidian'`. Prefer `notes` for new entries. |
| `session` | A dated self-authored record written on the day, and its transcript (local). Distinct from `notes` (notes.db), `drive` (Drive files) and `user-memory` (unsourced recollection): the record is contemporaneous, so a milestone drawn from one is MEDIUM on its own and HIGH when the chat or calendar layer corroborates it. |

### Special Sources
| Value | Description |
|-------|-------------|
| `user-memory` | Direct user recollection |
| `user-photos` | User photo evidence |
| `web-search` | Web search verification |

## Dormant-Only Fields

`peak_layer` is REQUIRED on every dormant entry and **stays on an entry that returns from dormant**: it records how close the relationship once was, which the new layer does not say. It is `null` on an entry that has never been dormant. The other two are **optional and dormant-only** — legal only on a dormant entry, never expected on all of them. When a person returns from dormant, move their content into `notes` and set both to `null`:

| Field | Purpose | Requirement |
|-------|---------|-------------|
| `peak_layer` | Which Dunbar layer they were in at relationship peak | Required on every dormant entry; kept after a return from dormant |
| `why_reconnect` | Reason this person is worth reconnecting with | Optional — see review rule below |
| `reconnection_status` | Tracks progress through reconnection protocol | Optional, and only alongside `why_reconnect` |

The last two travel together: an entry carries both or neither. They mark a curated batch of reconnection candidates, not two independently under-filled fields — a dormant entry that is not a candidate is complete without them. In particular, `peak_layer: recognized_1500` is defined by this schema as "single mention, no ongoing contact", so a null `why_reconnect` there is the correct value, not a gap.

**Review rule (flag, never populate).** A dormant entry whose `peak_layer` is `active_150` or higher and which has no `why_reconnect` is surfaced for the user to answer. Never fill it in automatically: the reason a person is worth reconnecting with is a judgement only the user can make, and inventing one collides with the "flag, don't guess" rule in `/fix-structure`. Below `active_150`, absence is not a defect and must not be reported as one.

### Reconnection Status Object

```yaml
reconnection_status:
  remembered: true|false      # Both parties recall shared history
  caught_up: true|false       # Time spent updating each other
  perceive_similarly: true|false  # Both see relationship the same way
```

## Cross-References

When a person is involved in a milestone:
1. Add a `{"id", "name"}` ref for the person to the milestone's `people_involved` array — build it with `scripts/people_refs.py` `make()`, never by hand
2. Add the **milestone `id`** to person's `shared_events` array — the id only, never a bare date. A single date routinely carries several milestones, so a date cannot say which event the person was part of
3. Both directions must be populated (bidirectional linking)

**The invariant is a property of the whole file, not of one session.** For every milestone `M` and every ref `R` in `M.people_involved`, the entry with id `R.id` has `M.id` in its `shared_events`; and for every entry `P` and every id `S` in `P.shared_events`, the milestone with id `S` carries a ref to `P` in `people_involved`. Both set differences are empty, in both directions. The two arrays therefore point at each other by id in both directions — `R.name` is display only and joins nothing.

**Repair is additive and idempotent.** Append the missing milestone id to the person's `shared_events` only if it is absent; append the missing ref to `people_involved` only if it is absent. Never remove an element to make the sets agree — a one-way edge means a link was half-written, not that a link is wrong. Re-running the repair on a clean file changes nothing.

**Reciprocity drifts in any session that writes a milestone, not just extraction.** Ordinary extract windows and hand-edited review sessions both leave asymmetric edges: forward-only (the milestone lists the person, the person has no back-ref) and backward-only (a `shared_events` id no milestone carries — typically an id that was renamed, which is exactly the failure the "never renumber an id" rule exists to prevent). Gates E17 and V12 check both directions at write time; see `.claude/rules/quality-gates.md`.

## Identity Precedence (authoritative)

**A person is identified by keys, not by name.** Whenever matching, merging, deduping,
or judging whether two entries are the same person, resolve in this order and stop at
the first hit:

| # | Key | Why it ranks here |
|---|-----|-------------------|
| 1 | `telegram_id` + `telegram_ids` | Deterministic. Equals `telegram.db messages.from_user_id`. **A person can hold several accounts**, so match against every id on the entry, never just the scalar — `telegram_id` is the primary and `telegram_ids` the alternates, the same primary/alternate shape as `name` / `name_variants`. `identity_check.py` indexes all of them for C1 and C3; C2 stays on the primary because a secondary account can legitimately post under a different display name. Likewise `emails` and `phones` are arrays for the same reason: one person, several addresses. |
| 2 | `emails` | Deterministic, case-folded. |
| 3 | `phones` | Deterministic on the **last 10 digits** (country-code- and format-agnostic: `+1 650 555-0142` ≡ `+0016505550142`). |
| 4 | exact `name` | Only after all keys miss. |
| 5 | `name_variants` | Only after exact name misses, **and only on a variant that is unique across the file**. |
| 6 | fuzzy name >0.8 | **Never auto-merge** — always surface for review. |

**Why keys beat names.** Names drift across transliterations (Sergey/Sergei,
Vasily/Vasiliy, Zhuravsky/Zhuravskiy), so name-matching silently *misses* real merges.
And distinct people share first names ("Mira Donnelly" vs "Mira Sobol"),
so name-fuzzy *falsely* merges. An id match is exact in both directions.

**Rank 5 resolves only on a unique variant.** A `name_variants` value claimed by more than one entry is not a resolution key: it falls through to rank 6 — surface for review, never auto-merge, never silently pick one. Bare nicknames (`glasha`, `leo`) are routinely claimed by several entries, and that is correct data: distinct people really do share a nickname, so a repeated variant is never itself a defect.

Every consumer therefore indexes variants as a **multimap and resolves only on a single claimant**: collect the owners of a token and return a match only when exactly one entry claims it — `scripts/calendar_filter.py` resolves name tokens this way, and `/extract` tier 5 further requires the variant to be multi-token, routing anything ambiguous to `candidates` for review. A tie-break of any kind would be a bug: there is no correct way to pick between two people who share a label, and the field is not what identity rests on.

**A variant equal to another entry's canonical `name` is a duplicate-person signal.** It means rank 4 and rank 5 point at conflicting entries — the file contradicting itself about who someone is. Surface it for review; never auto-merge, and never resolve it by picking the richer entry. Such a pair passes E11 (the two names are distinct strings) and C1-C5 (the second half usually carries no key to collide on), which is why `scripts/identity_check.py` has **C6** for exactly this shape. The stub half is often an auto-generated placeholder reading "Person referenced in milestone(s) but not actively tracked", minted by REF_DANGLING repair instead of resolving the name through `name_variants`. Merging a pair is a user-approved data operation: the split entries are the evidence, and a merge destroys it. The decision is the user's; applying it is `scripts/merge_person.py`, which unions list fields, widens `first_contact` and `last_contact` outward, keeps the surviving `id` fixed so no `shared_events` or `people_involved` ref is orphaned, and refuses the two merges that destroy a real distinction — entries with conflicting identity keys, and a merge leaving a `name_variants` token that a third entry claims. Never fold two entries by editing this file.

**`@handle` values do not belong in `name_variants`.** `name_variants` holds names and aliases only. A telegram handle goes in the `telegram` field (without the `@`), where it is an identity key at rank 1's side of the file rather than a fuzzy label. Move each `@handle` variant into `telegram` where the handle matches that person, and report the rest rather than guessing. A handle claimed by two entries at once is impossible for a real handle — that is a C6 review case, not a move.

**A key must belong to the named person.** A wrong-but-present `telegram_id` is worse
than a missing one: it silently corrupts every downstream match and every `frequency`
recompute, while passing all name-based duplicate checks. Verify with
`scripts/identity_check.py` — never by sampling.

```bash
python3 scripts/identity_check.py            # C1-C6 report over the whole file
python3 scripts/identity_check.py --strict   # exit 1 on any identity defect
```

**Canonical formats.** `phones` are E.164 — `+` then digits only, no spaces or
punctuation. `emails` are stripped and lowercase, one address per array element.
Keep them canonical with:

```bash
python3 scripts/normalize_contacts.py          # dry run + diff
python3 scripts/normalize_contacts.py --apply  # write
```

It strips the `+00` export artefact, rewrites the domestic trunk prefix per `corpus.toml`,
splits ` ::: `-merged values into separate elements, lowercases addresses, and
de-duplicates preserving first-seen order (so the primary value stays first). It is
lossless by construction: anything it cannot confidently normalize is left untouched
and reported for manual routing rather than guessed at — e.g. a doubled country code
(`+16505550142`) or a social handle stored in `emails`.

| Check | Defect |
|-------|--------|
| C1 | Cross-entry collision — one key claimed by two entries |
| C2 | `telegram_id` whose modal telegram `from_name` matches neither `name` nor any `name_variants` |
| C3 | Orphan `telegram_id` — zero messages in telegram.db |
| C5 | `dunbar_layer` implausible for the id's lifetime message volume |
| C6 | One person split across two entries, seen from the NAME index — (b) a `name_variant` equal to another entry's canonical `name`, (a) any other multi-token label claimed by ≥2 entries; both are defects. (c) a bare single-token label claimed by ≥2 entries ('саша' across three Alexanders) is ordinary and advisory only |
| C4 | Intra-entry duplicate email/phone (hygiene, not an identity defect) |

**C5 is the one that catches a contaminated entry.** If a wrong id was merged in by name,
the *other person's label* usually lands in `name_variants` too — so C2 passes. Volume
does not lie: an `affinity_50` entry whose id has one lifetime message is pointing at the
wrong person, and the id it should carry is the one with the real traffic.

## Validation Checks

- [ ] Every person has a unique `id` (opaque `p_0042`; never reused or renumbered)
- [ ] Every person has `dunbar_layer` from enum
- [ ] Every person has `first_contact` date
- [ ] Every person has `frequency` count (12-month message count; for dormant: peak 12-month)
- [ ] Every person has `sources` array with valid enum values
- [ ] `shared_events` populated when person appears in milestones, holding milestone **ids** (never bare dates)
- [ ] Bidirectional linking holds file-wide: 0 forward-only and 0 backward-only edges between `people_involved` and `shared_events`
- [ ] No duplicate people (same person in multiple entries) — check by identity key, not name
- [ ] No identity-key collisions across entries (`identity_check.py` C1 = 0)
- [ ] Every `telegram_id` belongs to the named person (`identity_check.py` C2/C3 = 0)
- [ ] No split identities from the name index (`identity_check.py` C6 duplicate_person / label_collision = 0)
- [ ] Names correctly disambiguated (Marlek ≠ Marlena, Emil Z. ≠ Emil A.)
- [ ] `emails` is array (not string), verified against emails.db
- [ ] `phones` is array (not string)
- [ ] `telegram_id` is integer (not string)
- [ ] `telegram` is string without @ prefix (if present)
- [ ] `name_variants` contains only names/aliases (no emails, phones, handles, or URLs) — an `@handle` belongs in `telegram`
- [ ] Dormant entries have `peak_layer` populated
- [ ] Dormant entries with `peak_layer` ≥ `active_150` and no `why_reconnect` are flagged for the user, never auto-filled
- [ ] Non-dormant entries have `why_reconnect` and `reconnection_status` as `null`; `peak_layer` is non-null only on one that returned from dormant

## Cross-Reference Sources

Use these sources to enrich people entries:
- **contacts.csv** — Match emails/phones, extract birthdays, organization info, notes

## Deprecated Fields (Do Not Use)

These fields have been normalized and should not appear in new data:
- `email` → use `emails: []` instead
- `phone` → use `phones: []` instead
- `facebook_name` → use `facebook` instead
- `history_count` → use `frequency` instead
- `source` → use `sources: []` instead (array of enums)
