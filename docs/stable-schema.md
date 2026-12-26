# Stable Profile Schema

**Single source of truth for `profile/stable.json` structure.**

## Overview

| Property | Value |
|----------|-------|
| File | `profile/stable.json` |
| Update frequency | Quarterly or after major insights |
| Load when | Discovery sessions, issue resolution |

## Schema

```yaml
personal:
  full_name: ""
  birth_date: date
  birth_place: ""
  family:
    father: {name, emails: [], work}
    mother: {name, name_latin, notes}
    brother: {name, notes}
    step_sisters: {count, contact, origin, notes}

identity:
  # Big Five / OCEAN - based on NEO-PI-R structure (6 facets per domain)
  # Note: Self-assessment has limitations (social desirability bias, mood effects, limited self-insight)
  # Consider periodic formal assessment (IPIP-NEO-120 or NEO-PI-3) for validation
  big_five:  # Continuous scores 0-100 with facets. Each domain: score, _evidence, facets (exactly 6 numeric facets)
    openness: {score: 0-100, _evidence: "", facets: {imagination, artistic_interests, emotionality, adventurousness, intellect, liberalism}}
    conscientiousness: {score: 0-100, _evidence: "", facets: {self_efficacy, orderliness, dutifulness, achievement_striving, self_discipline, cautiousness}}
    extraversion: {score: 0-100, _evidence: "", facets: {friendliness, gregariousness, assertiveness, activity_level, excitement_seeking, cheerfulness}}
    agreeableness: {score: 0-100, _evidence: "", facets: {trust, morality, altruism, cooperation, modesty, sympathy}}
    neuroticism: {score: 0-100, _evidence: "", facets: {anxiety, anger, depression, self_consciousness, immoderation, vulnerability}}
    # _evidence: Source note for this domain's score — free text, sibling of score and facets
  traits: []
  values_ranked: [{rank: 1-10, value, why_important}]  # Top 10 prioritized values

ikigai:
  love: []           # What you love doing (passion)
  good_at: []        # What you're good at (strengths)
  needed: []         # What the world needs (mission)
  paid_for: []       # What you can be paid for (profession)

interests:
  hobbies:              # Active hobbies with rich metadata
    - name: ""          # Hobby name
      status: active|paused|dropped
      time_allocation: ""  # e.g., "6h/week"
      started: ""       # Year started
      evidence: ""      # Evidence from sources
      social_aspect: "" # Group/solo, who with
  hobbies_dormant: []   # Paused/dropped hobbies (for potential rediscovery)
  hobbies_planned: []   # Future interests to explore
  fandoms:              # Formative media/cultural interests (distinct from active hobbies)
    - name: ""
      status: active|passive
      peak_period: ""   # When most engaged
      started: ""
      evidence: ""
      contacts: []      # People met through fandom
  patterns:             # Meta-observations about interest evolution
    pattern_name: ""    # Description of pattern over time
  likes: []
  dislikes: []

life_chapters:        # Life periods, partitioned on structural change
  - start: date
    end: date         # "present" for the open period
    location: ""      # Geographic context (e.g., "Trondheim", "Valparaiso")
    boundary_score: 0-18|null       # Magnitude score of the OPENING boundary; null for the first period
    boundary_precision: ""          # day | month | quarter | interval [a → b]
    boundary_domains: []            # Life domains whose value changed at the opening boundary
    boundary_confidence: ""         # HIGH | MEDIUM | LOW | PROVISIONAL | SCOPE_START

company_profiles:     # Business entities and professional roles
  entity_name:
    type: ""          # e.g., "solo", "partnership", "LLC"
    status: active|inactive
    description: ""
    services: []
    target_market: ""

online_profiles:      # Professional/public online presence
  platform_name:
    url: ""
    username: ""
    focus: ""         # What content/activity
    status: active|dormant

published_works: []   # Articles, papers, projects with permanent URLs
  - title: ""
    url: ""
    date: ""
    type: ""          # article|paper|project|talk
```

## Field Notes

### Life Chapters (Periods)

A period is a **maximal contiguous interval over which the load-bearing structure of the life is constant** — not a span sharing a theme, and not a calendar year. A theme can be written over any interval whatsoever, so a theme-based partition can never reject a candidate and drifts to the calendar; a structural one can.

Structure is read as the value of the **life domains** — `body`, `mind`, `income`, `family`, `friends`, `love`, `home`, `purpose`, `growth`, `play` — each of which must take **discrete, dateable values** (what changed, and when). Never a 1-10 rating: a score is retrospective, readmits hindsight, and is a reading of how a period felt rather than of what it was. The domains are named here because this is the only place that uses them; no profile file stores a per-domain state. `play` carries no datable state changes and is not scored. `body` is not scored separately from `mind`: their changes are not independent, and scoring both double-counts one event.

A boundary is scored by **magnitude**, not by counting domains: **2** for a first-in-life change or a total replacement, **1** for an ordinary substitution (a different employer of the same kind, a different flat in the same city), **0** where the variable's value is unchanged or the change reverts inside 24 months. A boundary exists at **≥ 4 points inside a 12-month window**.

Two rules keep boundaries honest. A change must **persist 24 months** — a crisis returned from into the same structure is an event inside a period, however large. And a boundary must be identifiable from information available **within 12 months after it**: naming a period by what a later period revealed is hindsight, and it is the failure this whole scheme exists to exclude. A period carries its dates, its location and its boundary scores — it carries no name, theme or lesson, because each of those is a reading of the period rather than a fact about it.

Where the old structure stops and the new one stabilises months apart, that gap is a **transition**; it belongs to the incoming period, and `boundary_precision` records the spread as `interval [a → b]` rather than inventing a day.

`boundary_confidence` reflects survival under **leave-one-domain-out**: re-score the boundary with each domain dropped in turn. A boundary that falls below threshold when one domain is removed rests on that domain being specified correctly, and is at most MEDIUM.

**Every domain records structure, never valence.** A partnership scores identically whether it was wanted or endured, and a dwelling scores identically whether it was home or somewhere the person was stuck. The partition is therefore valid for locating boundaries and **invalid for ranking periods against each other** — "which period was best" is not answerable from these fields, and any such judgement needs contemporaneous first-person statements instead.

### Big Five Assessment
- Based on NEO-PI-R structure (Costa & McCrae)
- 6 facets per domain, scores 0-100
- Self-assessment has limitations; consider periodic formal assessment (IPIP-NEO-120)
- `_evidence` is a free-text source note for the domain's score — the only recorded provenance for these numbers, and never a facet. It is declared as a **sibling of `score` and `facets`** so that `facets` stays a homogeneous six-key map of numeric scores, which is what any facet-level check will assume
- **In the data `_evidence` may still sit inside `facets`, making a domain a seven-key map with one string among six numbers.** Any check that iterates `facets` must skip keys beginning with `_`. Moving it up one level is a structural correction applied to the data deliberately, preserving every string verbatim — never a side effect of a structure pass
- `_evidence` is data, not clutter: the EXTRA_FIELD remedy (merge the content, then remove the field) must **never** be applied to it. Declaring it here is what stops a future facet-level check from deleting the provenance of the Big Five scores

### Life Chapters
- A chapter is a dated interval with a location and its boundary scores. It carries no name, theme or lesson
- Update when major life transitions occur

### Interests
- `hobbies` = currently active, `hobbies_dormant` = paused (rediscovery candidates)
- `fandoms` = formative media/cultural interests distinct from active pursuits
- `patterns` = meta-observations about how interests evolve over time

### Professional Identity
- `company_profiles` = business entities and roles
- `online_profiles` = public presence across platforms
- `published_works` = permanent achievements with URLs

