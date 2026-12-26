---
name: extract
description: Extract profile data from the source corpora for one period — milestones, people, quarterly context — and write it to the profile files. Covers a year or a single quarter.
argument-hint: "[YYYY | YYYY-QN]"
disable-model-invocation: true
---

# Extract Profile Data

Extract data from sources for a given period (quarterly processing).

**Pipeline:** Agents extract raw data → People pipeline (dedup) → Milestones pipeline (dedup) → Other data → Write → Quality gates

**Shared Rules:** Read these before starting:
- `docs/sources.md` — Complete source list
- `eras.md` in the corpus directory — Source availability by era
- `.claude/rules/categories.md` — 11 milestone categories
- `.claude/rules/extraction-standards.md` — Ratios, verification levels
- `docs/people-schema.md` — People field requirements
- `docs/history-schema.md` — Milestone field requirements, milestone `id` convention
- `.claude/rules/quality-gates.md` — Quality gate scripts (E1-E24)

---

## Step 1: Determine Scope

Parse `$ARGUMENTS` to determine what to process:

| Input | Behavior |
|-------|----------|
| *(empty)* | Read `profile/active.json` → use `initialization.next_chunk` to determine next period |
| `YYYY` | Process all 4 quarters of that year |
| `YYYY-QN` | Process only that specific quarter |

Read `profile/active.json` for `initialization.last_completed` and `initialization.next_chunk`.

**Coverage gaps:** check the era table in `eras.md` in the corpus directory (`python3 scripts/paths.py --corpus`) for sources missing in this period, and follow its fallback list.

Report to user: "Extracting: [year/quarter]. Sources available: [list per eras.md]."

---

## Step 2: Launch Agents

Launch 4 parallel Task agents (one per quarter) in a SINGLE message. For single-quarter runs, launch 1 agent.

```
Task(subagent_type="general-purpose", description="Process YYYY-Q1", prompt=AGENT_PROMPT)
Task(subagent_type="general-purpose", description="Process YYYY-Q2", prompt=AGENT_PROMPT)
Task(subagent_type="general-purpose", description="Process YYYY-Q3", prompt=AGENT_PROMPT)
Task(subagent_type="general-purpose", description="Process YYYY-Q4", prompt=AGENT_PROMPT)
```

**CRITICAL:** All 4 Task calls must be in a SINGLE message to run in parallel.

**Source Availability:** Check `eras.md` in the corpus directory (`python3 scripts/paths.py --corpus`) — not all sources exist for all years.

Wait for all 4 agents using TaskOutput. If an agent takes >10 minutes, check progress. If an agent fails, retry up to 2 times; if it fails 3x, log quarter as `skipped_items` and continue.

### Agent Prompt Template

Each agent receives this prompt (with YEAR and QUARTER substituted):

```
You are extracting data for quarter {QUARTER} of {YEAR} ({START_DATE} to {END_DATE}).

**Return structured JSON only. DO NOT write to profile files.**

## Quarter Boundary Rule

Only include events where the PRIMARY date falls within your quarter ({START_DATE} to {END_DATE}).
If an event spans the boundary (e.g., a trip starting March 30 ending April 2), the agent whose quarter contains the start date owns it.

## Data Sources to Query

**Databases** (use Bash with sqlite3):
- sources/telegram.db: SELECT m.date, m.from_user_id, m.from_name, c.name AS chat_name, m.text FROM messages m JOIN chats c ON m.chat_id = c.id WHERE m.date >= '{START_DATE}' AND m.date < '{END_DATE}' ORDER BY m.date;
  `from_user_id` is the telegram_id the People Requirements section below makes MANDATORY. It is non-null on essentially every window sender, so selecting it here means you never have to look it up again.
- sources/whatsapp.db: SELECT m.date, m.from_user_id, m.from_name, c.name AS chat_name, m.text FROM messages m JOIN chats c ON m.chat_id = c.id WHERE m.date >= '{START_DATE}' AND m.date < '{END_DATE}' ORDER BY m.date;
- sources/emails.db: SELECT date_parsed, sender, recipient, subject, body FROM emails WHERE date_parsed >= '{START_DATE}' AND date_parsed < '{END_DATE}';
- sources/notes.db (Google Keep + Evernote + Obsidian — filter by `source` column): SELECT source, title, content, category, created_date FROM notes WHERE (created_date >= '{START_DATE}' AND created_date < '{END_DATE}') OR (modified_date >= '{START_DATE}' AND modified_date < '{END_DATE}');
- sources/social.db (Twitter, Facebook, Instagram, VK — posts, comments, DMs): SELECT source, type, created_date, sender, is_from_self, content, context, thread_id FROM posts WHERE created_date >= '{START_DATE}' AND created_date < '{END_DATE}' ORDER BY created_date;
- sources/usenet.db (if present): SELECT date_parsed, from_name, from_email, subject, body FROM messages WHERE date_parsed >= '{START_DATE}' AND date_parsed < '{END_DATE}' ORDER BY date_parsed;
  Filter on `date_parsed` (ISO), never on `date` — that column holds RFC-2822 strings ('Wed, 1 Jan 2020 12:00:00 +0000 (UTC)') and any ISO range predicate over it is unsatisfiable, returning zero rows for every quarter. `from_email` is a free identity key for people matching.

**social.db query notes:**
- Filter `source` column: `twitter` | `facebook` | `instagram` | `vk`
- Filter `type` column: `post` | `reply` | `comment` | `dm`
- `is_from_self=1` = user's own content; `is_from_self=0` = other party; twitter DMs have NULL (sender is numeric ID)
- `thread_id` groups DMs into conversations — use for per-person DM extraction
- `context` holds thread titles (FB/IG/VK) and FB post titles ("Ngozi shared a link."); useful for filtering link-shares vs real posts
- Availability by era: see the era table in the corpus directory

**Drive-backed sources** (use Google Drive MCP). **File IDs are corpus data and are not listed here** — the registry is `sources-inventory.md` in the configured data directory (`python3 scripts/paths.py --profile`). Read it at the start of a run; an ID hard-coded into a command becomes a dangling pointer the moment a document is replaced, and belongs to one installation only. The registry says what each document is and how to read it.

**Usage:** Prefer `read_file_content(fileId)` for summaries and milestone extraction. For large Sheets, the markdown output may exceed token budget — filter relevant rows/sections in memory, or use `download_file_content(fileId, exportMimeType="text/csv")` and parse locally.

**Other files** (local):
- **Google Calendar (via MCP):** `gcal_list_events` with `timeMin`/`timeMax` for the quarter, `timeZone: <the user's own>`, `maxResults: 250`. Quarterly result sets usually exceed the tool-result token limit, so the MCP wrapper auto-saves the full payload to a file and returns the path. **Do NOT try to read the full JSON in context** — pipe it through the filter script instead.
  - **Filter script:** `python3 _meta/scripts/calendar_filter.py --events <saved_file> --people "$(python3 scripts/paths.py --profile)/people.json" --min-tier A > /tmp/cal_q.json`
    - Applies noise exclusion (routines, birthdays, numeric trackers, recurring 2–4 letter acronyms, domain slots, study blocks)
    - Scores events: `+2` location, `+2` known-person match (people.json cross-ref with case stemming), `+2` travel prefix, `+1` non-recurring, `+1` all-day, `-2` errands, `-3` study blocks
    - Infers category: `travel | family | relationship | health | finances | recreation | career | personal`
    - Populates `people_involved` from matched people.json tokens
    - Emits `source: "calendar"`, `verification_level: "MEDIUM"`, `source_text: "\"Title\" (Google Calendar: YYYY-MM-DD \"Title\")"` — note the `source` field uses the canonical enum value `calendar`; the verbose name lives only inside `source_text` for human readability
  - **Tier gating:** Tier A (score ≥3) → auto-include. Tier B (1–2) → include only if corroborated by email/telegram within ±1 day; bump verification to HIGH on match. Tier C (<1) → skip.
  - **Stats first:** run `python3 _meta/scripts/calendar_filter.py --events <file> --people "$(python3 scripts/paths.py --profile)/people.json" --stats` to see `input / excluded / A / B / C` counts before committing to the full include.
  - **Category spot-check:** the inferrer uses heuristics. Verify `family` and `travel` categories for misclassifications (e.g., "Glafira Linz in Berlin" should be `relationship`+`travel` context, not `family`).
  - **Dedup:** the Step 4 milestones pipeline matches new calendar candidates against existing `history.json` entries by date ±3 days + similarity >0.6. Cross-source matches (calendar + email/telegram within ±1 day) upgrade verification to HIGH.
- Gmail MCP (supplementary for recent periods): use gmail_search_messages for targeted lookups when emails.db may be stale. NOT for bulk extraction — use emails.db SQL for that.

**NOTE:** Not all sources exist for all eras. See `eras.md` in the corpus directory.

**GAP FALLBACK** (periods the era table marks `GAP`):
1. Email subject lines as event indicators (congratulations, new job, moving, trip, etc.)
2. Goals documents in the Drive registry, if any
3. Telegram high-activity days (50+ messages may indicate significant events)
4. social.db: query as another signal for event/relationship inference.
5. Google Calendar MCP: gcal_list_events with timeMin/timeMax for the quarter (prefer events with location/invitees)
6. Lower evidence threshold: accept single-source milestones with verification_level: LOW or UNVERIFIED

**Cross-reference sources** (check for all quarters):
- Any people/relationship documents in the Drive registry
- `sources/contacts.csv` — Google Contacts (emails, phones, birthdays) — **local**

## WebSearch Requirements

**CRITICAL:** WebSearch every unknown entity before including:
1. Non-English entities → search in their own language FIRST
2. Try product/company domains directly
3. Document: "VERIFIED: [source]" or "NOT FOUND (searched EN + source language)"

## Historical Context

WebSearch for major events in the subject's country/world during {YEAR}-{QUARTER}:
- Political events, economic conditions, tech industry news, cultural moments

## Extraction Focus

See .claude/rules/extraction-standards.md for the Extraction Focus table.

## Milestone Unit (MANDATORY — read before writing a single milestone)

`.claude/rules/extraction-standards.md` → Milestone Unit is the authoritative statement; this is the working form.

**One milestone is one change** — a decision taken, an event that happened, a state that shifted. The unit is the change, never the artifact evidencing it, and never the work done inside an arrangement that already has a milestone.

Two tests, in order:

1. **Change test — name what is different afterwards.** If the sentence has to name an activity instead of a difference ("billed 5h", "replied about X", "sent the invoice", "no hours logged that day"), it is execution inside something already recorded.
2. **Recall test — worth knowing a year later, without the surrounding thread.** A step that only makes sense as part of a chain belongs *inside* that chain's milestone as `impact` or `source_text`, not beside it as a peer.

**The band is two-sided.** Both failures are real and only one looks like laziness:

| Failure | Shape | Rule |
|---------|-------|------|
| Too fine | Several entries for one change on one day — each turn of one conversation, each message in a negotiation, each invitation to one gathering, each leg of one booking | One change, one milestone. Fold the thread in and quote the decisive line |
| Too coarse | One entry standing for weeks — a whole trip, a whole job, a whole illness | An episode longer than about a week gets its start, its turning points and its end |

**Three shapes that are never milestones**, whatever their grain:

- **Ledger rows and their absence** — a charge, a booking, a calendar block, "no hours logged". These prove money moved or a slot was held, never that an event happened.
- **Turns inside one session or one conversation** — one meeting is one milestone pointing at its write-up, not fifteen entries for fifteen things said in it.
- **Repo self-reference** — "a rules file gained a section", "three claims from the last batch failed at source". The system recording its own maintenance is not a life event.

Gate E21 measures this mechanically after the fact, per month, against the era's own median grain. A window that fails it does not ship.

## Extraction Requirements (MANDATORY)

**Source Text:** Every milestone MUST have `source_text`: verbatim quote (max 300 chars) with source reference.
Format: `"Quote text here." (emails.db:rowid=123)` or `"Quote." (Timeline: dated row)` or `"Event summary" (Google Calendar: 2022-03-15 "Concert at Rivergate Hall")` or `"Goal description" (Goals sheet: row 12)`

**Verification Level — strict rules:**
- **HIGH**: 2+ independent sources confirm the fact, OR direct timestamped quote from DB
- **MEDIUM**: Single source, explicit clear evidence (e.g., email with date and content)
- **LOW**: Single source, inferred from context (e.g., activity pattern)
- **UNVERIFIED**: User-authored timeline-only claims (Timeline documents on Drive), no database confirmation. Does NOT apply to other Drive sources — documents the registry marks authoritative for their domain should be MEDIUM or HIGH.
Do NOT assign HIGH to single-source milestones. Do NOT assign MEDIUM to inferred milestones.

**Valid categories (exactly 11):** career, relationship, family, health, education, finances, relocation, travel, recreation, personal, context. Use ONLY these values.

**Source enum (CRITICAL — use canonical short form, not file/MCP names):**
- For `people[].sources` (array) and `milestones[].source` (string), use these canonical values, NOT the verbose file/MCP names:

| Use this | NOT this |
|----------|----------|
| `emails` | `emails.db` |
| `telegram` | `telegram.db` |
| `whatsapp` | `whatsapp.db` |
| `social` | `social.db`, `twitter`, `facebook`, `instagram`, `vk` (per-platform values are legacy-only) |
| `notes` | `notes.db`, `obsidian` (legacy) |
| `usenet` | `usenet.db` |
| `calendar` | `Google Calendar`, `gcal` |
| `drive` | `Google Drive`, `Drive`, file names |
| `timeline` | `Timeline Doc`, `Timeline.txt` |
| `contacts` | `contacts.csv` |

The full list is in `docs/people-schema.md` → Sources Enum. The `milestones[].source` can be a compound string when multiple sources confirm (e.g., `"emails + telegram"`), but each part must use the canonical short form. Verbose values (`"emails.db"`, `"Google Calendar"`) cause `/fix-structure` remap on every run.

**Name Disambiguation:** Verify similar names against email addresses (Marlek ≠ Marlena, Emil Z. ≠ Emil A.)

## People Requirements (CRITICAL for dedup)

The main session matches your people against existing people.json using DETERMINISTIC
IDENTITY KEYS FIRST (`telegram_id` → `emails` → `phones`), then falls back to name/variant.
This ordering only works if you actually POPULATE the id keys. Names drift across
transliterations (Sergey/Sergei, Vasily/Vasiliy, Zhuravsky/Zhuravskiy) and collide across
different people who share a first name — so a missing `telegram_id` is the #1 cause of both
missed merges and false merges. Provide as much identifying data as possible for each person:
- `name`: full name as it appears most frequently in sources
- `name_variants`: ALL name variants found (Cyrillic, nicknames, shortened forms, transliterations)
- **`telegram_id`: ALWAYS extract when the person appears in telegram.db — do not leave null.**
  **Take `from_user_id` straight from the bulk result rows.** The telegram query in "Data Sources to Query" already selects it, it is non-null on essentially every window sender, and it is correct by construction — the id came from the person's own message. No extra query is needed for anyone who appears in your window, in a 1:1 chat or a group.
  Fallback, for disambiguation only (e.g. you have a display name from another source and no row of your own):
  `SELECT from_user_id, COUNT(*) c FROM messages m JOIN chats c ON m.chat_id=c.id
   WHERE c.name='<Contact Name>' AND c.type='personal_chat'
   AND m.from_user_id != (SELECT id FROM users WHERE is_self=1)
   AND from_user_id IS NOT NULL GROUP BY from_user_id ORDER BY c DESC LIMIT 1;`
  **Exclude yourself by id, never by display name.** A name literal here is one installation's value, so in every other installation it matches nothing, the exclusion silently becomes a no-op, and the owner is usually the top sender in their own DM — so `LIMIT 1` then returns the owner's own id and attaches it to the contact. `users.is_self` is set by the import and is the only self marker that travels.
  **Warning:** this fallback can return the WRONG id. Personal_chat names are duplicated in the DB, and some personal chats carry more than one distinct non-self `from_user_id`, so the `ORDER BY c DESC LIMIT 1` tiebreak will happily attach another person's id to a correctly-named entry — the C2 identity defect `scripts/identity_check.py` exists to catch. Prefer the bulk-row id; if you must use the fallback, inspect the full GROUP BY output rather than the top row.
- `emails`: email addresses found in sources (second-strongest key)
- `phones`: phone numbers found in sources (contact vCards in telegram.db, email signatures)
- `frequency`: message count for this quarter from telegram.db/emails.db
- `first_contact`: earliest interaction date found in this quarter
- `shared_events`: milestone IDs (`{date}_{event_slug}`) this person is involved in — never bare dates (a single date routinely carries several milestones), see `docs/history-schema.md`. Ids are assigned centrally at Step 4.6, after cross-agent dedup, so leave this array empty unless you are echoing an id that already exists in history.json; the main session populates it.

Missing `telegram_id`/`emails`/`phones` when available in sources = dedup failure risk
(both directions: the same person split into two entries, OR two people wrongly merged).

## Self-Review Before Returning

□ Every milestone has `source_text` with verbatim quote
□ Every milestone has `verification_level` correctly assigned (HIGH only if 2+ sources)
□ Every milestone has `category` from the 11 valid values
□ Every milestone names a difference, not an activity — no ledger rows, no session turns, no repo self-reference (Milestone Unit, change test)
□ No two milestones describe steps of one change — one gathering organised is one milestone, not one per invitation (Milestone Unit, recall test)
□ No day carries more entries than the window's busiest genuine day warrants — count your own milestones per date before returning
□ Every milestone `source` and every people `sources[]` entry uses the canonical enum (e.g., `emails`, `calendar`, `social` — not `emails.db`, `Google Calendar`, `social.db`)
□ Every person has `first_contact` and `frequency`
□ Every person has `telegram_id` and `emails` if available in sources
□ Non-English entities searched in their own language

Set `"self_review_passed": true` only if ALL checks pass. List issues in `self_review_issues`.

## Return Format

{
  "quarter": "{YEAR}-Q{N}",
  "date_range": {"start": "{START_DATE}", "end": "{END_DATE}"},

  "people": [
    {
      "name": "",
      "name_variants": [],
      "telegram_id": null,
      "emails": [],
      "phones": [],
      "context": "",
      "first_contact": "date",
      "last_contact": "date",
      "frequency": 0,
      "notes": "",
      "sources": [],
      "shared_events": []
    }
  ],

  "milestones": [
    {
      "id": "",                  // leave empty — assigned centrally at Step 4.6 per docs/history-schema.md -> Milestone `id` Convention
      "date": "",
      "event": "",
      "category": "",
      "impact": "",
      "source": "",
      "source_text": "",
      "verification_level": "",
      "people_involved": [       // {name + whatever identity key the cited row carried}; p_ ids attached at Step 4.6
        {"name": "Nikita Barsov", "telegram_id": 118273645},
        {"name": "Lena Moreau", "email": "lena.moreau@example.net"},
        {"name": "Someone With No Key"}
      ]
    }
  ],
```

**Agents return a name PLUS every identity key the source row carried; Step 4.6 converts those to `{"id", "name"}` refs.** The stored shape is `[{"id": "p_0042", "name": "Ngozi Okonkwo"}]` with the **id authoritative** and the name a display copy (`docs/people-schema.md` → Person `id` Convention). An agent cannot supply the `p_` id — it does not know which people.json entry a name resolves to, and for a genuinely new person the entry does not exist until Step 3.4 writes it. Do not hand-write `p_` ids into agent output.

**But it can supply the key, and it must.** A milestone extracted from `telegram.db` quotes a row carrying `from_user_id`; an email quotes a row carrying `sender`. Returning only the display name throws the authoritative key away immediately before the one step that needs it, and Step 4.6 is then forced to resolve on the weakest signal in the corpus. Pass through whatever the cited row held — `telegram_id`, `email`, `phone` — and omit the field when there genuinely is none.

Names resolve wrongly in a way ids cannot, and the failure is silent. When one person's `from_name` is another person's `name_variants` entry, a name-only resolution attributes the first person's milestone to the second and writes a chat id into the wrong record. Owner-count guards do not catch this: the great majority of single-token variants are claimed by exactly one entry, so "resolve when only one entry claims it" fires on all of them. The defect is not ambiguity between two recorded people — it is a label belonging to someone not recorded under it.

**`people_involved` is who the event happened WITH, never who it was TOLD TO.**

A milestone extracted from chat has two casts and they are trivially swapped, because only one of them is visible in the log. The people in the chat are the audience. The people in the event are usually named inside the quote, and may have no `people.json` entry at all.

The specimen:

```
event           "Ran into Zhuravsky in the canteen with Glasha."
source_text     "В столовой сегодня журавский, причём с Глашей"
                (telegram.db:chat=Friday regulars)
people_involved [Tomas Vrba]        <- WRONG: a member of the chat it was posted to
```

Zhuravsky and Glasha were in the canteen. Tom was on the receiving end of the story. Zhuravsky had no entry, so the person the milestone is *about* went unrecorded while a bystander was written in.

Rules:
- A chat's membership is never evidence of attendance. Neither is a group name.
- Report verbs — «прикиньте», «рассказал», "told them", "posted" — mark the audience. Anything after them is narration, not participation.
- If the event names someone with no `people.json` entry, that is a NEW PERSON to return in `people[]`, not a reason to reach for whoever is in the chat.
- If you cannot identify who was present, return `[]`. An empty array is correct and costs nothing; a wrong name propagates into `shared_events` and into every later count.
- **Carry the identity key, never just the label.** When a participant is a sender on the row you cited, return their `from_user_id` as `telegram_id` on the ref — it is already in your bulk result rows and it is correct by construction. Same for an `email` off a mail header. A display name alone forces the merge step onto name matching, and a nickname can belong to one person while sitting in another person's `name_variants`, which moves a milestone and a chat id onto someone who was not in the conversation. One extra field on the ref removes that whole class.
- A participant you know only by a name said *inside* the text has no key, and that is fine — return the name alone. The rule is to pass through the key when you have it, not to invent one.

`python3 scripts/participant_audit.py` reports the inversion after the fact — milestones where nobody listed is named anywhere in the text while somebody else is.

```json
  "quarterly_context": "Historical context paragraph...",

  "insights": {
    "traits_observed": [],
    "beliefs_expressed": [],
    "patterns_noticed": [],
    "values_demonstrated": []
  },

  "goals": [
    {"description": "", "tier": "A|B|C", "power": 0,
     "status": "pending|in_progress|completed|parked", "source": ""}
  ],

  "issues": [
    {"category": "", "description": "", "severity": 0, "causes": [],
     "status": "pending|in_progress",
     "therapeutic_approach": "CBT|Schema|IFS|ACT|DBT|ERP|null", "source": ""}
  ],

  "flagged_items": [
    {"type": "name_conflict|date_conflict|ambiguous|needs_clarification",
     "description": "", "options": ["A", "B"], "source_refs": []}
  ],

  "statistics": {
    "emails_processed": 0,
    "messages_processed": 0,
    "notes_processed": 0,
    "websearches_performed": 0,
    "entities_verified": 0,
    "entities_not_found": 0
  },

  "extraction_metadata": {
    "self_review_passed": true,
    "self_review_issues": [],
    "milestones_returned": 0
  }
}
```

`milestones_returned` is the length of the agent's own `milestones[]` array. Gate E7 compares the sum of these against what actually lands in `history.json`, so an agent that omits it makes E7 unrunnable.

### Step 2.1: Persist agent metadata

As each agent returns, write its block to `$JOBS/extract_<scope>_q<N>.json` — `<scope>` is the run scope (`2019` or `2026-Q3`), `<N>` the quarter number. E7 reads these files and has no other source for the agent totals; without them it FAILs rather than guessing.

```python
# smoke: skip (writes $JOBS/, needs live agent results)
import json, pathlib
scope, quarter, result = "2026-Q3", 3, {}   # result = the agent's returned JSON
out = pathlib.Path(None   # temp dir; never inside a repository); out.mkdir(parents=True, exist_ok=True)
meta = dict(result.get("extraction_metadata", {}))
meta.setdefault("milestones_returned", len(result.get("milestones", [])))
(out / f"extract_{scope}_q{quarter}.json").write_text(
    json.dumps({"extraction_metadata": meta}, ensure_ascii=False, indent=2) + "\n")
```

These files are also what gate E14 reads for `self_review_passed`. Stale files from a previous run of the same scope must be removed before the new run, or E7 will sum counts from both.

---

## Step 3: People Pipeline

Process all agents' people data through a dedup pipeline before writing to people.json.

### 3.1 Cross-Agent Dedup

Combine all agents' `people[]` into a single list. Group on the **identity-precedence key ladder** — the same ordering Step 3.2 enforces — and fall back to name only when a record carries no key at all:

1. any shared Telegram id — `telegram_id` or any entry in `telegram_ids`, which is where a second account for the same person lives
2. any shared `emails` entry (case-insensitive)
3. any shared `phones` entry, normalised to the last 10 digits (country-code-agnostic)
4. case-insensitive exact `name` — **only** when the record has none of the above

Grouping by name alone inverts the precedence rule and is the one case the rest of the pipeline cannot repair: two agent records carrying the same `telegram_id` under drifted spellings ("Dorin Vlaicu" / "Дорин Влайку", one id) survive the group step unmerged, miss every index in 3.2 because neither name is in people.json, and the fuzzy step only compares NEW against EXISTING — never NEW against NEW. Both land in `new` and Step 3.4 writes two entries for one telegram user, caught only by E15/C1 after the file is already on disk.

Merge rules within a group:
- Keep earliest `first_contact`
- Keep latest `last_contact`
- Union `name_variants` across every merged record (plus each record's own `name` when the spellings differ) — this is how the drift is preserved rather than discarded
- Union `shared_events`
- Union `sources`
- Sum `frequency` — but treat it as a **per-window figure only**. It is not the schema's trailing-12-month count and Step 3.4 overwrites it; without that caveat the summed number reads like a real frequency and is misleading.

### 3.2 Match Against Existing people.json

Run this script to classify extracted people into MATCHED, CANDIDATE, and NEW buckets:

```python
# smoke: skip (reads the 3.1 cross-agent people[] list on stdin — no upstream step in a smoke run)
import json, sys
from difflib import SequenceMatcher
sys.path.insert(0, 'scripts')
import paths

with open(paths.PEOPLE) as f:
    existing = json.load(f)['people']

# Every index maps to the PERSON, never to a name. A tier that resolves on a
# deterministic key and then hands back `p['name']` throws away the id it just
# proved, and whatever consumes the bucket has to find the person again by its
# weakest attribute. `existing_id` below is the handle; `existing` is a display
# copy, exactly as in a `people_involved` ref.
name_idx = {p['name'].lower(): p for p in existing}
# variant_idx is a MULTIMAP, not a dict: bare nicknames ('glasha', 'leo', 'sasha') are
# claimed by several people each. A last-writer-wins dict silently picks one owner and
# hard-matches a stranger onto them.
variant_idx = {}
for p in existing:
    for v in (p.get('name_variants') or []):
        variant_idx.setdefault(v.lower(), []).append(p)
# Tiers 1-3 — telegram_id -> emails -> phones — come from scripts/identity_check.py,
# which owns the deterministic half of the ladder (docs/people-schema.md -> Identity
# Precedence) and is also what gate E15/E20 enforces. Do NOT restate them here: a
# second copy of `norm_phone` is free to diverge, and the divergence that matters is
# returning the short digit string instead of None, which admits a 7-digit fragment
# as a tier-3 match — a false merge taken at a tier outranking every name tier.
# `identity_index` indexes EVERY Telegram account an entry holds, primary and
# alternate, so a message from a second account cannot fall through to the name tier.
from identity_check import identity_index, match_identity   # noqa: E402

key_idx = identity_index(existing)

agent_people = json.load(sys.stdin)
matched, candidates, new = [], [], []

def hit_on(person, who, how):
    return {'existing_id': who['id'], 'existing': who['name'],
            'updates': person, 'match': how}

# MATCH ORDER: deterministic identity keys FIRST (telegram_id -> email -> phone),
# then name/variant, then fuzzy. IDs beat names because names drift across
# transliterations (Sergey/Sergei, Vasily/Vasiliy, Zhuravsky/Zhuravskiy) — an id
# match is exact, and it also prevents false-merging two different people who share
# a first name (e.g. one "Mira" vs another "Mira") when their ids differ.
for person in agent_people:
    nl = person['name'].lower()
    # 1-3. Deterministic keys, in ladder order, one shared implementation.
    who, how = match_identity(person, key_idx)
    if who is not None:
        matched.append(hit_on(person, who, how))
        continue
    hit = False
    # 4. Exact name
    if nl in name_idx:
        matched.append(hit_on(person, name_idx[nl], 'name'))
        continue
    # 5. Variant match — auto-MATCH only on an unambiguous, multi-token variant.
    #    Tiers 1-3 only fire when the key is ALREADY in people.json, so a genuinely NEW
    #    person with a brand-new telegram_id falls straight through to here. A bare
    #    single-token variant ('глаша', 'leo') is not identifying: auto-matching one
    #    both pollutes a stranger's record AND drops the new person entirely — nothing
    #    is ever appended, so E11 and identity_check stay clean over the loss.
    for v in [nl] + [x.lower() for x in (person.get('name_variants') or [])]:
        owners = variant_idx.get(v, [])
        if v in name_idx and name_idx[v] not in owners:
            owners = owners + [name_idx[v]]
        if not owners: continue
        multi_token = len(v.split()) > 1
        if len(owners) == 1 and multi_token:
            matched.append(hit_on(person, owners[0], 'variant'))
        else:
            # `existing` is the full owner LIST here, so 3.3 can pick by evidence
            # outside the name. Ids travel alongside, because the owners differ by
            # id even when a shared nickname makes their names look interchangeable.
            candidates.append({'existing_id': [o['id'] for o in owners],
                               'existing': [o['name'] for o in owners],
                               'extracted': person, 'variant': v,
                               'reason': 'ambiguous_variant'})
        hit = True; break
    if hit: continue
    # 6. Fuzzy name (>0.8)
    best_r, best_p = 0, None
    for ep in name_idx.values():
        r = SequenceMatcher(None, nl, ep['name'].lower()).ratio()
        if r > best_r: best_r, best_p = r, ep
    if best_r > 0.8:
        candidates.append({'existing_id': best_p['id'], 'existing': best_p['name'],
                           'extracted': person, 'similarity': round(best_r, 3),
                           'reason': 'fuzzy_name'})
    else:
        new.append(person)

print(json.dumps({'matched': matched, 'candidates': candidates, 'new': new}, ensure_ascii=False, indent=2))
```

Pipe the combined agent people list into this script via stdin. It outputs three buckets:
- **MATCHED** — auto-linked to existing people. Each entry carries `{existing_id, existing, match, updates}`: the `p_` id of the person hit, their name as a display copy, which key hit it (`telegram_id` | `email` | `phone` | `name` | `variant`), and the full extracted payload. **Apply updates in 3.4 by `existing_id`, never by `existing`** — the name is there so a human can read the bucket, and it is the one field that can be true today and stale after a `rename_person.py` run. The `match` key is what lets you spot an id landing on an unexpected person before the write.
- **CANDIDATES** — needs LLM review, tagged by `reason`: `fuzzy_name` (similarity 0.8-1.0 against an existing name) or `ambiguous_variant` (a name variant that resolves to several owners, or a bare single token that cannot identify anyone — `existing` is the full owner list, `existing_id` the matching list of ids)
- **NEW** — no match found, potentially new people

### 3.3 LLM Reviews

**CANDIDATE bucket — `reason: "fuzzy_name"`:** For each candidate, decide: "Is 'Glasha' the same as 'Glafira Linz'?" If yes, merge into existing. If no, move to NEW.

**CANDIDATE bucket — `reason: "ambiguous_variant"`:** `existing` here is a LIST of everyone who claims that variant token. Pick the right owner using evidence outside the name — telegram_id, email, the chat the person appeared in, the other participants in that conversation — and merge into that one. If none of the owners fits, this is a new person: move the record to NEW. Never resolve one of these by picking the first owner in the list.

**NEW bucket:** Confirm each person is genuinely new, not a name variant of an existing person. Check Cyrillic/Latin variants, nicknames, maiden names.

### 3.4 Apply Updates

- **MATCHED people:** last_contact (keep latest), shared_events (union), sources (union), and **RECOMPUTE `frequency`** — do NOT add the window count to the existing value.
  - `frequency` is defined as a **trailing-12-month** count (see `docs/people-schema.md`), and the extracted window sits *inside* that trailing year, so *adding* it double-counts the recent messages. Instead, set it to the true trailing-12-month count from the primary source:
    ```sql
    -- telegram (preferred). EVERY id on the entry: `telegram_id` plus every entry in
    -- `telegram_ids`, since one person can hold several accounts.
    SELECT COUNT(*) FROM messages WHERE from_user_id IN (<telegram_id>, <telegram_ids...>)
      AND date >= date('now','-1 year');
    ```
    Anchor to `date('now','-1 year')`, not to the extraction window. The schema defines `frequency` as the *current* trailing-12-month count, so a historical run (`/extract 2012`) legitimately refreshes a still-active person to today's count.
    Count the alternates too, or the recompute silently *lowers* the stored value for anyone holding a second account — a write that looks like a refresh and is a regression. `docs/people-schema.md` → Identity Precedence tier 1 requires matching on every id; the same applies to counting.
    If no Telegram id is available at all, leave the existing `frequency` unchanged rather than incrementing it.
  - **`dunbar_layer == "dormant"` — NEVER lower a stored `frequency`.** For dormant entries `frequency` is the **peak** 12-month count, not the current one (`docs/people-schema.md`), so the recompute above would zero it. The rule already exists, implemented, at `scripts/refresh_people.py:84-94` — mirror it:
    - trailing-12-month count is **0** → leave `frequency` untouched. This is the normal case: dormant means silent.
    - trailing-12-month count is **> 0** → structural break, the person is back. Re-layer to `acquaintances_500`, set `frequency` to the new count, and preserve the old peak into `peak_layer`.
    - **Non-regression:** a write that lowers a dormant entry's `frequency` is a defect, not a refresh. Gate E4 only checks for `null`, so a 0 passes it silently, and the peak counts dormant entries carry are exactly what a historical or gap-fill run would otherwise destroy.
  - **Two payloads, one existing person:** after the 3.1 key-ladder grouping this should be rare, but it still happens when two agents supply different keys for the same target (one has the telegram_id, the other only the email). The MATCHED rules are commutative — earliest/latest/union/recompute — so apply both payloads in any order and the result converges. Do NOT sum their `frequency` values; the recompute overwrites them either way.
- **Confirmed NEW people:** Add to people.json with all required fields per `docs/people-schema.md` (set `frequency` to the trailing-12-month count, not the window-only count).
  - **`dunbar_layer` is REQUIRED on every entry** by `docs/people-schema.md` and is not supplied by the agents — they only have a per-quarter count, and the layer needs the trailing-12-month figure plus a depth judgement that belongs to this session. Set it here by applying the **Layer Assignment Criteria** table in `docs/people-schema.md` to the frequency you just recomputed. An entry written without it clears every E-gate and only surfaces at `/fix-structure` as MISSING_FIELD, which has no default for this field and cannot auto-fix it. Gate E18 checks presence and enum membership.
  - Anything the table lands at `support_5` or `sympathy_15` is a claim about emotional depth, not about volume — **flag it for user review instead of auto-assigning it**. Volume alone can put a noisy group-chat acquaintance in the inner two layers.

---

## Step 4: Milestones Pipeline

Process all agents' milestones through a dedup pipeline before writing to history.json.

### 4.1 Cross-Agent Dedup

Combine all agents' `milestones[]` into one list and run this dedup script:

```python
# smoke: skip (reads the combined agent milestones[] on stdin — no upstream step in a smoke run)
# Run from _meta/, so scripts/ is on the path explicitly.
import json, sys
sys.path.insert(0, 'scripts')
from difflib import SequenceMatcher
from milestone_dates import parse_flex_date

milestones = json.load(sys.stdin)
n = len(milestones)
dropped = set()
auto_merged, candidate_pairs = 0, []

for i in range(n):
    if i in dropped: continue
    for j in range(i+1, n):
        if j in dropped: continue
        di, dj = parse_flex_date(milestones[i].get('date','')), parse_flex_date(milestones[j].get('date',''))
        if di and dj and abs((di-dj).days) <= 3:
            r = SequenceMatcher(None, milestones[i]['event'].lower(), milestones[j]['event'].lower()).ratio()
            if r > 0.85:
                keep = i if len(milestones[i].get('source_text','')) >= len(milestones[j].get('source_text','')) else j
                dropped.add(j if keep==i else i)
                auto_merged += 1
            elif r >= 0.6:
                candidate_pairs.append({'a': milestones[i]['event'], 'b': milestones[j]['event'],
                    'date_a': milestones[i].get('date'), 'date_b': milestones[j].get('date'), 'sim': round(r,3)})

remaining = [milestones[i] for i in range(n) if i not in dropped]

# Fragmentation is invisible to the loop above. Similarity matching compares pairs and
# catches RESTATEMENTS of one event; the too-fine failure of the Milestone Unit rule
# produces entries that say DIFFERENT things about one change ("invited X", "invited Y",
# "picked the venue", "set the money model"), so their mutual similarity is low and every
# one survives. Cluster by day and surface the dense days for review.
import collections
per_day = collections.Counter((m.get('date') or '')[:10] for m in remaining if len((m.get('date') or '')) == 10)
dense = [{'date': d, 'count': c, 'events': [m['event'][:90] for m in remaining if (m.get('date') or '')[:10] == d]}
         for d, c in per_day.most_common() if c > DAY_CLUSTER_THRESHOLD]

# The surviving milestones are the input to 4.2 — write them, do not just count them.
with open('/tmp/new_milestones.json', 'w') as f:
    json.dump(remaining, f, ensure_ascii=False, indent=1)

print(json.dumps({'input': n, 'remaining': len(remaining), 'auto_merged': auto_merged,
                  'candidates': candidate_pairs, 'dense_days': dense,
                  'wrote': '/tmp/new_milestones.json'},
                 ensure_ascii=False, indent=2))
```

`DAY_CLUSTER_THRESHOLD` is the era's BLOAT grain, read once before the loop:

```python
# smoke: skip (imports density_audit, which needs the source DBs)
import importlib.util
spec = importlib.util.spec_from_file_location('da', 'scripts/density_audit.py')
da = importlib.util.module_from_spec(spec); spec.loader.exec_module(da)
from pathlib import Path
_rows = da.build_rows(paths.SOURCES_DIR, paths.HISTORY)
_eras = [r['era'] for r in _rows if r['month'].startswith(str(SCOPE_YEAR))]
_era = max(set(_eras), key=_eras.count) if _eras else 'email'
DAY_CLUSTER_THRESHOLD = da.era_baselines(_rows)[_era]['bloat_at']
```

The script outputs:
- **remaining** — deduplicated milestone count, against `input` as its denominator
- **auto_merged** — pairs with similarity > 0.85 auto-merged (keep the one with longer source_text)
- **candidates** — pairs with similarity 0.6-0.85 requiring LLM review
- **dense_days** — days carrying more entries than the era's BLOAT grain. **Each one is a mandatory read, not a statistic.** For every dense day, apply the Milestone Unit tests to its listed events and either fold the fragments into the change they belong to or state why the day genuinely held that many distinct changes. A day survives review on the second finding, not by default — gate E21 will fail the window otherwise, and it grades the month after the write

It also **writes the surviving milestones to `/tmp/new_milestones.json`**, which is what 4.2 reads. Printing only `len(remaining)` would hand 4.2 an integer where it expects a list; `milestone_match.py` then falls through to its empty-input default and reports `candidates_in: 0, duplicates: []` with exit 0 — a silent zero indistinguishable from a clean dedup.

**Then run the entity-overlap pass, which catches what the similarity pass structurally cannot:**

```bash
# smoke: skip (reads /tmp/new_milestones.json, written by the Step 4.1 dedup block — no upstream step in a smoke run)
python3 scripts/milestone_overlap.py < /tmp/new_milestones.json
```

SequenceMatcher scores restatements — one agent rewording another's sentence. It does not score two agents describing **one event from two different sources**, which is the collision parallel agents actually produce: two write-ups of the same kick-off meeting can score **0.20**, far below the 0.6 review floor, and both get written.

Lowering the 0.6 floor does not fix this — it floods review with pairs that merely share vocabulary and still misses these. `milestone_overlap.py` is an orthogonal signal instead: same date ±1 day, low character similarity, but shared `people_involved` and shared content tokens. It runs **alongside** 4.1, never replaces it, and it **never merges anything** — every pair goes to the LLM review in 4.3. It flags a handful of pairs per quarterly window, so the queue stays readable.

`python3 scripts/milestone_overlap.py --self-check` asserts the known kick-off collision is still caught.

### 4.2 Match Against Existing history.json

4.1 has already written `/tmp/new_milestones.json`. Run:

```bash
# smoke: skip (reads /tmp/new_milestones.json, written by the Step 4.1 dedup block — no upstream step in a smoke run)
python3 scripts/milestone_match.py < /tmp/new_milestones.json
```

The script loads `profile/history.json` READ-ONLY, indexes every existing milestone by parsed date, and reports each existing milestone within ±3 days of a candidate scoring above 0.6 on the `event` strings. Output:
- **duplicates** — similarity > 0.85. The event is already in history.json; drop the candidate rather than writing a second copy. `existing_id` names the entry it duplicates.
- **candidates** — similarity 0.6-0.85. Near misses for LLM review in 4.3.

Never re-run this against the file after Step 6 has written — it would report the just-written milestones as duplicates of themselves.

### 4.3 LLM Reviews

For each candidate pair: decide merge or keep separate. When merging, prefer the entry with richer source_text and higher verification_level.

### 4.4 Field Validation

Every new milestone must pass these checks before writing:
- `source_text` — non-empty, verbatim quote (not a description like "Discussion of...")
- `verification_level` — one of: HIGH, MEDIUM, LOW, UNVERIFIED
- `category` — one of the 11 categories from `.claude/rules/categories.md`
- `people_involved` — array (not null; empty array `[]` is acceptable)
- `id` — present, unique across the whole `milestones` array, and matching the `{date}_{event_slug}` convention in `docs/history-schema.md`. Assigned at 4.6, so check this after that step.

### 4.5 Sort Chronologically

Sort the merged `milestones` array in place. Idempotent — re-running changes nothing:

```python
# smoke: skip (writes profile/history.json)
# Run from _meta/, so scripts/ is on the path explicitly.
import json, sys
sys.path.insert(0, 'scripts')
from milestone_dates import sort_key
sys.path.insert(0, 'scripts')
import paths

with open(paths.HISTORY) as f:
    data = json.load(f)

data['milestones'].sort(key=lambda m: sort_key(m.get('date', '')))

with open(paths.HISTORY, 'w') as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
    f.write('\n')
```

`sort_key` handles every date shape in the file — `YYYY-MM-DD`, `YYYY-MM`, `YYYY`, `YYYY-QN`, `YYYY-YYYY`, and all of those with a leading `~`. Gate E8 counts out-of-order pairs with the same ladder, so a file this sorts is a file E8 passes.

### 4.6 Assign Milestone IDs

`id` is MANDATORY and unique file-wide (`docs/history-schema.md` → Milestone `id` Convention). The agents cannot supply it — an id is only meaningful after cross-agent dedup has decided which milestones actually exist — so assign it here, for new milestones only.

Format: `{date}_{event_slug}`.
- `date` is the milestone's own `date` verbatim, including imprecise forms (`2017`, `2001-Q3`), with the `~` dropped: `~2014` → `2014_...`
- `event_slug` comes from the first meaningful words of `event`: lowercased, transliterated to ASCII, non-alphanumerics collapsed to `_`
- On collision, append a numeric suffix (`_2`, `_3`). Check against **both** the ids already in `profile/history.json` and the ids assigned earlier in this batch — a batch-local check alone will collide with history.
- **Never reuse or renumber an existing id.** `people.json` `shared_events` points at it. If a milestone's `date` is later corrected, the id keeps its original date prefix; it is an identifier, not a date field.

**Then key `people_involved` on the person id — IDENTITY KEY FIRST, name only as a last resort.** The stored shape is `{"id", "name"}`. This is the same Identity Precedence ladder Step 3.2 runs (`docs/people-schema.md`), and it applies here for the same reason: a name is the weakest signal in the corpus and resolves wrongly in silence. Build the ref with `scripts/people_refs.py` — the one module that owns the shape, so it cannot be restated and drift the way the enums can:

```python
# smoke: skip (operates on the in-flight merged milestones from 4.5)
import json, sys
sys.path.insert(0, 'scripts')
from people_refs import make, index
sys.path.insert(0, 'scripts')
import paths

people = json.load(open(paths.PEOPLE))['people']
by_id, by_name = index(people)

# Tiers 1-3 come from scripts/identity_check.py — the same `identity_index` /
# `match_identity` pair Step 3.2 uses, and the same one gate E15/E20 enforces.
# A restated ladder is free to diverge from the one the gate checks, and a tier
# answered differently by two call sites is a false merge in one of them.
from identity_check import identity_index, match_identity   # noqa: E402

key_idx = identity_index(people)

variant_owners = {}
for p in people:
    for v in (p.get('name_variants') or []):
        variant_owners.setdefault(v.lower(), []).append(p)

def resolve_ref(r):
    """Tier 1-3 are deterministic. Tier 4-5 are a fallback and must be reported."""
    if isinstance(r, str):
        r = {"name": r}                       # legacy agent output
    who, how = match_identity(r, key_idx)
    if who is not None:                       return who, how
    nm = r.get('name') or ''
    if nm in by_name:                         return by_name[nm], 'name'
    owners = variant_owners.get(nm.lower(), [])
    # A single-token variant is NOT identifying, even with one claimant: most single-token
    # variants have exactly one, so an owner-count test auto-resolves all of them. Require
    # a multi-token label, or leave it unresolved for review.
    if len(owners) == 1 and len(nm.split()) > 1: return owners[0], 'variant'
    return None, ('ambiguous_variant' if owners else 'unresolved')

unresolved, weak = [], []
for m in new_milestones:                      # the batch being written, not the whole file
    refs = []
    for r in (m.get('people_involved') or []):
        p, how = resolve_ref(r)
        if p is None:
            unresolved.append((m['id'], r, how)); continue
        if how in ('name', 'variant'):
            weak.append((m['id'], p['name'], how))
        refs.append(make(p))
    m['people_involved'] = refs
```

**Report both lists; neither is a clean pass.** `unresolved` means Step 3 failed to create the person, or the agent returned a label that identifies nobody — an unresolvable ref is a gate E17 FAIL either way, so fix it rather than dropping it. `weak` is every ref that fell through to a name: each one is a claim no key confirms, and it is where misattribution lives. Check a `weak` ref against the `from_user_id` on the row its milestone cites before accepting it.

`python3 scripts/participant_audit.py` reports the audience-vs-attendee inversion afterwards, but it reads names and cannot see a *correct* name attached to the *wrong person*. Only the key can.

Then populate the back-references: a person's `shared_events` holds the ids assigned here, never bare dates. The per-quarter agents do not write these — this step does, rewriting whatever the agents returned. For every id assigned, append it to the `shared_events` of each person listed in that milestone's `people_involved`.

---

## Step 5: Other Data

### 5.1 Quarterly Context

Collect `quarterly_context` from all 4 agents. Write to `history.json` under keys `YYYY-Q1` through `YYYY-Q4`.

### 5.2 Insights

Combine `insights` (traits_observed, beliefs_expressed, patterns_noticed, values_demonstrated) from all agents. Compare against existing `stable.json` — only add genuinely new evidence that is not already captured.

### 5.3 Goals and Issues

Combine goals and issues from all agents:
- Active/in-progress goals and issues → `active.json`
- Completed/resolved goals and issues → `history.json`

**Field mapping to `.claude/rules/active-schema.md`.** The agent Return Format is deliberately thinner than the schema; fill the rest here rather than writing a partial entry. `/fix-structure` does no per-item extra-key scan on goals or issues, so anything off-schema you write here persists invisibly — and every existing goal and issue carries `source`, so an entry written without it stands alone.
- New goals: keep `description`, `tier`, `power`, `status`, `source` as returned.
- New issues: keep `category`, `description`, `severity`, `causes`, `status`, `therapeutic_approach`, `source` as returned; add `power_score` (score it here — agents do not), `last_worked` set to the window end date, `roots: []`, and `amplified_by: []`.

### 5.4 Flagged Items

Collect `flagged_items` from all 4 agents. Present grouped by quarter to user:

```
Year YYYY complete. Flagged items:

Q1:
1. PERSON: "Glasha" (Telegram) = "Glafira Linz" (email)? [Y/N/Skip]
2. EVENT: Conflicting dates for job change. May 3 or May 10? [A/B/Skip]

Q2:
3. CONTEXT: Messages suggest conflict with X. Include? [Y/N]
```

User resolves or skips. Skipped items go to `initialization.skipped_items`.

---

## Step 6: Write to Profile Files

Write all pipeline outputs to the 4 profile files:

| File | Data Written |
|------|-------------|
| `people.json` | Updated existing people + confirmed new people |
| `history.json` | Deduplicated milestones (sorted), quarterly_context, resolved issues |
| `active.json` | Active goals/issues, initialization state |
| `stable.json` | Identity insights (only if significant new evidence) |

**Post-write validation** — confirm all 4 files are valid JSON:

```bash
python3 -c "import json, sys; sys.path.insert(0, 'scripts'); import paths; [json.load(open(f)) for f in [paths.HISTORY, paths.PEOPLE, paths.ACTIVE, paths.STABLE]]; print('JSON valid')"
```

If validation fails, the write corrupted a file. Fix immediately before proceeding.

---

## Step 7: Quality Gates

Run gates E1-E24 from `.claude/rules/quality-gates.md`. **Scope is an argument, never a placeholder** — pass the scope just processed and never hand-substitute a literal into a snippet:

```bash
# smoke: allow-nonzero (exit 1 is this script's FAIL verdict, not a broken snippet)
python3 scripts/extract_gates.py --quarter 2026-Q3      # or: --year 2019
```

That covers E1, E2, E5, E8, E9, E10, E12, E13, E16, E17, E18, E19 and E20 in one run. It aborts with exit 2 if the scope selects zero milestones, exits 1 if any gate FAILs, and prints every count against its denominator. The remaining gates read inputs outside the profile files and are run separately, per their own sections in `quality-gates.md`:

```
E3:    first_contact on all people (jq)
E4:    frequency on all people (jq)
E6:    Coverage ratio — two-sided band, GREEN 80-149%, OVER >=150% (scripts/coverage.py)
E7:    Milestone count vs agent totals — reads $JOBS/extract_<scope>_q<N>.json from Step 2.1
E11:   No duplicate people names (jq)
E14:   Agent self_review_passed = true — same Step 2.1 files
```

Each gate produces PASS or FAIL. Report the results as a table.

**A FAIL is fixed or explicitly accepted, never waived silently.** Some FAILs are pre-existing backlogs rather than defects introduced by this run — E1's over-cap `source_text` entries and E19's pre-enum `source` strings are both large historical migrations. Say which bucket a FAIL is in and why it is acceptable to proceed; do not restate a known backlog as a clean run.

---

## Step 7b: Citation back-fill (gate E24)

A month can pass every count-based gate — coverage, grain, capture — while the corpus that actually carried it was never opened. Gate E24 is the only check that sees this, and the repair is extraction, so it belongs here.

```bash
# smoke: allow-nonzero (reports a live verdict; exit 1 is the finding)
python3 scripts/backfill_wave.py worklist --scope 2018 --gate                # narrow scope: every failing month
python3 scripts/backfill_wave.py worklist --scope all --sample --gate       # wide scope: a seeded random draw
```

Read the count **before** choosing a scope: every *graded* month must be repaired before the run can close, and scope `all` inherits the whole backlog, so it grades a `round(sqrt(failing))` draw and reports the rest as `DEFERRED=`. That deferred count goes in the report — a sampled PASS is a statement about the draw, never about the corpus.

1. Generate the per-month brief. It instantiates `docs/backfill-brief.md` with that month's driver, capture figure and target, so a change to the instructions reaches every subsequent month:
   ```bash
   python3 scripts/backfill_wave.py brief 2018-01 2018-02 ...
   ```
2. One agent per month, told only to read `/tmp/brief_<M>.md` and execute it. The agent writes `$JOBS/backfill_<M>.json`, `$JOBS/corrections_<M>.json` and `$JOBS/notes_<M>.md`, and returns three lines. Keeping the prose in a file the parent never reads is what makes a wave affordable. **One month is one agent at roughly 200-250k tokens** — that is the unit to budget in.
3. The parent runs the two writers — nothing else may write `profile/*.json`. Apply corrections before adds, so the adds dedup against the post-fold file:
   ```bash
   python3 scripts/ingest_corrections.py --write $JOBS/corrections_2018-01.json
   python3 scripts/ingest_backfill.py    --write $JOBS/backfill_2018-01.json
   ```
   Both reject the whole batch before writing anything if any entry has a bad enum, an over-cap `source_text`, an out-of-month date, an id collision, a near-duplicate, or a quote that is not actually in the row it cites — the check an agent cannot mark its own homework on.
4. Re-check the batch by **naming it**, never by re-drawing:
   ```bash
   python3 scripts/backfill_wave.py worklist --scope all --gate --months 2018-01 2018-02
   ```
   A repaired month leaves the failing pool, so the same seed samples a different pool. `--sample` prints the exact `--months` line to use.

**Expect the coverage tier to go OVER, and let it.** The 150% line rests on the 0.44 telegram coefficient that `extraction-standards.md` itself says to read as relative. Honest extraction from a corpus that was never read pushes a month past it. **Never hold a real change back to keep a ratio in band**, and never drop a distinct change because its day already carries an entry — the grain rule forbids splitting one change across entries, not recording two. Record where the month landed and why in `$JOBS/notes_<M>.md`.

---

## Step 8: Update State

### 8.1 Update active.json

- `initialization.last_completed` → `"YYYY-Q4"` (or `"YYYY-QN"` for single-quarter runs)
- `initialization.next_chunk` → next period to process (e.g., `"(YYYY+1)-Q1"`), or `null` if all years complete
- Update `initialization.skipped_items` — remove resolved, keep pending

### 8.3 Report

Print final summary:
```
Extracted [YYYY]. Milestones: +N (total: M). People: +N new, K updated.
Quality gates: X/20 PASS.
```

---

## DO NOT

1. Skip sources available for the era — check `eras.md` in the corpus directory
2. Read email subjects only — always read bodies
3. Trust Timeline.txt as independent verification — it is user input, cross-check against databases
4. Create descriptions instead of verbatim source_text quotes
5. Add people without running the matching script first (Step 3)
6. Add milestones without running the dedup script first (Step 4)
7. Skip source-language WebSearch for non-English entities
8. Auto-fix agent self-review failures — investigate the root cause and fix properly

---

## Command Arguments

- `$ARGUMENTS` — Optional: year (e.g., `"2026"`) or quarter (e.g., `"2026-Q2"`). If empty, reads active.json for next period.
