# Active Profile Schema

**Single source of truth for `profile/active.json` structure.**

## Overview

| Property | Value |
|----------|-------|
| File | `profile/active.json` |
| Update frequency | Every session |
| Load when | Always (essential context) |

## Schema

```yaml
goals:  # Active goals only
  - description: ""
    tier: A|B|C
    power: 0-100
    status: pending|in_progress|completed|parked
    source: ""              # Where goal originated (e.g., "Goals sheet")

blockers: []

initialization:
  status: not_started | in_progress | complete
  last_completed: null | "2024-Q1"    # Last successfully processed chunk
  next_chunk: null | "2024-Q2"        # Next chunk to process
  skipped_items: []                    # Flagged items user skipped for later
  # Note: Session-specific fields (processing_notes, resolved_*, etc.) may accumulate
  # during initialization. Clean these after initialization completes.

```

## Field Notes

### Goals
- Tier A = highest priority, C = lowest
- Power score 0-100 indicates impact potential

### Per-Item Fields
- The per-item fields listed above are the whole schema for `goals[]`. An undeclared key on an array element is an EXTRA_FIELD violation exactly as it is at the root, and must be declared here or merged into a documented field — `/fix-structure` Check 2C diffs key sets at the root only, so array-element drift is invisible to the tool and has to be caught by reading this file

