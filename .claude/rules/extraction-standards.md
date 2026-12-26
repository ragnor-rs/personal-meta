# Extraction Quality Standards

**Single source of truth for extraction depth, verification levels, and source requirements.**

## Verification Levels

Every milestone MUST have a `verification_level`:

| Level | Criteria | Trust |
|-------|----------|-------|
| **HIGH** | 2+ sources confirm OR direct timestamped quote from DB | Can cite without caveat |
| **MEDIUM** | Single source, explicit clear evidence | Reliable but note source |
| **LOW** | Single source, inferred from context | Use with caution |
| **UNVERIFIED** | Timeline-only, no database confirmation | Flag for user verification |

## Source Text Requirement

Every milestone MUST have `source_text` with verbatim quote (max 300 chars).

**Format:** Include source reference in parentheses:
```
source_text: "Welcome to the team! Your start date is March 15." (emails.db:rowid=12345)
source_text: "Graduated university with honors" (Timeline Doc: graduation section)
```

**The cap is measured on the whole field**, trailing source-reference parenthetical included — that is how gate E1 measures it, and it is the only reading that needs no parsing of the suffix. The suffix is typically ~25 characters, so the effective quote budget is a little under the stated figure; that is the intended reading, not an oversight.

**This heading is the single source of truth for the figure.** It is restated in `docs/history-schema.md` → Milestones, `.claude/rules/quality-gates.md` → E1, `/extract`, `/validate-data`, `/fix-structure`, and as `SOURCE_TEXT_CAP` in `scripts/extract_gates.py`. Those are copies: `scripts/enum_drift.py` reads the number from here and fails (D4) on any that disagrees, so the figure cannot be changed in one place only.

**The cap is a bound on an excerpt, not on evidence.** It exists so `source_text` stays the decisive line rather than a pasted transcript — the only mechanical pressure toward quoting selectively. It is therefore set above where honest quotes fall, not at the longest quote on file: a cap fitted to the current maximum is a high-water mark that cannot bite, and re-binds the moment a longer message is quoted.

Over-cap entries are **surfaced, never auto-truncated** — cutting a verbatim quote destroys the evidence the milestone rests on, so shortening one is a human decision taken quote by quote.

## Extraction Ratio Formula

One formula, multi-signal, for every era. `max()` selects whichever signal dominates the period, so no era-specific switch is needed.

```
expected = max(
    emails / weight,              # corpus.toml: email_weights
    telegram_active_days * k,     # corpus.toml: telegram_day_weight
    notes_count,                  # 1:1 when notes-heavy
    calendar_filtered_count,      # optional, from calendar_filter.py output
)

weight(emails) = first email_weights entry whose threshold exceeds the annual count,
                 else email_weight_max

ratio = actual_milestones / expected
```

**No timeline term.** Timelines are Google Drive documents with no local DB, so `coverage.py` has no timeline collector and cannot have one. The formula above is exactly what the tool implements — anything stated here that the tool does not compute is a second, phantom formula, and the mechanical gate (quality-gates E6) is driven by the tool.

**Email weight** scales with volume — more emails = more noise (newsletters, notifications).

**Telegram days, not telegram messages.** Message volume scales with group chats and reactions, not with life events. Days-with-activity is event-shaped: a day with traffic is a candidate milestone-producing day.

### Calibration

The weights are corpus settings (`corpus.toml` in the corpus directory, `python3 scripts/paths.py --corpus`), not engine constants, and no figure computed from a corpus is written in this repository. Re-derive with:

```bash
python3 scripts/coverage.py --by-year
```

Never fit a weight to actual milestone counts: `expected` would be fitted to `actual` and every year would score 100% by construction. Read the ratio as a relative signal, not an absolute one.

**Pre-digital years** (before the first email): no expected count. Use milestone minimums only. `coverage.py` reports these rows as ⚪ PRE_DIGITAL and E6 SKIPs them.

**Tool:** Run `python3 scripts/coverage.py [--by-year|--by-month|--year YYYY|--from-year YYYY --to-year YYYY|--from-date YYYY-MM-DD --to-date YYYY-MM-DD]` to compute the table mechanically. Default output is per-quarter so partial-year data and intra-year dips surface naturally instead of being averaged away. `--by-month` narrows the bucket further, which is what separates a thin stretch from a thin year: a multi-month trough inside a year that scores GREEN is invisible at every wider width. A milestone dated `YYYY-QN` is too coarse to place in a month and falls to that year's `YYYY-??` vague bucket rather than an invented month. `--from-date/--to-date` scores an arbitrary window: without it a short top-up extraction is pooled with every milestone already banked in the enclosing quarter, and the window's own coverage can never be seen. `--self-check` runs the module's regression assertions.

## Extraction Ratio Thresholds

| Coverage | Tier | Terminology | Action |
|----------|------|-------------|--------|
| ≥150% | 🟠 OVER | **Over-extracted** | Over-extracted or window mismatch — investigate before accepting |
| 80-149% | 🟢 GREEN | Good | Good extraction |
| 50-79% | 🟡 YELLOW | **Borderline** | Acceptable, review if time permits |
| <50% | 🔴 RED | **Thin** | Needs work, investigate gaps |

**Terminology:**
- **Over-extracted years** = OVER tier (≥150% coverage)
- **Thin years** = RED tier (<50% coverage)
- **Borderline years** = YELLOW tier (50-79% coverage)

**The band is two-sided.** A floor-only threshold scores any ratio above 100% as GREEN, so nothing surfaces an over-extraction or a window mismatch. OVER starts at 150% so that ordinary high-variance years (130-140%) are not flagged.

**Note:** 80-149% is healthy variance. Don't chase exact 100%. Different years have different signal density — early email years may legitimately exceed 100%, telegram-heavy years may be lower. These three thresholds are defined once, in `scripts/coverage.py` (`GREEN_THRESHOLD`, `YELLOW_THRESHOLD`, `OVER_THRESHOLD`), and mirrored here and in quality-gates E6.

## Era Reference

Which sources cover which years is recorded in `eras.md` in the corpus directory (`python3 scripts/paths.py --corpus`).

The formula auto-selects the dominant signal via `max()` — no era-specific
manual switches needed. The `coverage.py` script reports which signal drove
each row (DRIVER column) so era transitions are visible.

## Milestone Unit

**One milestone is one change** — a decision taken, an event that happened, a state that shifted: what the subject does, believes, owns, feels, or who they are connected to. The unit is the change itself, never the artifact that evidences it, and never the work done inside an arrangement that already has a milestone of its own.

Every other rule on this page counts milestones. None of them means anything unless a milestone is the same size in one year as in another: a coverage ratio, an emotional-content share and a milestone total all compare incomparable things the moment the unit drifts. This heading is what makes those counts commensurable, so it binds before the ratio does.

**Two tests, in this order:**

1. **Change test — say what is different afterwards.** If the sentence has to name an activity instead of a difference ("billed 5h on X", "replied about Y", "booked Z", "sent the invoice"), it is execution inside an engagement that is already recorded, not a milestone. A ledger row or a calendar block proves money moved or a slot was held; neither proves an event happened.
2. **Recall test — worth knowing a year later, without the surrounding thread.** A step that only makes sense as part of a chain belongs inside that chain's milestone, as `impact` or `source_text`, not beside it as a peer.

**The band is two-sided**, because grain fails in both directions and only one of them looks like laziness:

| Failure | Shape | Rule |
|---------|-------|------|
| **Too fine** | Several entries for one change on one day — each task in a sprint, each message in a negotiation, each leg of one booking | One change, one milestone. Fold the thread into it and quote the decisive line in `source_text` |
| **Too coarse** | One entry standing for weeks — a whole trip, a whole job, a whole illness | An episode running longer than about a week gets its start, its turning points and its end. One entry for all of it is a summary, not a milestone |

**Calibration is mechanical, and no number for it is written here.** Run `python3 scripts/density_audit.py`: it reports, per month, **grain** (milestones per distinct milestone-day) and **capture** (share of source-active days represented at all), each scored against the median of the same era. A month whose grain runs far above its era's median was written at task level; a month whose capture runs far below it was written at highlight level. Both are defects, and a coverage ratio sitting in band conceals either one — which is why the ratio is not the check for this.

## Extraction Focus

| Extract | Skip | Flag |
|---------|------|------|
| Decisions and reasoning | Routine logistics | Same person, different names |
| Emotional states | Spam, notifications | Contradictory info |
| Relationship dynamics | Single-word responses | Ambiguous significance |
| Goals and outcomes | Forwarded content | Unclear date/context |
| Beliefs, values | Work performed under a recorded engagement | |
| Recurring patterns | Payments, bookings and confirmations on their own | |

## Emotional Content Requirement

At least 10% of milestones must contain emotional content. This heading owns the **rule**; it does not own the words. The stem list is installation data — each stem earns its place by colliding with something in a particular corpus — so it lives in `vocab/emotional.toml`, which is not published. `vocab/emotional.example.toml` is the starter a fresh clone falls back to, and `scripts/emotional_keywords.py` owns the matching for every checker.

**The floor applies only to a scope of 10 milestones or more.** The cheapest way to satisfy a 10% floor is a single affect-bearing milestone, which is `100/N` percent of the scope — above 10% for every N below 10, and exactly 10% at N=10. Applied to a 1-milestone year the floor therefore demands 100%, which is not the rule this heading states. A scope below the minimum is reported with its count and **not scored**; judge it against the enclosing era, where the pooled share is a meaningful number. `EMOTIONAL_MIN_N` in `scripts/extract_gates.py` mirrors the figure, and gate E10 emits SKIP rather than PASS so a waived verdict is never mistaken for a met one.

This is the same reasoning `.claude/rules/quality-gates.md` E9 applies to a quarter that does not exist yet: a gate that cannot be satisfied by conforming data is not measuring conformance.


**Matching rules:** stems are anchored at a word start, never mid-word, so "danger" does not match `anger`. Suffixes are free (`frustrat` covers frustrated/frustration). A stem that a word-start anchor cannot disambiguate carries a `negative_suffix` entry — `numb` excludes "number", `страх` excludes "страхование". The scanned fields are set in the vocabulary and default to `event` + `impact` + `source_text`: `source_text` is the most affect-dense field and is often the only place the feeling is stated.

**The gate reports which vocabulary it used.** A scope scored against the thin starter and one scored against a tuned list produce the same shape of verdict and very different numbers, so E10 prints `tuned` or `example` beside the count rather than leaving it to be assumed.

**A list must be bilingual wherever the corpus is.** `source_text` keeps its original language, so an English-only list scores the extractor's own summary prose rather than the affect in the sources — and the summaries are written in English whatever the source said. Stems are chosen to avoid collisions a word-start anchor cannot resolve on its own: in Russian, `горе` is omitted because it matches the surname Горецкий, `надежд` because it matches the name Надежда, `вина` because it is also the genitive of вино, `люб` because it matches любой. `scripts/emotional_keywords.py` carries those cases as self-test negatives, so a vocabulary that reintroduces one fails loudly rather than quietly scoring a logistics milestone as affect.

## WebSearch Requirements

**Non-English entities → search in their own language FIRST** (`languages` in `corpus.toml`):
1. Use that language's script and keywords
2. If an English search returns nothing, ALWAYS try it
3. Document the result **in `impact`**: `VERIFIED: [URL]` or `NOT FOUND (searched EN + source language)`

`impact` and not `source_text`, because `source_text` is capped at 300 characters and that budget belongs to the verbatim quote; a URL appended there pushes honest quotes over a cap E1 refuses to fix by truncation. A milestone whose `source` also names a message corpus is evidenced by the row it cites — the search corroborates the claim rather than carrying it, and the marker records what was checked, not what the milestone rests on.

The requirement binds at extraction time, when the search actually happens. A search run in an earlier session cannot be reconstructed afterwards, so an undocumented one is not repaired by running a fresh search and recording that instead — that would attest to a check nobody performed. Where an older milestone rests on `web-search` alone and no marker exists, judge it on `verification_level` instead.
