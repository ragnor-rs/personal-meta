# Rating Scale

**Single source of truth for scoring criteria used across validation and audit commands.**

## Combined Score Rating

| Score | Rating | Meaning |
|-------|--------|---------|
| 9-10 | Excellent | No action required |
| 8-8.9 | Good | **TARGET** — Minor review optional |
| 7-7.9 | Acceptable | Noticeable gaps but usable |
| 6-6.9 | Needs Work | Significant gaps, review required |
| < 6 | Poor | Re-do required |

**Quality Target: 8/10**

## Validation Scoring (validate-data)

### Correctness (0-2 points each, max 12 → normalized to 10)
1. Date accuracy — Query source DB/file, compare dates
2. Name spelling — Verify against email headers, signatures
3. Event sequence — Check temporal logic (A before B)
4. Quotes accuracy — Compare extracted text to source
5. Relationship claims — Verify connection exists in sources
6. source_text accuracy — Verify verbatim quote matches source

### Completeness (0-2 points each, max 10)
1. All sources used — Check all applicable sources for era
2. Key events captured — Major milestones for period present
3. People captured — Significant contacts with first_contact and frequency
4. Emotional content — Feelings, decisions, not just logistics
5. Historical context — quarterly_context entry exists

### Adherence (0-2 points each, max 14 → normalized to 10)
1. Email bodies read — Quotes from body, not just subject
2. WebSearch performed — Historical context gathered
3. Source-language WebSearch — non-English entities searched in their own language
4. Conflicts resolved — Timestamps on conflicting info
5. Duplicates merged — No same person in multiple entries
6. Cross-references — people_involved, source, shared_events populated
7. verification_level appropriate — HIGH claims have 2+ sources

### Combined Score Formula

```
Correctness_Normalized = Correctness_Raw * 10 / 12
Adherence_Normalized = Adherence_Raw * 10 / 14

Combined = (Correctness_Normalized + Completeness + Adherence_Normalized) / 3
```

## Extraction Standards Reference

For extraction-specific thresholds and minimums, see `.claude/rules/extraction-standards.md`:
- Coverage Tiers
- Extraction Ratio Formula and Thresholds
