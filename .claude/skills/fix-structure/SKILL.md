---
name: fix-structure
description: Check and repair schema compliance and structural integrity across the four profile files — field sets, enums, null arrays, chronology, and cross-reference integrity.
disable-model-invocation: true
---

# Fix Structure

Check profile JSON files for schema compliance and structural integrity. Fix violations by merging non-conforming data into existing schema fields. This is NOT a data quality check (use `/validate-data` for that) -- this checks field names, types, enums, structure, and ordering.

**Principle:** Schema files are authoritative and NEVER modified. When violations are found, data is MERGED into existing schema fields -- never deleted. Every piece of information is preserved.

**Shared Rules:** Read these before starting:
- `docs/stable-schema.md` -- Schema for `profile/stable.json`
- `.claude/rules/active-schema.md` -- Schema for `profile/active.json`
- `docs/people-schema.md` -- Schema for `profile/people.json`
- `docs/history-schema.md` -- Schema for `profile/history.json`
- `.claude/rules/categories.md` -- Valid milestone categories
- `.claude/rules/json-reading.md` -- Mandatory jq-based reading approach
- `.claude/rules/quality-gates.md` -- Quality gate scripts (S1-S7)

## Usage

```
/fix-structure              # Check all 4 files and fix violations (default)
/fix-structure history      # Check and fix history.json only
/fix-structure people       # Check and fix people.json only
/fix-structure active       # Check and fix active.json only
/fix-structure stable       # Check and fix stable.json only
/fix-structure dry-run      # Report violations only, don't fix
/fix-structure history dry-run  # Dry-run for history.json only
```

**Arguments:** `$ARGUMENTS` parsed as: `[file_target] [dry-run]`
- `file_target`: `all` (default) | `history` | `people` | `active` | `stable`
- `dry-run`: omit to check and fix (default), include `dry-run` to only report

---

## Execution Flow

```
+-----------------------------------------------------------------+
|  PHASE 1: SETUP (Sequential)                                     |
|  +- 1.1 Parse arguments (target files, fix vs dry-run)           |
|  +- 1.2 Read schema files                                        |
+-----------------------------------------------------------------+
                              |
                              v
+-----------------------------------------------------------------+
|  PHASE 2: CHECKS (Parallel per file)                             |
|  +-------------------+-------------------+                       |
|  | 2A: history.json  | 2B: people.json   |                       |
|  | Schema + Chrono   | Schema + Semantic  |                       |
|  +-------------------+-------------------+                       |
|  | 2C: active.json   | 2D: stable.json   |                       |
|  | Schema + Goals    | Schema + Structure |                       |
|  +-------------------+-------------------+                       |
|  | 2E: lifetime_periods (structural)      |                       |
|  +----------------------------------------+                       |
|  | 2F: cross-file refs + citations        |                       |
|  +----------------------------------------+                       |
+-----------------------------------------------------------------+
                              |
                              v
+-----------------------------------------------------------------+
|  PHASE 3: REPORT (Sequential)                                    |
|  +- 3.1 Aggregate all violations                                 |
|  +- 3.2 Generate report with before/after preview                |
|  +- 3.3 If dry-run mode: stop here with report                   |
+-----------------------------------------------------------------+
                              |
                              v (skipped if "dry-run" argument)
+-----------------------------------------------------------------+
|  PHASE 4: FIX (Sequential per file)                              |
|  +- 4.1 Apply fixes using python3 (merge, convert, add)          |
|  +- 4.2 Verify fixes (re-run Phase 2 checks, expect 0)           |
|  +- 4.3 Report changes made                                      |
+-----------------------------------------------------------------+
```

---

## Violation Types

| Code | Type | Description | Fix Strategy |
|------|------|-------------|-------------|
| `EXTRA_FIELD` | Extra field not in schema | Field exists in data but not in schema | Merge content into appropriate schema field |
| `MISSING_FIELD` | Required field missing | Schema-required field absent | Add with sensible default |
| `WRONG_TYPE` | Type mismatch | String where array expected, etc. | Convert to correct type |
| `INVALID_ENUM` | Invalid enum value | Value not in allowed set | Map to closest valid value, or flag for user |
| `NULL_ARRAY` | Null where array expected | `null` instead of `[]` | Replace with `[]` |
| `DEPRECATED` | Deprecated field name | Old field name still present | Rename/merge to new field with type conversion |
| `SEMANTIC` | Semantic constraint | e.g., dormant without peak_layer | Flag for user review |
| `CHRONO` | Chronological order | Milestones not sorted by date | Auto-sort |
| `STRUCTURAL` | Structural gap | lifetime_periods gap, stable.json gap | Flag for user review |
| `REF_DANGLING` | Cross-reference resolves to nothing | `people_involved` value absent from people.json, or `shared_events` value matching no milestone `id` in either `milestones[]` or `folded_milestones[]` | Resolve via name_variants / milestone id; remove only if unresolvable |
| `REF_ONEWAY` | Cross-reference not bidirectional | Milestone names a person but that person's `shared_events` lacks the milestone `id`, **or** a person claims a live milestone that carries no ref back | Add the missing half of the edge |
| `REF_COLLISION` | Bulk-operation artifact | One `shared_events` value claimed by an implausible number of people, or by people whose `last_contact` predates it | Flag for user review — do NOT auto-delete |
| `CITATION` | Unresolvable / mismatched citation | `source_text` cites `emails.db` with no rowid, a non-numeric rowid, or a rowid whose body does not contain the quote | Re-resolve from source; never invent a rowid |

---

## PHASE 1: SETUP

### 1.1 Parse Arguments

Parse `$ARGUMENTS` to determine:
- **Target files:** Default `all`. Accept `history`, `people`, `active`, `stable`.
- **Mode:** Default `fix`. If `dry-run` appears in arguments, only report violations without fixing.

Report: "Target: [files]. Mode: [fix|dry-run]."

### 1.2 Read Schema Files

Read all relevant schema files for target files:
- `docs/stable-schema.md` (for stable.json)
- `.claude/rules/active-schema.md` (for active.json)
- `docs/people-schema.md` (for people.json)
- `docs/history-schema.md` (for history.json)
- `.claude/rules/categories.md` (for valid milestone categories)

---

## PHASE 2: CHECKS

**Run all applicable checks in parallel using the Task tool (one per file/check).**

Each check produces a violations list in JSON format: `{file, violations: [{type, path, current_value, suggested_fix, merge_target}]}`.

### Check 2A: history.json (Schema + Chronological Order)

```python
python3 << 'PYEOF'
import json, re, sys, collections
sys.path.insert(0, 'scripts')
import paths

with open(paths.HISTORY) as f:
    data = json.load(f)

SCHEMA_TOP_KEYS = {
    'lifetime_periods', 'quarterly_context', 'milestones', 'folded_milestones',
}
MILESTONE_SCHEMA_KEYS = {
    'id', 'date', 'event', 'category', 'impact', 'source', 'source_text',
    'verification_level', 'people_involved'
}
VALID_CATEGORIES = {
    'career', 'relationship', 'family', 'health', 'education',
    'finances', 'relocation', 'travel', 'recreation', 'personal', 'context'
}
VALID_VL = {'HIGH', 'MEDIUM', 'LOW', 'UNVERIFIED'}
# milestones[].source is an enum too (docs/history-schema.md), drawing on the SAME
# Canonical values as people[].sources in Check 2B (docs/people-schema.md
# ## Sources Enum). Gate E19 in quality-gates.md checks this literal; enum_drift.py
# registers it as ("history", "VALID_SOURCES").
VALID_SOURCES = {
    'telegram', 'whatsapp', 'emails', 'notes', 'usenet', 'social', 'timeline',
    'instagram', 'vk', 'facebook', 'twitter', 'drive', 'calendar', 'contacts',
    'obsidian', 'session', 'user-memory', 'user-photos',
    'web-search'
}
VALID_SOURCES |= set(paths.CORPUS['extra_sources'])

def split_source(src):
    """Split a compound source on + , ; but never inside parentheses.

    /extract permits compounds like "emails + telegram". Splitting naively on the
    comma also shreds parenthesised prose ("... (start, then graduation)") into
    junk tokens, so parentheses suppress the separator.
    """
    parts, buf, depth = [], '', 0
    for ch in str(src):
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth = max(0, depth - 1)
        if ch in '+,;' and depth == 0:
            parts.append(buf)
            buf = ''
        else:
            buf += ch
    parts.append(buf)
    return [p.strip() for p in parts if p.strip()]

violations = []

# --- Top-level key check ---
extra_top = set(data.keys()) - SCHEMA_TOP_KEYS
missing_top = SCHEMA_TOP_KEYS - set(data.keys())
for k in sorted(extra_top):
    violations.append({'type': 'EXTRA_FIELD', 'path': f'$.{k}', 'current': f'key exists with {type(data[k]).__name__}'})
for k in sorted(missing_top):
    violations.append({'type': 'MISSING_FIELD', 'path': f'$.{k}', 'fix': f'Add with default ([] or {{}})'})

# --- Milestone checks ---
for i, m in enumerate(data.get('milestones', [])):
    extra = set(m.keys()) - MILESTONE_SCHEMA_KEYS
    missing = MILESTONE_SCHEMA_KEYS - set(m.keys())

    for k in sorted(extra):
        violations.append({
            'type': 'EXTRA_FIELD', 'path': f'milestones[{i}].{k}',
            'date': m.get('date', ''), 'current': str(m[k])[:100]
        })
    for k in sorted(missing):
        violations.append({
            'type': 'MISSING_FIELD', 'path': f'milestones[{i}].{k}',
            'date': m.get('date', '')
        })

    # Null arrays
    if m.get('people_involved') is None:
        violations.append({
            'type': 'NULL_ARRAY', 'path': f'milestones[{i}].people_involved',
            'date': m.get('date', '')
        })

    # Invalid enums
    cat = m.get('category')
    if cat and cat not in VALID_CATEGORIES:
        violations.append({
            'type': 'INVALID_ENUM', 'path': f'milestones[{i}].category',
            'date': m.get('date', ''), 'current': cat
        })
    vl = m.get('verification_level')
    if vl and vl not in VALID_VL:
        violations.append({
            'type': 'INVALID_ENUM', 'path': f'milestones[{i}].verification_level',
            'date': m.get('date', ''), 'current': vl
        })
    src = m.get('source')
    if src:
        off = [p for p in split_source(src) if p not in VALID_SOURCES]
        if off:
            violations.append({
                'type': 'INVALID_ENUM', 'path': f'milestones[{i}].source',
                'date': m.get('date', ''), 'current': src,
                'off_enum': off,
                'fix': 'Classify the WHOLE value per Phase 4 Source Enum Remap; report what no signature matches'
            })

    # Deprecated: verified -> verification_level
    if 'verified' in m:
        violations.append({
            'type': 'DEPRECATED', 'path': f'milestones[{i}].verified',
            'date': m.get('date', ''), 'current': m['verified'],
            'fix': 'Map to verification_level: true->MEDIUM, false->UNVERIFIED'
        })

# --- folded_milestones[] item shape ---
# A folded entry is a milestone kept verbatim plus two fold fields, and it is OUTSIDE the
# scope of every E gate (docs/history-schema.md -> Folded Milestones), so this is the only
# place its shape is checked at all. Its ids are live targets of people[].shared_events,
# which is why a missing id here is a real defect and not bookkeeping.
FOLDED_SCHEMA_KEYS = MILESTONE_SCHEMA_KEYS | {'folded_into', 'folded_reason'}
VALID_FOLD_REASONS = {'ledger', 'session_turn', 'repo_self_reference', 'fragment_of_change',
                      'execution_under_engagement'}
folded_ids_seen = collections.Counter()
for i, m in enumerate(data.get('folded_milestones', [])):
    for k in sorted(set(m.keys()) - FOLDED_SCHEMA_KEYS):
        violations.append({'type': 'EXTRA_FIELD', 'path': f'folded_milestones[{i}].{k}',
                           'current': str(m[k])[:80]})
    for k in sorted(FOLDED_SCHEMA_KEYS - set(m.keys())):
        violations.append({'type': 'MISSING_FIELD', 'path': f'folded_milestones[{i}].{k}',
                           'date': m.get('date', '')})
    if m.get('id'):
        folded_ids_seen[m['id']] += 1
    fr = m.get('folded_reason')
    if fr and fr not in VALID_FOLD_REASONS:
        # STRUCTURAL, not INVALID_ENUM: the remedy may be to widen the enum in
        # docs/history-schema.md rather than to rewrite the data, and that is a schema
        # decision. An auto-fix here would map a real distinction onto a nearby word.
        violations.append({
            'type': 'STRUCTURAL', 'path': f'folded_milestones[{i}].folded_reason',
            'current': fr,
            'issue': 'folded_reason outside the enum declared in docs/history-schema.md',
            'fix': 'Flag for user — widen the schema enum or re-classify the fold'
        })
# A folded id collides with a live one, or with another folded one, and shared_events
# cannot then say which entry it means.
live_ids = {m['id'] for m in data.get('milestones', []) if m.get('id')}
for fid, n in folded_ids_seen.items():
    if n > 1 or fid in live_ids:
        violations.append({
            'type': 'SEMANTIC', 'path': f'folded_milestones.id={fid}',
            'current': f'{n} folded entries share this id' + (' and a live milestone carries it too' if fid in live_ids else ''),
            'fix': 'Add a numeric suffix; never renumber an id shared_events points at'
        })


# --- Chronological order check ---
def parse_date(date_str):
    if not date_str: return (9999, 12, 31)
    date_str = date_str.lstrip('~')
    if re.match(r'^\d{4}-\d{4}$', date_str): return (int(date_str[:4]), 1, 1)
    q = re.match(r'^(\d{4})-Q(\d)$', date_str)
    if q: return (int(q.group(1)), (int(q.group(2))-1)*3+1, 1)
    ym = re.match(r'^(\d{4})-(\d{2})$', date_str)
    if ym: return (int(ym.group(1)), int(ym.group(2)), 1)
    full = re.match(r'^(\d{4})-(\d{2})-(\d{2})$', date_str)
    if full: return (int(full.group(1)), int(full.group(2)), int(full.group(3)))
    yr = re.match(r'^(\d{4})$', date_str)
    if yr: return (int(yr.group(1)), 1, 1)
    return (9999, 12, 31)

dates = [m.get('date','') for m in data.get('milestones',[])]
parsed = [parse_date(d) for d in dates]
out_of_order = [(i, dates[i], dates[i+1]) for i in range(len(parsed)-1) if parsed[i] > parsed[i+1]]
if out_of_order:
    for idx, d1, d2 in out_of_order[:10]:
        violations.append({
            'type': 'CHRONO', 'path': f'milestones[{idx}] -> [{idx+1}]',
            'current': f'{d1} > {d2}'
        })

# --- Summary ---
by_type = {}
for v in violations:
    by_type[v['type']] = by_type.get(v['type'], 0) + 1

print(json.dumps({
    'file': 'history.json',
    'total': len(violations),
    'by_type': by_type,
    'chrono_status': 'NOT_SORTED' if out_of_order else 'SORTED',
    'chrono_issues': len(out_of_order),
    'violations': violations
}, indent=2, ensure_ascii=False))
PYEOF
```

**Output:** Violation list + chrono status.

---

### Check 2B: people.json (Schema + Semantic)

```python
python3 << 'PYEOF'
import json
import sys
sys.path.insert(0, 'scripts')
import paths

with open(paths.PEOPLE) as f:
    data = json.load(f)

PERSON_SCHEMA_KEYS = {
    'id',  # declared in docs/people-schema.md; must never be merged away
    'name', 'dunbar_layer', 'name_variants', 'context', 'first_contact',
    'last_contact', 'frequency', 'telegram_id', 'telegram_ids', 'telegram', 'emails',
    'phones', 'instagram', 'facebook', 'vk', 'twitter', 'birthday',
    'location', 'notes', 'sources', 'shared_events',
    # Dormant-only fields:
    'peak_layer', 'why_reconnect', 'reconnection_status'
}
VALID_LAYERS = {
    'support_5', 'sympathy_15', 'affinity_50', 'active_150',
    'acquaintances_500', 'recognized_1500', 'dormant'
}
VALID_SOURCES = {
    # Current
    'telegram', 'whatsapp', 'emails', 'notes', 'usenet', 'social', 'timeline', 'drive',
    'calendar', 'contacts', 'session', 'user-memory', 'user-photos', 'web-search',
    # Legacy — kept valid for historical entries
    'instagram', 'vk', 'facebook', 'twitter', 'obsidian'
}
VALID_SOURCES |= set(paths.CORPUS['extra_sources'])
DEPRECATED_FIELDS = {
    'email': 'emails', 'phone': 'phones', 'facebook_name': 'facebook',
    'history_count': 'frequency', 'source': 'sources'
}
ARRAY_FIELDS = {'name_variants', 'emails', 'phones', 'sources', 'shared_events'}
REQUIRED_FIELDS = {'name', 'dunbar_layer'}

violations = []
for i, p in enumerate(data.get('people', [])):
    name = p.get('name', f'person_{i}')

    # Extra/deprecated fields
    extra = set(p.keys()) - PERSON_SCHEMA_KEYS
    for k in sorted(extra):
        if k in DEPRECATED_FIELDS:
            violations.append({
                'type': 'DEPRECATED', 'path': f'people[{i}].{k}',
                'name': name, 'current': str(p[k])[:80],
                'fix': f'Merge into {DEPRECATED_FIELDS[k]}'
            })
        else:
            violations.append({
                'type': 'EXTRA_FIELD', 'path': f'people[{i}].{k}',
                'name': name, 'current': str(p[k])[:80],
                'fix': 'Merge into notes'
            })

    # Required fields
    for req in REQUIRED_FIELDS:
        if not p.get(req):
            violations.append({'type': 'MISSING_FIELD', 'path': f'people[{i}].{req}', 'name': name})

    # Enum: dunbar_layer
    dl = p.get('dunbar_layer')
    if dl and dl not in VALID_LAYERS:
        violations.append({
            'type': 'INVALID_ENUM', 'path': f'people[{i}].dunbar_layer',
            'name': name, 'current': dl
        })

    # Type checks: arrays
    for af in ARRAY_FIELDS:
        val = p.get(af)
        if val is not None and not isinstance(val, list):
            violations.append({
                'type': 'WRONG_TYPE', 'path': f'people[{i}].{af}',
                'name': name, 'expected': 'array', 'actual': type(val).__name__,
                'current': str(val)[:80]
            })

    # Null arrays (should be [] not null)
    for af in ARRAY_FIELDS:
        if af in p and p[af] is None:
            violations.append({
                'type': 'NULL_ARRAY', 'path': f'people[{i}].{af}',
                'name': name
            })

    # Type check: telegram_id should be int or null
    tid = p.get('telegram_id')
    if tid is not None and not isinstance(tid, (int, float)):
        violations.append({
            'type': 'WRONG_TYPE', 'path': f'people[{i}].telegram_id',
            'name': name, 'expected': 'number', 'actual': type(tid).__name__
        })

    # Semantic: dormant should have peak_layer
    if dl == 'dormant' and p.get('peak_layer') is None:
        violations.append({
            'type': 'SEMANTIC', 'path': f'people[{i}].peak_layer',
            'name': name, 'issue': 'Dormant person missing peak_layer'
        })

    # Source enum validation
    for s in (p.get('sources') or []):
        if s not in VALID_SOURCES:
            violations.append({
                'type': 'INVALID_ENUM', 'path': f'people[{i}].sources',
                'name': name, 'current': s
            })

# Identity-key integrity (see docs/people-schema.md -> Identity Precedence).
# Cross-entry collisions are STRUCTURAL: two entries claiming one key means the
# ID-first matcher in /extract Step 3.2 will resolve nondeterministically.
# The key set comes from scripts/identity_check.py `key_values` — the same function
# C1 and /extract's matcher use, so this check cannot end up policing a narrower set
# of keys than the matcher resolves on. It covers every Telegram account an entry
# holds (primary plus alternates), lowercased emails, and phones normalised to the
# last 10 digits with anything shorter rejected rather than indexed.
from identity_check import key_values   # noqa: E402

people = data.get('people', [])
key_index = {}
for i, p in enumerate(people):
    for k in key_values(p):
        key_index.setdefault(k, set()).add(i)

for (label, value), owners in key_index.items():
    if len(owners) > 1:
        violations.append({
            'type': 'STRUCTURAL', 'path': f'people[].{label}',
            'issue': f'Identity key {label}={value} claimed by {len(owners)} entries',
            'names': sorted(people[i].get('name', '?') for i in owners),
            'fix': 'Resolve ownership or merge — do NOT auto-fix, present to user'
        })

# Name-label index — reported SEPARATELY from the key_index above, and held to a much
# narrower remit. `name_variants` is NOT a join key: joins resolve on `id`, matches
# resolve on the Identity Precedence keys, and every consumer indexes variants as a
# multimap that resolves only when exactly one entry claims the token (/extract tier 5
# additionally demands a multi-token variant and routes anything ambiguous to
# `candidates`). A nickname genuinely shared by several people is therefore true data,
# not a defect, and the single-token case below is advisory ONLY — never a finding to
# act on. The one real defect here is a variant equal to another entry's canonical
# `name`, which is the file asserting two entries are one person.
# Mirrors scripts/identity_check.py C6.
name_idx, variant_idx = {}, {}
for i, p in enumerate(people):
    nm = (p.get('name') or '').strip()
    if nm:
        name_idx.setdefault(nm.casefold(), set()).add(i)
    for v in (p.get('name_variants') or []):
        v = (v or '').strip()
        if v:
            variant_idx.setdefault(v.casefold(), set()).add(i)

for label, owners in sorted(variant_idx.items()):
    # (b) higher severity first: a variant equal to another entry's canonical name is an
    # assertion that two entries are one person.
    for j in name_idx.get(label, ()):
        others = sorted(people[i].get('name', '?') for i in owners if i != j)
        if others:
            violations.append({
                'type': 'STRUCTURAL', 'path': 'people[].name_variants',
                'issue': f'name_variant {label!r} is also the canonical name of another entry',
                'severity': 'duplicate-person assertion',
                'names': sorted({people[j].get('name', '?'), *others}),
                'fix': 'Merge or drop the claim — user judgement. Do NOT delete the variant silently'
            })
    # (a) advisory: a bare nickname claimed by several entries.
    if len(owners) > 1:
        violations.append({
            'type': 'STRUCTURAL', 'path': 'people[].name_variants',
            'issue': f'name_variant {label!r} claimed by {len(owners)} entries',
            'severity': 'nickname ambiguity (advisory)',
            'names': sorted(people[i].get('name', '?') for i in owners),
            'fix': 'Qualify it ("Sasha (Halvorsen)") or demote it out of the matcher fallback tier'
        })

by_type = {}
for v in violations:
    by_type[v['type']] = by_type.get(v['type'], 0) + 1

print(json.dumps({
    'file': 'people.json', 'total': len(violations),
    'by_type': by_type, 'violations': violations
}, indent=2, ensure_ascii=False))
PYEOF
```

**Name-label collisions are STRUCTURAL — flag, never auto-fix.** Two grades, and the difference matters:

| Case | Grade | Why |
|---|---|---|
| A variant claimed by 2+ entries | Nickname ambiguity (advisory) | `glasha`, `саша`, `leo`. Telegram messages carrying a bare `from_name` that matches one hit /extract's tier-5 fallback, which auto-applies into MATCHED with no review, after which Step 3.4 unions `shared_events`/`sources` and recomputes `frequency` onto the wrong person |
| A variant equal to another entry's canonical `name` | Duplicate-person assertion | Latent rather than live — tier 4 (exact `name`) runs before tier 5 — but it is the file asserting that two entries are one person, which is either true and needs a merge, or false and needs the variant dropped |

**Do NOT delete variants to clear the flag.** The remedy is to qualify the variant (`"Sasha (Halvorsen)"`) or to demote it out of the matcher's fallback tier; both are the user's judgement, and deleting a variant loses a real label the person actually uses. `scripts/identity_check.py` runs the equivalent check as **C6** — same two grades, same non-destructive stance.

---

### Check 2C: active.json (Schema)

```python
python3 << 'PYEOF'
import json
import sys
sys.path.insert(0, 'scripts')
import paths

with open(paths.ACTIVE) as f:
    data = json.load(f)

SCHEMA_TOP_KEYS = {'goals', 'blockers', 'initialization'}
INIT_SCHEMA_KEYS = {'status', 'last_completed', 'next_chunk', 'skipped_items'}
VALID_GOAL_STATUS = {'pending', 'in_progress', 'completed', 'parked'}
VALID_TIERS = {'A', 'B', 'C'}

violations = []

# Top-level keys
extra_top = set(data.keys()) - SCHEMA_TOP_KEYS
missing_top = SCHEMA_TOP_KEYS - set(data.keys())
for k in sorted(extra_top):
    violations.append({'type': 'EXTRA_FIELD', 'path': f'$.{k}'})
for k in sorted(missing_top):
    violations.append({'type': 'MISSING_FIELD', 'path': f'$.{k}'})

# Initialization extra keys
init = data.get('initialization', {})
if isinstance(init, dict):
    init_extra = set(init.keys()) - INIT_SCHEMA_KEYS
    for k in sorted(init_extra):
        violations.append({
            'type': 'EXTRA_FIELD', 'path': f'initialization.{k}',
            'current': str(init[k])[:80],
            'note': 'Session artifact — merge into notes or remove'
        })

# Life domains enum
# Goals validation
for i, goal in enumerate(data.get('goals', [])):
    for req in ['description', 'tier', 'status']:
        if not goal.get(req):
            violations.append({
                'type': 'MISSING_FIELD', 'path': f'goals[{i}].{req}',
                'desc': goal.get('description', '')[:50]
            })
    if goal.get('status') and goal['status'] not in VALID_GOAL_STATUS:
        violations.append({
            'type': 'INVALID_ENUM', 'path': f'goals[{i}].status',
            'current': goal['status']
        })
    if goal.get('tier') and goal['tier'] not in VALID_TIERS:
        violations.append({
            'type': 'INVALID_ENUM', 'path': f'goals[{i}].tier',
            'current': goal['tier']
        })

# Per-item field check. active-schema.md -> Per-Item Fields makes an undeclared key on
# an array ELEMENT an EXTRA_FIELD violation exactly as it is at the root, so the root-only
# diff above is not the whole check. Each set below is the whole schema for that array.
PER_ITEM_KEYS = {
    'goals': {'description', 'tier', 'power', 'status', 'source'},
}
for arr, allowed in PER_ITEM_KEYS.items():
    for i, el in enumerate(data.get(arr, [])):
        if not isinstance(el, dict):
            violations.append({'type': 'WRONG_TYPE', 'path': f'{arr}[{i}]',
                               'expected': 'object', 'actual': type(el).__name__})
            continue
        for k in sorted(set(el.keys()) - allowed):
            violations.append({
                'type': 'EXTRA_FIELD', 'path': f'{arr}[{i}].{k}',
                'current': str(el[k])[:80],
                'fix': 'Merge into a declared field, or declare it in active-schema.md'
            })

# Wins/mishaps domain enum — same 10 life domains
by_type = {}
for v in violations:
    by_type[v['type']] = by_type.get(v['type'], 0) + 1

print(json.dumps({
    'file': 'active.json', 'total': len(violations),
    'by_type': by_type, 'violations': violations
}, indent=2, ensure_ascii=False))
PYEOF
```

---

### Check 2D: stable.json (Schema + Structure)

```python
python3 << 'PYEOF'
import json
import sys
sys.path.insert(0, 'scripts')
import paths

with open(paths.STABLE) as f:
    data = json.load(f)

SCHEMA_TOP_KEYS = {
    'personal', 'identity', 'ikigai', 'interests',
    'life_chapters', 'company_profiles', 'online_profiles', 'published_works'
}
IDENTITY_KEYS = {'big_five', 'traits', 'values_ranked'}
BIG_FIVE_DOMAINS = {'openness', 'conscientiousness', 'extraversion', 'agreeableness', 'neuroticism'}
INTERESTS_KEYS = {'hobbies', 'hobbies_dormant', 'hobbies_planned', 'fandoms', 'patterns', 'likes', 'dislikes'}
HOBBY_STATUSES = {'active', 'paused', 'dropped'}
PROFILE_STATUSES = {'active', 'dormant'}

violations = []

# Top-level
extra = set(data.keys()) - SCHEMA_TOP_KEYS
missing = SCHEMA_TOP_KEYS - set(data.keys())
for k in sorted(extra):
    violations.append({'type': 'EXTRA_FIELD', 'path': f'$.{k}'})
for k in sorted(missing):
    violations.append({'type': 'MISSING_FIELD', 'path': f'$.{k}'})

# Identity sub-keys
identity = data.get('identity', {})
id_extra = set(identity.keys()) - IDENTITY_KEYS
for k in sorted(id_extra):
    violations.append({'type': 'EXTRA_FIELD', 'path': f'identity.{k}', 'current': str(identity[k])[:80]})

# Big Five domains
bf = identity.get('big_five', {})
bf_extra = set(bf.keys()) - BIG_FIVE_DOMAINS
for k in sorted(bf_extra):
    violations.append({'type': 'EXTRA_FIELD', 'path': f'identity.big_five.{k}'})

# Interests sub-keys
interests = data.get('interests', {})
int_extra = set(interests.keys()) - INTERESTS_KEYS
for k in sorted(int_extra):
    violations.append({'type': 'EXTRA_FIELD', 'path': f'interests.{k}', 'current': str(interests[k])[:80]})

# Hobby status enums
for i, h in enumerate(interests.get('hobbies', [])):
    if h.get('status') and h['status'] not in HOBBY_STATUSES:
        violations.append({
            'type': 'INVALID_ENUM', 'path': f'interests.hobbies[{i}].status',
            'current': h['status']
        })

# Life chapters required fields
for i, ch in enumerate(data.get('life_chapters', [])):
    for req in ['start', 'location']:
        if not ch.get(req):
            violations.append({
                'type': 'MISSING_FIELD', 'path': f'life_chapters[{i}].{req}',
                'current': ch.get('location', ch.get('start', 'unknown'))
            })

# Online profiles status (schema: dict-of-dicts keyed by platform name)
op = data.get('online_profiles', {})
if isinstance(op, dict):
    for pname, info in op.items():
        if isinstance(info, dict) and info.get('status') and info['status'] not in PROFILE_STATUSES:
            violations.append({
                'type': 'INVALID_ENUM', 'path': f'online_profiles.{pname}.status',
                'current': info['status']
            })
elif isinstance(op, list):
    violations.append({'type': 'WRONG_TYPE', 'path': 'online_profiles', 'expected': 'dict', 'actual': 'array'})

# Company profiles status (schema: dict-of-dicts keyed by entity name)
cp = data.get('company_profiles', {})
if isinstance(cp, dict):
    for ename, info in cp.items():
        if isinstance(info, dict) and info.get('status') and info['status'] not in {'active', 'inactive'}:
            violations.append({
                'type': 'INVALID_ENUM', 'path': f'company_profiles.{ename}.status',
                'current': info['status']
            })
elif isinstance(cp, list):
    violations.append({'type': 'WRONG_TYPE', 'path': 'company_profiles', 'expected': 'dict', 'actual': 'array'})

# Structural: life_chapters coverage
chapters = data.get('life_chapters', [])
if not chapters:
    violations.append({'type': 'STRUCTURAL', 'path': 'life_chapters', 'issue': 'No life chapters defined'})

# Structural: ikigai completeness
ikigai = data.get('ikigai', {})
for field in ['love', 'good_at', 'needed', 'paid_for']:
    if not ikigai.get(field):
        violations.append({'type': 'STRUCTURAL', 'path': f'ikigai.{field}', 'issue': f'Empty ikigai.{field}'})

by_type = {}
for v in violations:
    by_type[v['type']] = by_type.get(v['type'], 0) + 1

print(json.dumps({
    'file': 'stable.json', 'total': len(violations),
    'by_type': by_type, 'violations': violations
}, indent=2, ensure_ascii=False))
PYEOF
```

---

### Check 2E: lifetime_periods (Structural)

```python
python3 << 'PYEOF'
import json
import sys
sys.path.insert(0, 'scripts')
import paths

with open(paths.HISTORY) as f:
    data = json.load(f)

violations = []
periods = data.get('lifetime_periods', [])

if not periods:
    violations.append({'type': 'STRUCTURAL', 'path': 'lifetime_periods', 'issue': 'No periods defined'})
else:
    for i, p in enumerate(periods):
        for req in ['start', 'end', 'description']:
            if not p.get(req):
                violations.append({
                    'type': 'MISSING_FIELD', 'path': f'lifetime_periods[{i}].{req}',
                    'current': p.get('description', 'unknown')[:50]
                })

    # Check for coverage gaps (accounts for overlapping periods)
    sorted_periods = sorted(periods, key=lambda x: x.get('start', ''))
    # Build timeline of maximum coverage
    max_end = sorted_periods[0].get('end', '') if sorted_periods else ''
    for i in range(1, len(sorted_periods)):
        p_start = sorted_periods[i].get('start', '')
        p_end = sorted_periods[i].get('end', '')
        if p_start and max_end and p_start > max_end:
            violations.append({
                'type': 'STRUCTURAL', 'path': f'lifetime_periods gap',
                'issue': f'Gap between {max_end} and {p_start}'
            })
        if p_end and p_end != 'present' and p_end > max_end:
            max_end = p_end

    # Report count
    print(f"Periods found: {len(periods)}", file=__import__('sys').stderr)

by_type = {}
for v in violations:
    by_type[v['type']] = by_type.get(v['type'], 0) + 1

print(json.dumps({
    'file': 'history.json (lifetime_periods)', 'total': len(violations),
    'by_type': by_type, 'violations': violations
}, indent=2, ensure_ascii=False))
PYEOF
```

---

### Check 2F: Cross-File Referential Integrity + Citations

**Why this exists:** every other check in Phase 2 validates a field *in isolation* — its
presence, type, or enum membership. None of them follow a reference to see whether the
thing it points at exists, and a reference that resolves to nothing is structurally
well-formed and semantically empty, so it scores CLEAN everywhere else.

Run from `_meta/`. Read-only; emits violations for Phase 4.

```bash
python3 << 'PYEOF'
import json, re, sqlite3, collections, sys, unicodedata
sys.path.insert(0, 'scripts')
# One reader for both ref shapes. A people_involved ref is {"id","name"} with the
# id AUTHORITATIVE; legacy bare-name strings still occur in older milestones.
# Never read the raw value as a name — a dict is neither a name nor hashable.
from people_refs import ref_id, ref_name, resolve, index
sys.path.insert(0, 'scripts')
import paths

violations=[]
h=json.load(open(paths.HISTORY)); ms=h['milestones']
people=json.load(open(paths.PEOPLE))['people']

# A shared_events value naming a FOLDED milestone still resolves: the entry sits in
# folded_milestones[], verbatim, so the person's link to that change is intact
# (docs/history-schema.md -> Folded Milestones). Folded ids are therefore RESOLVABLE but
# NOT RECIPROCAL — nothing can point forward from a milestone that is no longer live, so
# demanding reciprocity on one would force its back-reference to be deleted, the single
# remedy the schema forbids. Gate E17 draws the same distinction; the two must agree.
ids={m.get('id') for m in ms if m.get('id')}
folded_ids={m.get('id') for m in (h.get('folded_milestones') or []) if m.get('id')}
resolvable_ids=ids|folded_ids
names={x['name'] for x in people}
by_id, by_person = index(people)

# --- MISSING/duplicate milestone id ---
seen=collections.Counter()
for i,m in enumerate(ms):
    if not m.get('id'):
        violations.append({'type':'MISSING_FIELD','path':f'milestones[{i}].id',
                           'fix':'Assign {date}_{event_slug}'})
    else:
        seen[m['id']]+=1
for mid,n in seen.items():
    if n>1:
        violations.append({'type':'SEMANTIC','path':f'milestones.id={mid}',
                           'current':f'{n} milestones share this id','fix':'Add numeric suffix'})

# --- REF_DANGLING: people_involved -> people.json ---
# Resolve by id first (the whole point of the id), falling back to name for
# legacy refs — the Identity Precedence order in docs/people-schema.md.
for i,m in enumerate(ms):
    for r in (m.get('people_involved') or []):
        if resolve(r, by_id, by_person) is None:
            violations.append({'type':'REF_DANGLING','path':f'milestones[{i}].people_involved',
                               'current':ref_id(r) or ref_name(r),
                               'fix':'Map via name_variants, else remove'})

# --- SEMANTIC: display name on an id-keyed ref has drifted from people.json ---
# The id still resolves, so this is not a dangling reference — but history.json is
# read directly by a human, which is the only reason the name is carried at all.
# scripts/rename_person.py refreshes both; never hand-edit one side.
for i,m in enumerate(ms):
    for r in (m.get('people_involved') or []):
        p=resolve(r, by_id, by_person)
        if p is not None and ref_id(r) and ref_name(r)!=p['name']:
            violations.append({'type':'SEMANTIC','path':f'milestones[{i}].people_involved',
                               'current':f"{ref_id(r)} displays {ref_name(r)!r}, now {p['name']!r}",
                               'fix':'Refresh via scripts/rename_person.py'})

# --- REF_DANGLING: shared_events -> milestone id (live OR folded) ---
for x in people:
    for v in (x.get('shared_events') or []):
        if v not in resolvable_ids:
            violations.append({'type':'REF_DANGLING','path':f"people[{x['name']}].shared_events",
                               'current':v,'fix':'Map to milestone id; bare dates are ambiguous'})

# --- REF_ONEWAY: reciprocity, BOTH directions ---
# The invariant in docs/people-schema.md -> Cross-References is symmetric and file-wide:
# every people_involved ref has a matching shared_events id, AND every shared_events id
# naming a LIVE milestone has a matching ref. A forward-only loop sees half the edges,
# and the half it would miss — a person claiming a milestone that does not claim them
# back — is the half left behind by a renamed id and by a half-applied repair.
mby={m['id']:m for m in ms if m.get('id')}
for m in ms:
    for r in (m.get('people_involved') or []):
        x=resolve(r, by_id, by_person)
        if x is not None and m.get('id') and m['id'] not in (x.get('shared_events') or []):
            violations.append({'type':'REF_ONEWAY','path':f"people[{x['name']}].shared_events",
                               'current':f"missing {m['id']}",'fix':'Add the milestone id'})
for x in people:
    for v in (x.get('shared_events') or []):
        m=mby.get(v)
        if m is None:
            continue          # folded or dangling: REF_DANGLING above owns the verdict
        if x not in [resolve(r, by_id, by_person) for r in (m.get('people_involved') or [])]:
            violations.append({'type':'REF_ONEWAY','path':f"milestones[id={v}].people_involved",
                               'current':f"missing ref to {x['name']} ({x.get('id')})",
                               'fix':'Add the {id,name} ref — build it with people_refs.make()'})

# --- REF_COLLISION: bulk-operation artifacts ---
claim=collections.defaultdict(list)
for x in people:
    for v in (x.get('shared_events') or []): claim[v].append(x)
THRESH=max(10, len(people)//20)
for v,holders in claim.items():
    if len(holders) < THRESH: continue
    yr=v[:4]
    stale=[x['name'] for x in holders if (x.get('last_contact') or '9999') < yr]
    violations.append({'type':'REF_COLLISION','path':f'shared_events={v}',
        'current':f'{len(holders)} people claim it; {len(stale)} have last_contact before {yr}',
        'fix':'Likely bulk artifact — FLAG for user, do not auto-delete'})

# --- CITATION: emails.db rowid resolvable + quote actually in that body ---
# Only inspect PARENTHETICAL citations naming emails.db. A bare mention elsewhere in
# source_text (e.g. a Timeline-quoted milestone that lists emails.db as corroboration)
# is not a citation defect. Accept either a rowid or a full ISO timestamp — both are
# resolvable per extraction-standards; a bare year or date is not.
#
# Two rules keep this from manufacturing failures:
#   1. NEVER strip the ellipsis from the needle. Deleting it from the quote but not from
#      the body makes a citation whose ellipsis is literal author-typed text ('Planting...
#      spring.') impossible to match. Split on the ellipsis and require every piece of
#      length >= 15 to be present instead of concatenating.
#   2. A citation may carry SEVERAL rowids (`rowid=1001,1002`). Collect them all and
#      accept a piece found in ANY cited body; a quote legitimately spans two emails when
#      the citation names two.
# Both shrink the false-positive set without adding flags.
#
# Three more rules exist because comparing a quote to a body is not string equality:
#   3. NORMALISE both sides before comparing (NFKC, curly quotes/apostrophes/dashes
#      folded to ASCII, whitespace collapsed, casefolded). A quote lifted from an email
#      routinely differs from the stored body only by a typographic apostrophe, and a
#      raw `in` test reports that as "quote absent from cited body" — a defect that does
#      not exist, on a citation that is exactly right.
#   4. PAIR each quote with ITS OWN citation. A milestone that quotes the Timeline and
#      then an email carries two `"..." (cite)` pairs; testing only the leading quote
#      checks a Timeline quote against an email body and always fails. Only quotes whose
#      own citation names emails.db are tested here.
#   5. A quote found in the cited email's SUBJECT satisfies the citation, whether or not
#      the citation says so. CITATION means "unresolvable or mismatched citation": if the
#      cited email contains the quoted text, the citation resolves and matches, and this
#      check is done. Preferring a body quote over a subject quote is an extraction-depth
#      judgement and belongs to /validate-data V6, which grades quote quality — grading it
#      here would report a correct citation as a structural defect. It also could not be
#      satisfied in general: a share of emails.db bodies are mojibake, so for those the
#      subject is the only legible text in the record and no body quote can ever exist.
#      A leading "Subject: " label on the quote is stripped before comparing.
#   6. SEARCH THE HEADERS, not just subject+body. A milestone legitimately quotes an
#      email's From line verbatim to evidence an address change ('"Ngozi Okonkwo
#      <ngozi.o@example.com>"'), and that string exists only in `sender`. Testing it
#      against subject+body reports a correct, exactly-resolved citation as a mismatch.
#      `recipient` is included for the same reason.
#   7. ATTRIBUTE THE LEADING QUOTE TO THE FIRST PARENTHETICAL THAT FOLLOWS IT. Rule 4
#      pairs a quote with its own citation only when the two are adjacent (`"q" (cite)`).
#      When anything sits between them — a bare timestamp, as in '"To the coast" 2015-11-09T09:30
#      (Google Calendar); … (emails.db:rowid=1003)' — PAIR does not match, the fallback
#      fires, and the leading quote is tested against an emails.db row that was cited for a
#      DIFFERENT clause of the same field. So before falling back, find the first `(...)`
#      after the leading quote: if it does not name emails.db, that quote belongs to another
#      corpus and this check must not touch it. Without this, every milestone that quotes
#      one source and corroborates from email is a guaranteed false positive.
#   8. A MOJIBAKE BODY CANNOT BE MATCHED CHARACTER-FOR-CHARACTER. Part of emails.db has
#      punctuation mangled by a legacy encoding round-trip (a hyphen arriving as
#      '√'), so a correctly-read quote can never equal the stored bytes.
#      When a cited body carries mojibake markers, retry the comparison with every
#      non-alphanumeric character removed from both sides. A quote that matches modulo
#      punctuation IS present; the residual difference is corpus damage, not a citation
#      defect. The relaxation is gated on mojibake detection so it never loosens the check
#      for ordinary rows.
PAREN=re.compile(r'\(([^()]*emails\.db[^()]*)\)', re.I)
RESOLVABLE=re.compile(r'rowid\s*=\s*\d+|\d{4}-\d{2}-\d{2}T\d{2}:\d{2}')
# The continuation `(?![-\d])` stops a trailing date being read as a second rowid:
# `rowid=1004, 2009-11-10` names ONE row, not rows 1004 and 2009. Without it the
# checker loads an unrelated email and tests the quote against its body too, which
# can accidentally satisfy a citation that is actually wrong.
ROWIDS=re.compile(r'rowid\s*=\s*(\d+(?:\s*[,;]\s*\d+(?![-\d]))*)', re.I)
# A parenthetical that says NO email corroborates the milestone is a negative claim,
# not a citation. It names emails.db precisely to record that the corpus was searched
# and came up empty, so demanding a rowid from it asks for a row that must not exist.
NEGATIVE_CITE=re.compile(r'\b(no|not|without|absent|lacks?)\b[^.;]{0,60}\b(corroborat|email|match|record|entry|hit)', re.I)
ELLIPSIS=re.compile(r'\.\.\.|…')
# quote followed by its own parenthetical citation
PAIR=re.compile(r'"([^"]{3,})"\s*\(([^()]*(?:\([^()]*\))?[^()]*?)\)', re.S)
SUBJECT_LABEL=re.compile(r'^\s*(?:re|fwd?)?\s*:?\s*subject\s*:\s*', re.I)
# Rule 8: markers left by the legacy encoding round-trip that mangled part of emails.db.
# These code points do not occur in clean Russian or English email text.
MOJIBAKE=re.compile(r'[√╚╩⌠■▓░]')

def _alnum(s):
    """Rule 8: collapse to letters and digits only, for a mojibake-tolerant retry."""
    return ''.join(c for c in (s or '') if c.isalnum())

def _norm(s):
    s=unicodedata.normalize('NFKC', s or '')
    for a,b in [(' ',' '),('’',"'"),('‘',"'"),('“','"'),('”','"'),
                ('–','-'),('—','-'),('«','"'),('»','"'),('№','#')]:
        s=s.replace(a,b)
    return re.sub(r'\s+',' ',s).strip().casefold()

con=paths.connect_source('emails.db'); cur=con.cursor()
for i,m in enumerate(ms):
    st=m.get('source_text') or ''
    cites=[c for c in PAREN.findall(st) if not NEGATIVE_CITE.search(c)]
    if not cites: continue
    if not any(RESOLVABLE.search(c) for c in cites):
        violations.append({'type':'CITATION','path':f'milestones[{i}].source_text',
                           'current':cites[0][:70],'fix':'Add a resolvable rowid or ISO timestamp'})
        continue

    # A cited rowid must EXIST, independently of whether any quote is attributed to it.
    # Rule 7 can legitimately decline to test a quote (it belongs to another corpus), and
    # resolvability must not ride along with that decision — otherwise a dead rowid cited
    # for a non-leading clause is never checked at all. Citation = resolvable AND matching;
    # this is the resolvable half, and it is unconditional.
    #
    # Rule 9: COLLECT ROWIDS FROM THE emails.db PARENTHETICALS ONLY, never from the whole
    # field. Corpora number their rows independently, so a milestone that cites telegram
    # and email together ('"..." (telegram.db:rowid=900000) | "..." (emails.db:rowid=52)')
    # carries a telegram rowid far above emails.db's range. Scanning `st` tests that
    # telegram row against the emails table, finds nothing, and reports a dead rowid on a
    # citation that is exactly right. The converse is worse: a foreign rowid that happens
    # to fall inside emails.db's range resolves by coincidence and is silently accepted.
    dead=[r for r in dict.fromkeys(int(x) for c in cites for grp in ROWIDS.findall(c)
                                   for x in re.split(r'[,;]\s*', grp))
          if not cur.execute('SELECT 1 FROM emails WHERE rowid=?', (r,)).fetchone()]
    if dead:
        violations.append({'type':'CITATION','path':f'milestones[{i}].source_text',
                           'current':f'rowid={dead[0]} does not exist','fix':'Re-resolve from source'})
        continue

    # Rule 4: pair each quote with its own citation. Fall back to the whole field when
    # the text is not in `"quote" (cite)` form, so a paraphrase is still checked.
    pairs=[(q,c) for q,c in PAIR.findall(st) if 'emails.db' in c.lower()]
    if not pairs:
        lead=re.match(r'^"(.*?)"', st, re.S)
        # Rule 7: the leading quote is owned by the FIRST parenthetical after it. PAIR
        # requires adjacency, so a bare timestamp between quote and citation defeats it —
        # and then this fallback would test a Timeline/Calendar quote against an emails.db
        # row cited for a different clause. Attribute before testing.
        if lead:
            owner=re.search(r'\(([^()]*)\)', st[lead.end():], re.S)
            if owner and 'emails.db' not in owner.group(1).lower():
                lead=None     # quote belongs to another corpus; not this check's business
        pairs=[(lead.group(1), ' '.join(cites))] if lead else []

    for quote, cite in pairs:
        rids=[int(r) for grp in ROWIDS.findall(cite) for r in re.split(r'[,;]\s*', grp)]
        if not rids:
            rids=[int(r) for grp in ROWIDS.findall(st) for r in re.split(r'[,;]\s*', grp)]
        if not rids:
            continue
        bodies=[]; subjects=[]; headers=[]; missing=[]; mojibake=False
        for r in dict.fromkeys(rids):
            # Rule 6: sender/recipient are part of the cited record. A quote of the From
            # line exists in no other column, and omitting them invents a mismatch.
            row=cur.execute('SELECT subject, body, sender, recipient FROM emails WHERE rowid=?',
                            (r,)).fetchone()
            if row:
                subjects.append(_norm(row[0])); bodies.append(_norm(row[1]))
                headers.append(_norm(row[2])); headers.append(_norm(row[3]))
                if MOJIBAKE.search(row[1] or ''): mojibake=True
            else:
                missing.append(r)
        if not bodies:
            violations.append({'type':'CITATION','path':f'milestones[{i}].source_text',
                               'current':f'rowid={missing[0]} does not exist','fix':'Re-resolve from source'})
            continue
        raw=[_norm(SUBJECT_LABEL.sub('', p)) for p in ELLIPSIS.split(quote)]
        pieces=[p[:60] for p in raw if len(p)>=15]
        if not pieces and raw:                 # whole quote shorter than 15 chars
            pieces=[max(raw, key=len)[:60]]
        pieces=[p for p in pieces if p]
        # Rule 5 + Rule 6: the cited email satisfies the quote from any of its own fields.
        haystacks=bodies+subjects+headers
        absent=[p for p in pieces if not any(p in h for h in haystacks)]
        # Rule 8: a mangled body cannot be matched character-for-character. Retry modulo
        # punctuation, gated on mojibake so clean rows keep the strict comparison.
        if absent and mojibake:
            flat=[_alnum(h) for h in haystacks]
            absent=[p for p in absent if not any(_alnum(p) in f for f in flat)]
        if not absent:
            continue
        violations.append({'type':'CITATION','path':f'milestones[{i}].source_text',
            'current':f'quote absent from cited record {sorted(dict.fromkeys(rids))}'
                      f'{" (mojibake-tolerant retry also failed)" if mojibake else ""}: {absent[0][:40]!r}',
            'fix':'Re-quote contiguously from a cited body'})

by_type=collections.Counter(v['type'] for v in violations)
print(json.dumps({'file':'cross-file references','total':len(violations),
                  'by_type':dict(by_type),'violations':violations[:200]}, indent=2, ensure_ascii=False))
PYEOF
```

**Fix rules for Check 2F:**

| Violation | Auto-fix? | Rule |
|---|---|---|
| `MISSING_FIELD` (milestone id) | Yes | Assign `{date}_{event_slug}`; never renumber an existing id |
| `REF_DANGLING` people_involved | Yes, by key | Resolve on an identity key the ref carries (`telegram_id` → `email` → `phone`), then exact `name`. A `name_variants` match auto-resolves **only when the variant is multi-token AND claimed by one entry** — a single-token variant with one claimant is not identifying, because most single-token variants have exactly one claimant, so "unique to one person" fires on nearly all of them. Leave a single-token match unresolved and report it; remove only if unresolvable |
| `REF_DANGLING` shared_events | Yes | Resolve to a milestone id: exact-date-unique → that id; else the milestone naming this person; else leave and report. A value matching a `folded_milestones[]` id is already resolved and is not a defect |
| `REF_ONEWAY` forward (person lacks the id) | Yes | Append the milestone id to that person's `shared_events` |
| `REF_ONEWAY` backward (milestone lacks the ref) | Yes | Append the `{id, name}` ref to the milestone's `people_involved`, built with `people_refs.make()`. **Resolve the claim before writing it** — a back-reference minted from a shared *date* rather than an event names a person the milestone has nothing to do with, and reciprocating it writes the error into `history.json`. When the evidence does not support the claim, the repair belongs on the `shared_events` side and is the user's call |
| `REF_COLLISION` | **No** | Flag for user. Deleting hundreds of refs is not a structural fix |
| `CITATION` | **No** | Flag for user. Re-resolving needs source reading — never invent a rowid to satisfy the check |

---

## PHASE 3: REPORT

### 3.1 Aggregate Violations

Collect outputs from all Phase 2 checks. Group by file and violation type.

### 3.2 Generate Report

**Report Template:**
```
## Structure Check: [TARGET]

**Mode:** [dry-run | fix]
**Date:** YYYY-MM-DD

### Summary
| File | Total | Extra | Missing | Wrong Type | Invalid Enum | Null Array | Deprecated | Chrono | Structural | Semantic | Ref Dangling | Ref Oneway | Ref Collision | Citation |
|------|-------|-------|---------|-----------|-------------|-----------|-----------|--------|-----------|---------|-------------|-----------|--------------|---------|
| history.json | N | N | N | N | N | N | N | N | N | N | - | - | - | - |
| people.json | N | N | N | N | N | N | N | - | N | N | - | - | - | - |
| active.json | N | N | N | N | N | N | N | - | - | N | - | - | - | - |
| stable.json | N | N | N | N | N | N | N | - | N | - | - | - | - | - |
| cross-file | N | - | N | - | - | - | - | - | - | N | N | N | N | N |
| **Total** | **N** | | | | | | | | | | | | | |

The `cross-file` row is Check 2F's output. Gate S2 requires a count for every violation type in the table above; without that row the template cannot satisfy the gate it is governed by.

### Chronological Order
- Status: SORTED / NOT_SORTED (N issues)
- [First 5 out-of-order pairs if applicable]

### Lifetime Periods
- Periods: N
- Gaps: [list]
- Missing fields: [list]

### Violations Detail (top 20)
| # | File | Path | Type | Current | Fix |
|---|------|------|------|---------|-----|
| 1 | history.json | milestones[42].body_quote | EXTRA_FIELD | "quote..." | Merge into impact |
| 2 | history.json | milestones[5].people_involved | NULL_ARRAY | null | Convert to [] |
...

### Status: [CLEAN | N violations found]
```

### 3.3 Dry-run Stop

If mode is dry-run: present report and stop. Recommend: "Run `/fix-structure` to apply corrections."

---

## PHASE 4: FIX (default; skipped if "dry-run" argument)

### 4.1 Apply Fixes

**CRITICAL: Use python3 for all transformations.** Load entire file, apply all fixes, write back once.

**Fix priority order (within each file):**
1. `DEPRECATED` -- rename/merge fields first (prevents data loss)
2. `WRONG_TYPE` -- fix types (string -> array, etc.)
3. `NULL_ARRAY` -- null -> []
4. `EXTRA_FIELD` -- merge content into schema fields, then remove extra field
5. `MISSING_FIELD` -- add with defaults
6. `REF_DANGLING` -- resolve people_involved / shared_events references (Check 2F table)
7. `REF_ONEWAY` -- add the missing back-reference (Check 2F table)
8. `INVALID_ENUM` -- map to closest valid value or flag; `milestones[].source` uses the Source Enum Remap below, which needs the user's approval before it writes (`docs/history-schema.md` -> Milestone `source` Convention)
9. `CHRONO` -- sort milestones by date
10. `SEMANTIC` / `STRUCTURAL` / `REF_COLLISION` / `CITATION` -- flag for user (do not auto-fix)

**REF_DANGLING and REF_ONEWAY must be applied BEFORE `CHRONO`.** Check 2F records index-based paths (`milestones[i].people_involved`), and the chrono sort reorders the array — apply a 2F fix after the sort and the index points at a different milestone. Slots 6 and 7 keep those paths valid.

### Merge Strategies for EXTRA_FIELD (history.json milestones)

```python
MERGE_MAP = {
    # Extra field -> (target_field, separator)
    'body_quote':       ('source_text_or_impact', ' | Body: '),  # source_text if <100 chars, else impact
    'note':             ('impact', ' | Note: '),
    'notes':            ('impact', ' | Notes: '),
    'user_note':        ('impact', ' | User note: '),
    'audit_note':       ('impact', ' | Audit: '),
    '_audit_note':      ('impact', ' | Audit: '),
    'validation_note':  ('impact', ' | Validation: '),
    'validation':       ('impact', ' | Validation: '),
    'correction':       ('impact', ' | Correction: '),
    'mood':             ('impact', ' | Mood: '),
    'end_date':         ('event', None),   # Special: "(until {date})"
    'date_end':         ('event', None),   # Special: "(until {date})"
    'confidence':       ('verification_level', None),  # Special: map to enum
}

def merge_extra_field(milestone, field_name, merge_map):
    """Merge extra field content into appropriate schema field."""
    value = milestone[field_name]
    if value is None or value == '':
        del milestone[field_name]
        return f"Removed empty {field_name}"

    info = merge_map.get(field_name)
    if not info:
        # Unknown extra field: merge into impact
        current = milestone.get('impact', '')
        milestone['impact'] = f"{current} | {field_name}: {value}" if current else f"{field_name}: {value}"
        del milestone[field_name]
        return f"Merged {field_name} into impact"

    target, separator = info

    # Special cases
    if field_name in ('end_date', 'date_end'):
        event = milestone.get('event', '')
        milestone['event'] = f"{event} (until {value})" if event else f"Event until {value}"
        del milestone[field_name]
        return f"Merged {field_name}={value} into event"

    if field_name == 'confidence':
        if not milestone.get('verification_level'):
            mapping = {'high': 'HIGH', 'medium': 'MEDIUM', 'low': 'LOW'}
            milestone['verification_level'] = mapping.get(str(value).lower(), 'UNVERIFIED')
        del milestone[field_name]
        return f"Mapped confidence={value} to verification_level"

    if target == 'source_text_or_impact':
        st = milestone.get('source_text', '')
        if len(st) < 100:
            target = 'source_text'
        else:
            target = 'impact'

    # Standard merge with separator
    current = milestone.get(target, '')
    milestone[target] = f"{current}{separator}{value}" if current else str(value)
    del milestone[field_name]
    return f"Merged {field_name} into {target}"
```

### Deprecated Field Handling (people.json)

```python
DEPRECATED_PEOPLE = {
    'email':         ('emails',    lambda v: [v] if isinstance(v, str) else v),
    'phone':         ('phones',    lambda v: [v] if isinstance(v, str) else v),
    'facebook_name': ('facebook',  lambda v: v),
    'history_count': ('frequency', lambda v: v),
    'source':        ('sources',   lambda v: [v] if isinstance(v, str) else v),
}
```

### Default Values for MISSING_FIELD

| Field | Default |
|-------|---------|
| `people_involved` | `[]` |
| `shared_events` | `[]` |
| `sources` | `[]` |
| `name_variants` | `[]` |
| `source_text` | `""` (flag for manual review) |
| `impact` | `""` |
| `verification_level` | `"UNVERIFIED"` |
| `category` | `"personal"` (flag for manual review) |

### Source Enum Remap (history.json milestones)

`milestones[].source` is an enum owned by `docs/history-schema.md` → Milestone `source` Convention, which states the four rules this procedure implements: preserve the original before replacing it, classify the whole string, report what cannot be mapped, and get the user's approval before writing. **Read that section before running a mapping pass** — this one carries only the mechanics.

**Classify the whole `source` value; never split it first.** `/extract` permits compounds ("emails + telegram"), and values embed parenthesised prose and row-id lists, so a separator split yields fragments (`4367`, `19:47:52`, `Feb`) that match nothing and make the residue look far larger than it is. Scan the whole string against every signature and emit each canonical token that hits, joined by ` + ` in the order below.

| Signature (case-insensitive, matched anywhere in the string) | Canonical |
|---|---|
| the signatures listed in `eras.md` in the corpus directory | that `extra_sources` token |
| `emails.db`, `email`, `Gmail`, `personal emails`, `business correspondence`, `booking emails` | `emails` |
| `telegram.db`, `telegram` | `telegram` |
| `whatsapp.db`, `whatsapp` | `whatsapp` |
| `notes.db`, `personal journal notes`, `obsidian` | `notes` |
| `usenet.db`, `sources/usenet/`, `.mbox`, `mbox Date` | `usenet` |
| `social.db`, `twitter.js`, `facebook.json`, `instagram.json`, `vk.json` | `social` |
| `instagram` / `vk` / `twitter` / `facebook` **outside** a `social.db`-family value | `instagram` / `vk` / `twitter` / `facebook` |
| `Google Calendar`, `google_calendar`, `calendar.ics`, `calendar` | `calendar` |
| `Timeline`, `inferred from timeline` | `timeline` |
| `Google Drive (…)`, `Google Sheets` | `drive` |
| `contacts.csv`, `contacts` | `contacts` |
| `session` | `session` |
| `user memory`, `user statement`, `user confirmation`, `user correction`, `user clarification`, `user input`, `user report` | `user-memory` |
| `user photos`, `photo EXIF` | `user-photos` |
| `websearch`, `web search` | `web-search` |

Three properties make that table safe to apply:

- **`extra_sources` tokens are tested first.** They may name a retired corpus that a live-corpus signature would otherwise claim alone.
- **A legacy per-platform token is suppressed when `social` already matched.** `facebook.json` is one value, not two sources — `social` is the current token and the per-platform one is the pre-migration spelling of the same corpus. A value naming a platform with no `social.db` signature (`instagram comments`) keeps the legacy token, which `docs/people-schema.md` → Sources Enum still admits for historical entries.
- **Idempotent, and order-independent of CHRONO.** A conforming value is skipped outright, so a second run is a no-op; and the classification keys off the value rather than the array index, so the sort at priority 9 cannot affect it.

**Preservation target: `source_text` if it fits, `impact` if it does not.** Append the original string to `source_text` when it is not already present there and the result stays within the 300-char cap; otherwise append it to `impact` as ` | source (verbatim): <original>`. This is the same fallback the `body_quote` entry of MERGE_MAP uses, and for the same reason — `impact` is uncapped, so preservation never manufactures an E1 violation.

**Anything no signature matches is REPORTED, not guessed.** Those values cite no corpus at all (`calculated`, `inferred from school records`, `implied from context`); there is no canonical token for a derivation, and `verification_level` already carries that fact. Leave the value, list it in the report.

### Chronological Sort Fix

```python
def sort_milestones(data):
    """Sort milestones by parsed date."""
    import re
    def parse_date(d):
        if not d: return (9999, 12, 31)
        d = d.lstrip('~')
        if re.match(r'^\d{4}-\d{4}$', d): return (int(d[:4]), 1, 1)
        q = re.match(r'^(\d{4})-Q(\d)$', d)
        if q: return (int(q.group(1)), (int(q.group(2))-1)*3+1, 1)
        ym = re.match(r'^(\d{4})-(\d{2})$', d)
        if ym: return (int(ym.group(1)), int(ym.group(2)), 1)
        full = re.match(r'^(\d{4})-(\d{2})-(\d{2})$', d)
        if full: return (int(full.group(1)), int(full.group(2)), int(full.group(3)))
        yr = re.match(r'^(\d{4})$', d)
        if yr: return (int(yr.group(1)), 1, 1)
        return (9999, 12, 31)
    data['milestones'].sort(key=lambda m: parse_date(m.get('date', '')))
```

### 4.2 Verify Fixes

After applying all fixes, re-run Phase 2 checks and confirm **zero auto-fixable violations remain**. Auto-fixable means every type except `SEMANTIC`, `STRUCTURAL`, `REF_COLLISION` and `CITATION` — those four are flag-for-user by their own fix rules (see the Check 2F table and Anti-Pattern 10), so they are expected to survive a completed run.

If an auto-fixable violation remains, it is a failure, not a leftover: report it as "unfixed" with the reason it could not be applied. The four flag-only types are listed separately as items for user review, and their surviving count is the number Phase 4.3 reports. This is the same set Gate S4 excludes — the two documents state one rule.

### 4.3 Report Changes

```
## Changes Applied

### history.json
- Merged N body_quote fields into source_text/impact
- Merged N note/notes fields into impact
- Merged N validation_note fields into impact
- Converted N null people_involved to []
- Merged N end_date/date_end into event descriptions
- Sorted N out-of-order milestones
Total fields modified: N across M records

### people.json
- [changes if any]

### active.json
- Removed initialization.pending_extraction (merged into notes)
Total fields modified: N

```

### 4.4 Quality Gates

Run S1-S7 from `.claude/rules/quality-gates.md`.
All gates must PASS. If any FAIL, investigate and fix before completing.

Key gates:
- S1: No schema file differs from `HEAD`, or every differing file is named in `SCHEMA_CHANGES`. Naming a file there is the approval record Mandatory Rule 3 requires; an undeclared schema edit FAILs
- S4: Re-run Phase 2 checks → 0 **auto-fixable** violations. Count violations whose fix rule is auto-fixable — i.e. **exclude `SEMANTIC`, `STRUCTURAL`, `REF_COLLISION` and `CITATION`**, which the Check 2F table and Anti-Pattern 10 mark flag-for-user. Counting those four against `PASS: 0` makes the gate permanently unsatisfiable — they survive a completed run by design — which would make `/fix-structure` non-terminating. Same exclusion as Phase 4.2
- S5: Chronological order verified (run E8 script from quality-gates.md)
- S6: Valid JSON on all 4 profile files

---

## Anti-Patterns to Avoid

1. **Deleting data** -- Never remove a field's content without merging it somewhere. The `EXTRA_FIELD` fix is merge + remove field, not just remove.
2. **Silent fixes** -- Always report what was changed, with before/after.
3. **Read tool on JSON** -- Always use jq or python3. Never use Read tool on profile JSON files.
4. **Modifying schemas** -- Schema files are authoritative. If data does not match schema, fix the data.
5. **Over-merging** -- Use clear separators (` | Note: `, ` | Audit: `) so original field name is preserved in merged text.
6. **Guessing enum mappings** -- If an invalid enum value has no clear mapping, flag for user review instead of guessing.
7. **Skipping verification** -- Always re-run checks after fixes to confirm zero violations.
8. **Deprecated field without type conversion** -- `email` (string) -> `emails` (array) requires wrapping in `[value]`, not just renaming.
9. **Chrono order false positive** -- Must run the check script and show output. Never claim SORTED without verification.
10. **Auto-fixing SEMANTIC violations** -- Semantic issues (e.g., dormant person missing peak_layer) require user judgment. Flag, don't guess.
