# Milestone Categories

**Single source of truth for the 11 research-backed milestone categories.**

## Categories (11)

```
career | relationship | family | health | education | finances | relocation | travel | recreation | personal | context
```

## Category Mapping

| Category | Maps From | Rationale |
|----------|-----------|-----------|
| `career` | career, project, tech, productivity | Work-related |
| `relationship` | relationship, social | Non-family connections |
| `family` | family | Separated from relationships |
| `health` | health, spiritual | Physical + mental wellbeing |
| `education` | education, learning | Formal + informal growth |
| `finances` | finances | Distinct category |
| `relocation` | (new) | Distinct from travel |
| `travel` | travel | Kept — frequent in data |
| `recreation` | recreation, gaming | Lifestyle/hobbies |
| `personal` | personal | Catch-all for identity, misc |
| `context` | context, historical | Background/societal events |

## Usage in Milestones

```yaml
milestones:
  - id: "2019-03-15_started_new_job"
    date: "2019-03-15"
    event: "Started new job at Company X"
    category: "career"        # One of the 11 categories
    impact: "Major career shift"
    source: "emails"          # Canonical enum token, not "emails.db"
    source_text: "Welcome to the team! Your start date is March 15." (emails.db:rowid=12345)
    verification_level: "HIGH"
    people_involved:                       # Person refs — id authoritative, name display-only
      - {id: "p_0042", name: "Ngozi Okonkwo"}
```

See `docs/history-schema.md` for the milestone `id` convention, the `people_involved` ref shape, and the `source` token rules.

## Validation

When validating or auditing, ensure:
- Every milestone has exactly one category from the 11 above
- Categories are lowercase
- No deprecated categories (project, tech, gaming, social, spiritual, learning)
