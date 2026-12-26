---
name: validate-data
description: Validate extracted profile data for correctness, completeness and protocol adherence over a sampled scope, score it, and apply the fixes the sample surfaces.
argument-hint: "[all | YYYY | YYYY-QN | YYYY-YYYY]"
disable-model-invocation: true
---

# Validate Profile Data

Validate parsed profile data for correctness, completeness, and protocol adherence.

**Shared Rules:** Read these before starting:
- `docs/sources.md` — Complete source list
- `eras.md` in the corpus directory — Source availability by era
- `.claude/rules/categories.md` — 11 milestone categories
- `.claude/rules/extraction-standards.md` — Ratios, verification levels
- `docs/people-schema.md` — People field requirements
- `.claude/rules/rating-scale.md` — Scoring criteria (TARGET: 8/10)

## Usage

```
/validate-data              # Validate the milestones the last /extract wrote (not yet committed)
/validate-data 2010         # Validate specific year
/validate-data 2010-Q3      # Validate specific quarter
/validate-data 2008-2010    # Validate year range
/validate-data all          # Validate all parsed data (first milestone to last_completed)
```

## Critical Warnings

**Do NOT trust Timeline as independent verification** - it's user input (read live via Google Drive MCP from the Timeline documents, see `docs/sources.md` Drive registry). Claims must be cross-checked against email/Usenet evidence when possible.

**Check email-to-milestone ratio** - If a year has 300+ emails but <10 milestones, coverage is incomplete.

**Use TRUE random sampling** - Not selecting records you know are correct.

**Coverage gaps:** check the era table in `eras.md` in the corpus directory (`python3 scripts/paths.py --corpus`) for sources missing in this period, and follow its fallback list.

---

## Execution Flow (Optimized for Parallelism)

```
┌─────────────────────────────────────────────────────────────────┐
│  PHASE 1: SETUP (Sequential)                                    │
│  ├─ 1.1 Determine Scope                                         │
│  └─ 1.2 Random Sample Selection                                 │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│  PHASE 2: PARALLEL CHECKS (Run ALL simultaneously)              │
│  ┌──────────────┬──────────────┬──────────────┬───────────────┐ │
│  │ 2A           │ 2B           │ 2C           │ 2D            │ │
│  │ Correctness  │ Completeness │ Adherence    │ Coverage      │ │
│  │ Check        │ Check        │ Check        │ Analysis      │ │
│  └──────────────┴──────────────┴──────────────┴───────────────┘ │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│  PHASE 3: ANALYZE & REPORT (Sequential)                         │
│  ├─ 3.1 Collect all findings                                    │
│  ├─ 3.2 Calculate combined score                                │
│  └─ 3.3 Generate report                                         │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│  PHASE 4: FIX & REVALIDATE (Conditional)                        │
│  ├─ 4.1 Fix identified issues                                   │
│  ├─ 4.2 Quality gate check (target: 8/10)                       │
│  └─ 4.3 Re-run Phase 2-3 if needed                              │
└─────────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────┐
│  PHASE 5: QUALITY GATES                                          │
│  └─ Run V1-V13 from quality-gates.md                             │
└─────────────────────────────────────────────────────────────────┘
```

---

## PHASE 1: SETUP

### 1.1 Determine Scope

Parse `$ARGUMENTS`:
- Empty → validate the **recently imported** milestones: those in `history.json` whose `id` is absent from the last committed version of the file. That is the output of the `/extract` run being validated, and it is the default because validation follows extraction (CLAUDE.md → Command Workflow). A whole-file run is something you ask for with `all`, never the result of leaving the argument out
- `all` → validate all data from the first milestone to `initialization.last_completed`
- `YYYY` → validate single year
- `YYYY-QN` → validate single quarter
- `YYYY-YYYY` → validate year range

Read `profile/active.json` for `initialization.last_completed`. Extract year: `jq -r '.initialization.last_completed[:4]' "$(python3 scripts/paths.py --profile)/active.json"`

**Empty scope: resolve the recently imported set.** The profile directory sits in whichever repository tracks the corpus, so ask git from there and never assume a path:

```bash
# smoke: allow-nonzero (exits 1 when the profile is untracked or nothing is uncommitted — the documented stop, not a broken snippet)
P=$(python3 scripts/paths.py --profile)
git -C "$P" show HEAD:./history.json > /tmp/vd_hist_head.json || { echo "profile not tracked by git — give an explicit scope"; exit 1; }
jq '[.milestones[].id]' /tmp/vd_hist_head.json > /tmp/vd_ids_head.json
jq -r --slurpfile h /tmp/vd_ids_head.json \
  '.milestones[]|select(.id as $i|$h[0]|index($i)|not)|"\(.id)\t\(.date)"' "$P/history.json" > /tmp/vd_scope.tsv
N=$(wc -l < /tmp/vd_scope.tsv); echo "recently imported: $N"
[ "$N" -gt 0 ] || { echo "nothing uncommitted — give an explicit scope"; exit 1; }
```

If the set is empty, or the profile is not under git, **stop and ask for a scope** rather than falling back to `all`. A silent whole-file run is many times the cost of the run that was asked for.

The set is an id list, not a date pattern, so Phase 1.2 draws from `/tmp/vd_scope.tsv` instead of from `SCOPE`: `shuf -n "$SAMPLE_SIZE" /tmp/vd_scope.tsv | tee /tmp/vd_sample.tsv`. A recently imported set is usually smaller than the 20-milestone floor, in which case the sample is the whole set — a census, which gate V1 accepts. The span, last-two-weeks and approximate-date requirements apply to the set's own date range. The timeline-source and pre-email quotas apply only when the set holds such milestones; draw them from the set, never from outside it. The 2B, 2D and E24 checks run on the set's date range (`--scope` with the year or quarter it falls in).

### 1.2 Random Sample Selection

**MANDATORY: Use random selection method AND document it in session log.**

When running validation, explicitly note in your session summary which method was used (e.g., "shuf", "python random", etc.) so audits can verify proper randomization.

**Sample milestone OBJECTS with jq, never lines with grep.** A line-grep on `"date":` is wrong twice over: it never matches an approximate date (`~2014`, `~2001-2003`, both schema-legal), and it does match `"date":` lines inside the non-milestone arrays, so the draw can hand a validator a record that has no `source_text`, `verification_level`, `category` or `people_involved` and it then gets scored against the milestone-only Correctness checks in 2A. `^~?` in the scope pattern keeps approximate dates in scope. Object sampling is also what `.claude/rules/json-reading.md` mandates for JSON.

```bash
# The profile location is configurable (config.toml / $PERSONAL_PROFILE_DIR), so resolve
# it once rather than hardcoding `profile/` — see .claude/rules/json-reading.md.
P=$(python3 scripts/paths.py --profile)

# Scope pattern — replace with the actual scope. `^~?` keeps approximate dates in scope.
SCOPE='^~?(199|200|201[0-4])'

# Count milestones in scope — derived from the SAME expression as the draw
N=$(jq --arg s "$SCOPE" '[.milestones[]|select(.date|test($s))]|length' "$P/history.json")
echo "Total milestones in scope: $N"

# Calculate sample size: max(20, sqrt(N))
SAMPLE_SIZE=$(python3 -c "import math; print(max(20, round(math.sqrt($N))))")
echo "Sample size: $SAMPLE_SIZE"

# Random selection — id + date, so every drawn row maps back to exactly one record
jq -r --arg s "$SCOPE" '.milestones[]|select(.date|test($s))|"\(.id)\t\(.date)"' "$P/history.json" | shuf -n "$SAMPLE_SIZE" | tee /tmp/vd_sample.tsv

# Persist the drawn ids — gate V13 (scripts/sample_citations.py) reads this file,
# and a sample nobody can re-run is a sample nobody can audit. Forced-quota draws
# are appended to it too, so the file is the whole sample and not just the random half.
cut -f1 /tmp/vd_sample.tsv | jq -Rn '[inputs]' > /tmp/vd_sample_ids.json

# Single year (e.g., 2010):     SCOPE='^~?2010'
# Year range (e.g., 2008-2012): SCOPE='^~?(2008|2009|201[0-2])'
# Single quarter (2010-Q3):     SCOPE='^~?2010-(Q3|07|08|09)'
```

**CRITICAL: Replace `SCOPE` with the actual scope pattern. Sampling without scope filtering is a protocol violation.**

**Sample size formula:** `max(20, √N)` — scales with data growth:
| Milestones | Sample Size |
|------------|-------------|
| 100 | 20 |
| 400 | 20 |
| 500 | 22 |
| 1000 | 32 |
| 2000 | 45 |

**Sample requirements (MANDATORY - audit will fail if not met):**
- Sample size per formula above (minimum 20)
- At least 3 from thin-coverage years (ratio >1:30)
- At least 3 with `source: Timeline` (unverifiable claims) - use: `jq -r '.milestones[]|select((.source//"")|test("timeline";"i"))|"\(.id)\t\(.date)\t\(.event)"' "$(python3 scripts/paths.py --profile)/history.json" | shuf -n 3` (NOTE: source field has variants like "Timeline", "timeline", "Timeline + emails.db", "Timeline.txt" — `test(...;"i")` catches all of them). A line-grep cannot do this job: the gap between a milestone's `"date":` line and its `"source":` line ranges from 3 to 8 lines, so any fixed `-B` depth either returns nothing or silently drops the long-text entries and biases the draw.
- At least 1 approximate-dated (`~`) milestone when the scope contains any - check with `jq -r '.milestones[]|select(.date|test("^~"))|"\(.id)\t\(.date)"' "$(python3 scripts/paths.py --profile)/history.json"`
- **MUST include 2+ people from people.json** (verify first_contact AND frequency)
- Samples must span full date range of scope, **including at least 1 sample from the last quarter of scope** (e.g., if scope ends 2025-Q4, sample must include a 2025-Q4 milestone). **For sub-annual scopes** (single quarter/year): at least 1 sample from the last 2 weeks of the scope period.
- **Pre-email era sampling**: If scope includes years before the first email, samples MUST include at least 3 from this era (proportional: ~1 per 50 pre-email milestones). Forced pre-email samples should span at least 2 different years when milestones exist across multiple years (avoid clustering all samples in one year).

**Verification table accuracy:**
- Double-check names in verification table match the actual records being verified
- Do NOT confuse similar names (e.g., Marlek ≠ Marlena, Emil Z. ≠ Emil A.)
- When verifying relationship claims, CHECK people.json first - existing documentation may already confirm the relationship
- Cross-reference people_involved in milestones with people.json entries before flagging as errors

---

## PHASE 2: PARALLEL CHECKS

**IMPORTANT: Run ALL checks (2A-2D) in parallel using the Task tool.**

**REQUIRED PRE-STEP: run `/fix-structure` before Phase 2, not "before or after".** Structural checks (chronological order, stable.json, lifetime_periods, goals/issues fields, JSON schema compliance) are handled there — and so is referential integrity, which lives only in fix-structure Check 2F. Nothing in Phase 2 follows a reference to see whether the thing it points at exists, so a full-scope `/validate-data` can score 8+ while `people_involved` refs resolve to nobody in people.json and `shared_events` values match no milestone `id`. Validating on top of unresolved cross-references scores a file that is internally broken. Gate V12 re-checks this mechanically at Phase 5, but by then the sample has already been drawn and scored.

### Check 2A: Correctness (max 12 pts → normalized to 10)

For **ALL** samples from Phase 1 (not a subset), verify against source. If sample size exceeds 30, split verification across multiple parallel sub-agents to ensure full coverage:

| Check | Method | Score |
|-------|--------|-------|
| Date accuracy | Query source DB, compare dates | 0-2 |
| Name spelling | Verify against email headers | 0-2 |
| Event sequence | Check temporal logic | 0-2 |
| Quotes accuracy | Compare to source | 0-2 |
| Relationship claims | Verify connection in sources | 0-2 |
| **source_text accuracy** | Verify `source_text` quote matches actual source | 0-2 |

**MANDATORY: Verify source_text field — mechanically first, by reading second.**

Run the checker over the whole sample before any agent reads a row:

```bash
# smoke: skip (needs the sample id list written in Phase 1.2)
python3 scripts/sample_citations.py --ids /tmp/vd_sample_ids.json
```

It resolves each sampled milestone's `(<db>:rowid=N)` citation, pulls that row, and tests every fragment of the quote against it — the same comparison the writers apply, so anything it passes would be accepted by `ingest_backfill.py`. This is gate V13, and it exists because "compare the quote to the source" asked of an agent is the one step nobody can audit: a condensation with words deleted mid-sentence reads as plausible to a human and fails an exact comparison instantly.

Then read, for what the checker cannot judge:
- Every milestone should have `source_text` with a verbatim quote (max 300 chars)
- A `VERIFIED` verdict means the quote is in the cited row. It does **not** mean the row supports the `event` — a real quote can sit under a claim it does not evidence, and only reading catches that
- `UNVERIFIABLE` means the citation names a corpus but no row. Those are the ones to read by hand, and to count in the report: a sample can be 100% verified on the citations that name a row while most of it names none
- `NON_DB` (timeline, drive, calendar, session, user-memory) has no local corpus. Mark it UNCHECKABLE rather than inventing a verdict
- Flag milestones missing `source_text` entirely

**MANDATORY: Cyrillic-safe matching — SQLite `LIKE` case-folds ASCII only, NOT Cyrillic.**
A lowercase Russian fragment will NOT match a capitalized sentence-start (`'%трава%'` misses `Трава…`),
producing a false "fabricated quote" flag.

**`lower()` does NOT fix this — do not use it for Russian.** Stock SQLite (no ICU extension)
folds ASCII only:

```sql
SELECT lower('ЖАР-ПТИЦА');  -- returns 'ЖАР-ПТИЦА'  (unchanged!)
SELECT lower('ABCÉ');           -- returns 'abcÉ'           (ASCII folded, É not)
```

So `lower(text) LIKE lower('%Жар-птица%')` performs **zero** folding on either side and
silently degrades to a case-SENSITIVE match. It appears to work only when the quote's
capitalization happens to match the source — which makes it worse than no rule, because it
reads as a safety net while providing none.

**Correct approach — match a distinctive mid-sentence fragment that skips the first character**,
sidestepping the leading capital entirely:
```sql
-- CORRECT (leading capital avoided; works regardless of case):
SELECT COUNT(*) FROM messages WHERE text LIKE '%ар-птица%';
-- ALSO CORRECT (normalize newlines when the stored quote joined lines):
SELECT COUNT(*) FROM messages
WHERE replace(replace(text, char(10), ' '), char(13), ' ') LIKE '%рагмент цитаты%';
-- WRONG (false sense of safety — no Cyrillic folding happens):
SELECT COUNT(*) FROM messages WHERE lower(text) LIKE lower('%Фрагмент цитаты%');
```
Try **2+ distinct fragments** before concluding a quote is fabricated. Reserve `lower()` for
ASCII-only text.

**MANDATORY: Include email body in verification queries.**

```sql
-- CORRECT: Includes body content
SELECT date_parsed, sender, subject, substr(body, 1, 500)
FROM emails WHERE date_parsed LIKE '2009-05-06%';

-- WRONG: Subject only - cannot verify quotes/content claims
SELECT date_parsed, sender, subject
FROM emails WHERE date_parsed LIKE '2009-05-06%';
```

If a milestone claims a quote (e.g., "Response: 'Weee!'"), you MUST verify the quote appears in the email body. Subject-only verification is insufficient.

**Output:** `correctness_score: X/12`, `correctness_normalized: X/10`, `correctness_issues: [...]`

---

### Check 2B: Completeness (max 10 pts)

| Check | Method | Score |
|-------|--------|-------|
| All sources used | Source-mix check — see below. Mechanical, not a judgement call. | 0-2 |
| Key events captured | Major milestones present? | 0-2 |
| People captured | Significant contacts in people.json with first_contact and frequency? | 0-2 |
| Emotional content | Feelings, decisions included? | 0-2 |
| Historical context | Period context added? | 0-2 |

**Source-mix check (MANDATORY — this is the only check that sees an unused source).**

Coverage (2D) compares milestone *count* against source *volume*. It is blind to source *mix*: a period can be saturated with milestones from one corpus, score 🟠 OVER, and cite another available corpus zero times. An OVER verdict then reads as "extracted too much" while a whole source sits unread, and no coverage tier will ever say so.

**Run the citation floor first — it is the mechanical instrument, and it is per month.**

```bash
# smoke: skip (<SCOPE> is a per-session placeholder; the runnable form is quality-gates E24)
python3 scripts/backfill_wave.py worklist --scope <SCOPE> --gate            # narrow scope
python3 scripts/backfill_wave.py worklist --scope all --sample --gate       # scope `all`
```

`<SCOPE>` is the command's own scope argument verbatim (`2018`, `2018-Q4`, `2012-2013`, `all`). For each month it computes the share of that month's milestones whose `source` names the month's **driver** — the signal `coverage.py` used to set the month's expected count — and reports every month below the 55% floor. Thresholds stay file-wide medians whatever the scope; `--scope` narrows what is reported, never the line.

**Scope `all` takes a random sample and fixes only the draw.** `all` inherits the file's entire citation backlog, which no single run can repair, so it is graded on `--sample`: a seeded random draw of `round(sqrt(failing))` of the failing months. Everything outside the draw is **deferred, counted and reported** — never silently dropped. Pass an explicit `--sample N` to set the run's size deliberately; one month is one agent.

**Record the seed and the drawn months in the Phase 3 report**, exactly as Phase 1.2 requires for the milestone sample. A draw nobody can reconstruct cannot be audited, and the post-fix re-check needs the list.

A month under 20% means the corpus that carried that month was never opened. That is underreporting at the source level, and it is invisible to the sample in Phase 1 by construction: a milestone drawn from such a month is individually correct — right date, real quote, accurate citation — while its month's dominant corpus went unread. No per-milestone check can see a per-month absence.

**The remedy is extraction, not a `source` string edit.** These months hold events the cited corpus does not contain, so rewriting provenance would make the number go green over the same gap.

**The repair belongs to `/extract`, not here** — gate E24 owns it, and a below-floor month is reported by this command rather than fixed by it. Reading a month's dominant corpus and writing the milestones it turns out to hold is extraction, whatever command noticed the gap; doing it inside a validation run makes the run an extraction job several times the size of its own sample. Report the failing months and their count as a `completeness_issues` entry, and hand them to `/extract`.

Then, for context on which corpus is missing, tabulate the share of milestones citing each source token against the source volume actually available that year:

```bash
python3 - <<'EOF'
import json, sqlite3, collections
import sys
sys.path.insert(0, 'scripts')
import paths
ms = json.load(open(paths.HISTORY))['milestones']
per_year = collections.defaultdict(collections.Counter)
totals = collections.Counter()
for m in ms:
    y = (m.get('date') or '').lstrip('~')[:4]
    if not y.isdigit(): continue
    totals[y] += 1
    for part in (m.get('source') or '').replace(';', ',').replace('+', ',').split(','):
        part = part.strip().lower()
        if part: per_year[y][part] += 1
print(f"{'year':6s} {'total':>6s}  " + "  ".join(f"{s:>9s}" for s in
      ('emails','telegram','calendar','notes','social','drive','timeline')))
for y in sorted(totals):
    c = per_year[y]
    print(f"{y:6s} {totals[y]:6d}  " + "  ".join(f"{c[s]:9d}" for s in
          ('emails','telegram','calendar','notes','social','drive','timeline')))
EOF
```

Then, for each source showing **0 milestones in a year, or a share that has collapsed by more than half against that source's own prior-year share**, confirm whether the source actually holds data for that year before accepting the gap. Local corpora answer directly:

```bash
sqlite3 sources/social.db "SELECT substr(created_date,1,4) y, COUNT(*) FROM posts GROUP BY y"
sqlite3 sources/notes.db  "SELECT source, substr(created_date,1,4) y, COUNT(*) FROM notes GROUP BY source, y"
```

Google Calendar has no local corpus, so its volume can only be established by pulling it. **A calendar column of 0 is never self-explanatory** — pull one quarter of the affected period and count tier-A candidates before deciding whether the gap is real:

```bash
# smoke: skip (needs <saved_gcal_result_file> from a prior MCP call)
python3 _meta/scripts/calendar_filter.py --events <saved_gcal_result_file> --people "$(python3 scripts/paths.py --profile)/people.json" --stats
```

Scoring: **0/2** if any in-scope month sits under 20% citation, or a source with confirmed data for a period contributes zero milestones across two or more consecutive years; **1/2** if in-scope months sit below the 55% citation floor but none under 20%, or a source's share has collapsed but is non-zero; **2/2** if `worklist --gate` reports no failing month in scope and every source with data is represented in proportion to its volume. A source-mix gap is a `completeness_issues` entry and routes to Phase 4 via the fix table. A below-floor month is also a `completeness_issues` entry, but its fix is an `/extract` run under E24 — record it with its citation share so the hand-off carries the evidence.

**REQUIRED: Show per-sub-score breakdown:**
```
Completeness: 7.5/10
  - All sources used: 1.5/2 (notes.db underutilized)
  - Key events: 2/2
  - People captured: 1.5/2 (missing frequency for 3 people)
  - Emotional content: 1.5/2
  - Historical context: 1/2 (only 22 of ~50 milestones have context)
```

**Additional check: People (old) transfer**
- Verify at least 3 entries from the Drive "People (old)" Sheet (`<people-snapshot-sheet-id>`) transferred to people.json
- Check first_contact dates were preserved

```bash
# smoke: skip (illustrative — MCP call plus a placeholder name, no rows to expect)
# Example verification: fetch the Drive Sheet via MCP
# Read: mcp_read_file_content(fileId="<people-snapshot-sheet-id>")
# Pick 3 names from the first 5 rows, then verify each exists in people.json:
jq -r '.people[] | select(.name | test("Name"; "i")) | "\(.name): \(.first_contact)"' "$(python3 scripts/paths.py --profile)/people.json"
```

**social.db cross-reference (Twitter/FB/IG/VK):**
All four platforms live in `sources/social.db`. Use SQL for validation spot-checks:
```bash
# Count content per source/type for a year
sqlite3 sources/social.db "SELECT source, type, COUNT(*) FROM posts WHERE created_date LIKE '2020%' GROUP BY source, type"

# DMs with a specific person: thread_id is a stable numeric/slug identifier, NOT
# the person's display name. Resolve it in two steps:
#   1. Find candidate thread_ids by matching the sender column (for non-user sides)
sqlite3 sources/social.db "SELECT DISTINCT source, thread_id, sender FROM posts WHERE type='dm' AND sender LIKE '%Firstname Lastname%'"
#   2. Pull the full thread once you have the id(s)
sqlite3 sources/social.db "SELECT created_date, sender, substr(content,1,120) FROM posts WHERE thread_id = '<id-from-step-1>' ORDER BY created_date"

# Verify a source_text quote came from social.db.
# For Russian, do NOT use lower() — it folds ASCII only. Match a mid-sentence fragment
# that skips the leading capital (see the Cyrillic-safe matching section above).
sqlite3 sources/social.db "SELECT source, created_date, content FROM posts WHERE content LIKE '%uote fragment%'"
```

**Google Calendar cross-reference (via MCP + filter script):**
Use `gcal_list_events` with `timeMin`/`timeMax` for the scope, `timeZone` set to the calendar's own IANA zone, `maxResults: 250`, then pipe through the filter to get tier-A candidates. Do NOT hand-filter — the script encodes the noise rules, scoring, and people cross-reference.

```bash
# smoke: skip (needs <saved_gcal_result_file> from a prior MCP call)
# Validation cross-reference: list events for a period and count tier-A candidates
python3 _meta/scripts/calendar_filter.py \
  --events <saved_gcal_result_file> \
  --people "$(python3 scripts/paths.py --profile)/people.json" \
  --stats

# For targeted search (e.g., find a specific concert/meeting):
# Call gcal_list_events(q="concert", timeMin=..., timeMax=...) directly. Small
# targeted result sets return inline; if the MCP wrapper still saves to a file
# (it does this for any oversized response), pipe that file through calendar_filter.py
# the same way as a bulk quarterly pull.
```

During validation, use this to:
- Spot-check whether calendar events in the scope are represented in `history.json` (recall check)
- Estimate the dropped-event delta if existing milestones use older/stricter filter rules
- Identify specific dates worth verifying against extracted source_text

**Output:** `completeness_score: X/10`, `completeness_breakdown: {...}`, `completeness_issues: [...]`

---

### Check 2C: Adherence (max 14 pts → normalized to 10)

| Check | Method | Score |
|-------|--------|-------|
| Email bodies read | Body quotes in milestones? | 0-2 |
| WebSearch performed | quarterly_context entries exist? | 0-2 |
| Source-language WebSearch | Non-English entities searched in their own language? **DOCUMENT**: run 1+ WebSearch in a source language during validation session to verify context accuracy | 0-2 |
| Conflicts resolved | Timestamps on conflicting info? | 0-2 |
| Duplicates merged | No duplicate people **by identity key**, not by name — see below | 0-2 |
| Cross-references | people_involved, source, and shared_events fields populated? | 0-2 |
| **verification_level appropriate** | HIGH claims have 2+ sources? MEDIUM/LOW correctly classified? | 0-2 |

**MANDATORY: Verify verification_level appropriateness**
- Every milestone should have `verification_level` (HIGH/MEDIUM/LOW/UNVERIFIED)
- For 3+ HIGH-level milestones, verify they have 2+ sources OR direct timestamped quote
- Flag milestones with inflated verification_level (e.g., HIGH with only Timeline source)

**MANDATORY: Identity-key integrity — run over the WHOLE file, never sampled.**

People are identified by keys, not names (`docs/people-schema.md` → Identity Precedence:
`telegram_id` → `emails` → `phones` → name → variants → fuzzy). Name-based duplicate
checking cannot see the most damaging defect: a **wrong-but-present identity key on a
correctly-named entry**. It passes E11, and it then corrupts every `/extract` match and
every `frequency` recompute downstream.

```bash
# smoke: allow-nonzero (--strict is a gate; exit 1 is a live defect verdict, not a broken snippet)
python3 scripts/identity_check.py            # C1-C4 report
python3 scripts/identity_check.py --strict   # exit 1 on any C1-C3 defect
```

| Check | Defect | Action |
|-------|--------|--------|
| C1 | Cross-entry collision — one key on two entries | Fix in Phase 4: decide which entry owns it, or merge |
| C2 | `telegram_id` whose modal telegram `from_name` matches neither `name` nor any `name_variants` | Fix in Phase 4: re-resolve the id from the 1:1 chat, then **recompute `frequency`** — the old value was counted off the wrong person |
| C3 | Orphan `telegram_id` (0 messages in telegram.db) | Fix in Phase 4: re-resolve or null it out |
| C5 | `dunbar_layer` implausible for the id's lifetime volume | Fix in Phase 4: the id almost certainly points at the wrong person — re-resolve, then recompute `frequency` and re-derive the layer |
| C4 | Intra-entry duplicate email/phone (format variants) | Hygiene — run `python3 scripts/normalize_contacts.py --apply` (lossless; leaves anything ambiguous untouched and reported). Do not block the score. |

C2 compares against **every** display name the id has used, not just the modal one — a
person may post mostly under a nickname and rarely under their full name. That is
legitimate, not a defect.

**C5 is the load-bearing check.** When a wrong id is merged in by name, the other person's
label typically lands in `name_variants` too, so C2 passes. Volume is the tell: an entry in
an inner layer whose id has a handful of lifetime messages is pointing at someone else —
typically a near-namesake or a one-time cold contact — and everything derived from that id
is wrong with it. `frequency` was counted off the wrong person, `last_contact` came from
their message, and any read of the relationship built on those numbers inherits the error.
A name-based check cannot see any of this, and a high combined score does not rule it out.

**MANDATORY: Verify shared_events bidirectionality**
For at least 3 milestones with people_involved, check that corresponding people.json entries carry the milestone's **`id`** in their shared_events array. `shared_events` holds milestone ids in `{date}_{event_slug}` form (`docs/history-schema.md`, `docs/people-schema.md`) — **a bare date is a `REF_DANGLING` defect, not a pass**. A single date routinely carries several milestones, so a bare date cannot say which event is meant. Example check:
```bash
# smoke: skip (illustrative — a sample milestone id and a sample person's name)
P=$(python3 scripts/paths.py --profile)
# Milestone id 2018-01-08_started_organizing_concert has
# people_involved: ["Nina Kovaleva", "Glasha Linz", "Marek Halvorsen"]
# so each of those entries must carry that exact id in shared_events:
jq -r '.people[]|select(.name=="Glasha Linz")|.shared_events[]|select(startswith("2018-01-08"))' "$P/people.json"
# The reverse direction, for a whole entry at once:
jq -r '.people[]|select(.name=="Glasha Linz")|.shared_events[]' "$P/people.json"
```

**MANDATORY: Verify people_involved population ratio**
Target: >40% of relationship/family milestones should have people_involved populated. Run this query and report the ratio:
```bash
python3 << 'EOF'
import json
import sys
sys.path.insert(0, 'scripts')
import paths
with open(paths.HISTORY) as f:
    data = json.load(f)
rel_fam = [m for m in data['milestones'] if m.get('category') in ('relationship', 'family')]
with_people = [m for m in rel_fam if m.get('people_involved') and len(m['people_involved']) > 0]
ratio = len(with_people) / len(rel_fam) * 100 if rel_fam else 0
print(f"people_involved ratio: {len(with_people)}/{len(rel_fam)} = {ratio:.1f}% (target: >40%)")
print("PASS" if ratio > 40 else "FAIL - needs remediation")
EOF
```

**MANDATORY: Verify frequency field for sampled people**
For people.json entries being validated, check that `frequency` field exists and reflects actual message counts from sources.

```sql
-- Verify frequency against actual counts (example for Nikita)
-- CRITICAL: Use LAST 12 MONTHS from current date, NOT 24 months or all-time!
-- If today is 2026-01-08, use: date >= '2025-01-08'
-- If today is 2026-03-15, use: date >= '2025-03-15'

-- Telegram (preferred). Use EVERY id on the entry — `telegram_id` plus every entry in
-- `telegram_ids`. A person can hold several accounts, and counting the primary alone
-- undercounts frequency and can read a still-active person as dormant.
SELECT COUNT(*) FROM messages WHERE from_user_id IN ([telegram_id], [telegram_ids...])
  AND date >= date('now', '-1 year');
-- Example: Ngozi Okonkwo, one account (700100001):
SELECT COUNT(*) FROM messages WHERE from_user_id IN (700100001) AND date >= '2025-01-06';
-- Example: Iryna Sobol, two accounts (700200002 primary, 700200003 alternate):
SELECT COUNT(*) FROM messages WHERE from_user_id IN (700200002, 700200003) AND date >= '2025-09-12';

-- Compare to people.json frequency value - must match 12-month count
```

**MANDATORY: Cross-reference contacts.csv for people enrichment**
For sampled people.json entries, check if they exist in `sources/contacts.csv` and have additional data (phones, birthday, organization) not yet captured.

**Match by identity key first, name only as fallback** — contacts.csv name spellings drift
from people.json (transliterations, maiden names), so a name grep both misses real matches
and hits the wrong person when first names collide:
```bash
# smoke: skip (placeholder email/phone/name — substitute the sampled person's real keys)
# 1. by email (strongest key available in contacts.csv)
grep -i -F "person@example.com" sources/contacts.csv
# 2. by phone — last 10 digits, format-agnostic (+1 650 555-0142 == +0016505550142)
grep -oE '[0-9()+ .-]{10,}' sources/contacts.csv | tr -cd '0-9\n' | grep -E '6505550142$'
# 3. name, ONLY if 1 and 2 miss
grep -i "person_name" sources/contacts.csv
# Then: check if phones/birthday exist in CSV but missing in people.json
```

**Output:** `adherence_score: X/14`, `adherence_normalized: X/10`, `adherence_issues: [...]`

---

### Check 2D: Coverage Analysis

**Use weighted extraction ratio** (see `.claude/rules/extraction-standards.md`):

```sql
-- Count source units per year
SELECT strftime('%Y', date_parsed) as year, COUNT(*) as emails FROM emails WHERE date_parsed >= '[start]' AND date_parsed < '[end]' GROUP BY year;
SELECT strftime('%Y', date) as year, COUNT(*) as msgs FROM messages WHERE date >= '[start]' AND date < '[end]' GROUP BY year;
-- Also count: notes (notes.db), timeline entries, social.db posts/dms per source
-- Calendar events: use Google Calendar MCP (gcal_list_events with timeMin/timeMax) instead of local files
```

Calculate expected milestones using formula in `.claude/rules/extraction-standards.md`.

| Year | Expected | Actual | Coverage | Status |
|------|----------|--------|----------|--------|
| YYYY | N | N | XX% | per tiers |

**Coverage Tiers:** See `.claude/rules/extraction-standards.md`

**The pre-digital window is ungraded, and it ends at the first email in `emails.db`, not at a fixed year.** Every quarter before that row carries no expected signal, so `coverage.py` reports it ⚪ PRE_DIGITAL with an em dash — read as "no verdict", never as 0 — or EMPTY where it also holds no milestones, and gate E6 SKIPs it. Name the boundary from the source rather than from a literal: `SELECT MIN(date_parsed) FROM emails` is the line. No mechanical floor exists before it.

Review those years by hand against the sources that do cover them — per the era table — and report any year whose milestone count is implausible for the source material available, as a `coverage_issues` entry. **Check the Timeline actually covers the year before accepting a `timeline` citation for it:** the Doc carries year headers only for years the user wrote up, so a milestone citing `timeline` for a year with no header is a fabricated provenance, not a thin one. An entry inferred from two real anchors is `user-memory` with the inference stated, never a quotation attributed to a document that does not contain it.

**Coverage sees volume, not mix.** A period can score 🟢 GREEN or 🟠 OVER on milestone count while an entire available source contributes nothing to it. That gap is invisible here by construction and is caught only by the source-mix check in 2B — read the two together, and never treat an OVER verdict as evidence that a period is fully mined.

**Output:** `coverage_table: [...]`, `thin_years: [...]`, `extraction_ratios: {...}`

---

## PHASE 3: ANALYZE & REPORT

### 3.1 Collect All Findings

Gather outputs from all parallel checks:
- `correctness_score`, `correctness_issues`
- `completeness_score`, `completeness_breakdown`, `completeness_issues`
- `adherence_score`, `adherence_normalized`, `adherence_issues`
- `coverage_table`, `thin_years`, `borderline_years`

### 3.2 Calculate Combined Score

**Combined Score Formula and Rating Scale:** See `.claude/rules/rating-scale.md`

### 3.3 Generate Report

**Report Template:**
```
## Validation: [SCOPE]

**Scores:** Correctness X/10 | Completeness X/10 | Adherence X/10 | **Combined: X/10**

**Status:** PASS / NEEDS WORK (Target: 8/10)

### Sample Verification (N/N correct):
- [Record]: [date] - [source match Y/N]
- ...

### Completeness Breakdown:
- All sources used: X/2
- Key events: X/2
- People captured: X/2
- Emotional content: X/2
- Historical context: X/2

### Coverage Analysis:
| Year | Emails | Milestones | Ratio | Status |
|------|--------|------------|-------|--------|
| YYYY | N | N | 1:X | OK/THIN |

### All Issues Found:
1. [issue from correctness]
2. [issue from completeness]
3. [issue from adherence]
4. [thin year from coverage]
...
```

---

## PHASE 4: FIX & REVALIDATE

### 4.1 Fix Identified Issues

**Process all issues by category:**

| Issue Type | Fix Action |
|------------|------------|
| Incorrect dates | Update with correct date + source reference |
| Missing people | Add to people.json with **`dunbar_layer`**, first_contact and frequency. `dunbar_layer` is required first among `docs/people-schema.md`'s required fields, and `/fix-structure`'s MISSING_FIELD default table has no default for it — so an entry written without it is schema-invalid and cannot be auto-repaired one command later. Derive the layer from the recomputed frequency; anything landing at `support_5` or `sympathy_15` is **flagged for user review, never auto-assigned** — those two layers are judgements about closeness, not message counts |
| Missing events | Add to history.json with source field |
| Duplicates | Merge entries |
| Missing context | WebSearch and add to quarterly_context |
| Thin years | Query all sources, add milestones (see `.claude/rules/extraction-standards.md` for thresholds) |
| Borderline years | Review top sources, add 2-3 if gaps obvious |
| **Source-mix gap** | Back-fill the unused source for the affected years — see "Source back-fill process" below. Triggered by 2B's source-mix check, **independently of any coverage tier**: an OVER year can still have a source it never touched, and the thin-year path will never reach it |
| **Below-floor citation month** | **Not fixed here.** Record it in the report with its citation share and driver, and hand it to `/extract`, which owns gate E24 and the per-month back-fill. Never close one by editing `source` strings: the driver holds events the cited corpus does not, so a provenance edit greens the number over the same gap |
| **Unreachable source registry entry** | A `docs/sources.md` entry whose file no longer resolves invalidates every milestone citing it. Re-locate or re-export the file and update the ID, or mark the source lost and re-cite the affected milestones against a live source. Count the milestones citing it first — this is never a one-milestone fix |
| Missing shared_events | Update people.json entries |
| **Identity-key defect (C1/C2/C3)** | Re-resolve the key from source (1:1 chat `from_user_id`, email header, contact vCard), then **recompute `frequency`** — a wrong key means the old count came from the wrong person. Re-check the `dunbar_layer`, which was derived from that count. |
| **Frequency schema mismatch** | Recalculate from last 12 months of telegram.db/emails.db |
| **verification_level inflation** | Downgrade HIGH→MEDIUM only where a milestone is single-source **and** its `source_text` carries no direct timestamped DB citation (rowid, telegram message id, Gmail message id). `.claude/rules/extraction-standards.md` is the authority and its table reads "HIGH — 2+ sources confirm **OR** direct timestamped quote from DB", so a single-source milestone quoting a timestamped row is correctly HIGH and must not be demoted. Never bulk-downgrade on the single-source property alone: a blanket `python3` sweep would corrupt them. Timeline-only HIGH is the unambiguous inflation case — `timeline` is user-authored and can never be HIGH. |

**IMPORTANT: Flagging ≠ fixing.** Every issue identified must be fixed in the current session.

**MANDATORY: Phase 4 completeness cross-check.** Before finalizing, enumerate ALL issues found in Phase 2 checks (2A-2D) and verify each one appears either in the fixes list OR in an explicit deferral list. Count: issues found vs issues addressed. If counts don't match, find the gap.

**Thin year fix process:**
1. Query all sources for the year:
   - Emails: `SELECT sender, COUNT(*) FROM emails WHERE date_parsed LIKE 'YYYY%' GROUP BY sender ORDER BY 2 DESC LIMIT 10`
   - Telegram: `SELECT chat_name, COUNT(*) FROM messages WHERE date LIKE 'YYYY%' GROUP BY chat_name ORDER BY 2 DESC LIMIT 10`
   - Timeline (Drive MCP): `read_file_content` on Timeline Doc/Sheet IDs (see `docs/sources.md` Drive registry)
   - Goals documents in the Drive registry, if any
   - social.db (`SELECT source, type, COUNT(*) FROM posts WHERE created_date LIKE 'YYYY%' GROUP BY source, type`) for Twitter/FB/IG/VK era signals
   - Google Calendar: `gcal_list_events` per quarter → `_meta/scripts/calendar_filter.py --min-tier A` (returns schema-compliant milestone candidates ready for dedup against existing entries)
2. Identify key relationships/events missing from each source
3. Add milestones until coverage reaches acceptable threshold (see `.claude/rules/extraction-standards.md`)
4. Re-calculate weighted ratio and confirm improvement

**Source back-fill process** (for a source-mix gap — a source that holds data for a period but contributes no milestones to it):

1. Establish the source's real volume for the period. Local corpora answer by query; Google Calendar has no local corpus and must be pulled per quarter via `gcal_list_events`.
2. Convert to candidates. For calendar: `python3 _meta/scripts/calendar_filter.py --events <saved_file> --people "$(python3 scripts/paths.py --profile)/people.json" --min-tier A`, which emits schema-compliant milestone candidates with `source: "calendar"` already set.
3. Dedup against `history.json` before writing — `python3 scripts/milestone_match.py < candidates.json`, plus `python3 scripts/milestone_overlap.py`, which catches the cross-source collisions string similarity structurally cannot (two write-ups of one event from two corpora routinely score below 0.3).
4. **Where the event is already recorded from another corpus, append the source token to the existing milestone's compound `source` — do not write a second milestone.** A source-mix gap is often a provenance gap rather than a missing event, and back-filling it as new entries manufactures duplicates.
5. Re-run the 2B source-mix table and confirm the source's share now tracks its volume.

**Coverage ratio is the wrong instrument for this fix and must not be used to close it.** Adding milestones to a period that already scores 🟠 OVER pushes the ratio further out while correcting a real gap. Judge the back-fill by the source-mix table, not by the tier.

**Citation back-fill process — moved.** A month below the citation floor is repaired by `/extract` under gate E24, not here. Record it in the report with its driver and citation share and hand it over; see `.claude/skills/extract/SKILL.md` → Citation back-fill.

### 4.2 Quality Gate Check

**Target: 8/10 combined score**

Recompute all scores from scratch after fixes.

If score ≥ 8/10: **PASS** - validation complete.

If score < 8/10: Proceed to 4.3.

### 4.3 Re-run Validation (if needed)

If combined score < 8/10, repeat Phase 2-4 on affected areas.

---

## PHASE 5: QUALITY GATES

Run V1-V13 from `.claude/rules/quality-gates.md`. Replace placeholders with session values.
All 13 gates must PASS. If any FAIL, return to Phase 4 and fix.

V11 (identity-key integrity, `python3 scripts/identity_check.py --strict`) is whole-file
and mechanical — it does not depend on the Phase-1 sample and must be run every session.

V12 (cross-reference resolvability) is likewise whole-file and mechanical — it re-checks
every `people_involved` → people.json and `shared_events` → milestone `id` reference across
the entire file, so it is independent of the Phase-1 sample and independent of scope. A
V12 failure means `/fix-structure` was skipped or its Check 2F fixes were not applied;
run it and re-run the gate rather than deferring.

V13 (sampled-citation verification) is the mechanical half of Check 2A's `source_text`
axis, run over the whole Phase-1 sample:

```bash
# smoke: allow-nonzero (reports a live verdict; exit 1 is the finding, not a broken snippet)
python3 scripts/sample_citations.py --ids /tmp/vd_sample_ids.json
```

It fails on a sampled milestone whose citation names a row that is wrong or absent.
It also counts, separately and without failing on them, the sampled milestones whose
citation names a corpus but **no row** — provenance that looks checkable and is not.
Report that count: a sample can be 100% verified on the citations that name a row
while most of it names none.

Per-month citation coverage is gate **E24**, owned by `/extract`. This command reports
below-floor months; it does not repair them.

---

## Validation by Period

See `eras.md` in the corpus directory for source availability.

---

## DO NOT

1. Cherry-pick samples — use random selection only
2. Verify emails by subject only — always include `substr(body, 1, 500)`
3. Trust Timeline (Drive Docs/Sheets) as independent verification — it's user input
4. Skip pre-email era samples when scope includes pre-email years
5. Accept 100% pass rate — finding zero issues is suspicious
6. Skip people.json verification (first_contact, frequency, shared_events)
7. Defer issues — fix everything in Phase 4
8. Inflate post-fix scores for dimensions not addressed by fixes
9. Verify only a subset of samples — check ALL
10. Add people without searching existing entries first — search by identity key (`telegram_id` → `emails` → `phones`) BEFORE name; see `docs/people-schema.md` → Identity Precedence
11. Judge people-duplication by name alone — a wrong identity key on a correctly-named entry passes every name check; run `scripts/identity_check.py`
12. Trust a `frequency` value without confirming the `telegram_id` it was counted from actually belongs to that person
