# JSON File Reading Rules

**MANDATORY: Always use `jq` via Bash tool to read profile/*.json files. Never use the Read tool directly on JSON files.**

## Why

Profile JSON files exceed token limits (people.json = 88K+ tokens, history.json = 80K+). The Read tool will fail or truncate.

## Where these files are

The profile lives outside this repository and its location is configurable — `config.toml`, or `$PERSONAL_PROFILE_DIR`, defaulting to in-tree `profile/`. Resolve it once per shell and use `$P` in every command below, so a redirected corpus does not silently read the wrong file:

```bash
P=$(python3 scripts/paths.py --profile)
```

`python3 scripts/paths.py` with no argument prints both locations and where each setting came from.

## Required Approach by File

| File | Strategy | Example |
|------|----------|---------|
| `active.json` | jq full or filtered | `jq '.' $P/active.json` |
| `stable.json` | jq full or filtered | `jq '.' $P/stable.json` |
| `people.json` | jq with filters ONLY | `jq '[.people[] | select(.dunbar_layer == "support_5")]' $P/people.json` |
| `history.json` | jq with date filters ONLY | `jq '[.milestones[] | select(.date | startswith("2019"))]' $P/history.json` |

## Common jq Queries

### people.json

```bash
# Get close contacts (support_5 + sympathy_15)
jq '[.people[] | select(.dunbar_layer == "support_5" or .dunbar_layer == "sympathy_15")]' "$P/people.json"

# Find person by name (case-insensitive)
jq '.people[] | select(.name | test("Emil"; "i"))' "$P/people.json"

# Get people by layer
jq '[.people[] | select(.dunbar_layer == "support_5")]' "$P/people.json"

# List all names in a layer
jq '[.people[] | select(.dunbar_layer == "sympathy_15")].name' "$P/people.json"

# Get outer circles (acquaintances and recognized)
jq '[.people[] | select(.dunbar_layer == "acquaintances_500" or .dunbar_layer == "recognized_1500")]' "$P/people.json"

# Get dormant ties
jq '[.people[] | select(.dunbar_layer == "dormant")]' "$P/people.json"

# Find ROMANTIC/SEXUAL relationships
jq '.people[] | select(.context // "" | test("ROMANTIC:|SEXUAL:")) | {name, context}' "$P/people.json"

# Count people per layer
jq '[.people[].dunbar_layer] | group_by(.) | map({(.[0]): length}) | add' "$P/people.json"
```

### history.json

```bash
# Get milestones for a year
jq '[.milestones[] | select(.date | startswith("2019"))]' "$P/history.json"

# Get milestones by category
jq '[.milestones[] | select(.category == "relationship")]' "$P/history.json"

# Get quarterly context
jq '.quarterly_context' "$P/history.json"
```

### stable.json

```bash
# Get values
jq '.identity.values_ranked' "$P/stable.json"

# Get ikigai elements
jq '.ikigai' "$P/stable.json"

# Get life chapters
jq '.life_chapters' "$P/stable.json"
```

### active.json

```bash
# Get active goals
jq '.goals' "$P/active.json"

# Get blockers
jq '.blockers' "$P/active.json"
```

## Source databases: never write a bare filename

**A bare `telegram.db` in a query is a bug, including in a one-off.** `sqlite3` and `sqlite3.connect()` both **create** a missing database rather than failing, so a query run from the wrong working directory opens a brand-new empty file, returns zero rows, and reports that as an absence. The symptom is a 0-byte `.db` appearing beside whatever directory the session happened to be in; the resulting verdict is indistinguishable from a genuine absence, which is what makes it worth a rule.

**Resolving the path is not sufficient, and this is the trap.** `sqlite3.connect(paths.SOURCES_DIR / "telegram.db")` still creates an empty file whenever `SOURCES_DIR` itself resolves somewhere unexpected — it fixes the typo but not the mechanism. Only read-only mode refuses to create.

Use the one sanctioned entry point, which resolves the name against `SOURCES_DIR`, fails loudly if the corpus is absent, opens `mode=ro`, and sets the lenient text factory the partially-mojibake corpora need:

```python
import sys; sys.path.insert(0, "scripts"); import paths
conn = paths.connect_source("telegram.db")      # bare filename, never a path
```

It rejects a relative path rather than resolving one, so `connect_source("sources/telegram.db")` raises instead of creating `sources/telegram.db` under the current directory. `write=True` is reserved for the importers that build a corpus.

From the shell, pass `--readonly`, which fails on a missing file instead of creating one:

```bash
S=$(python3 -c "import sys; sys.path.insert(0,'scripts'); import paths; print(paths.SOURCES_DIR)")
sqlite3 --readonly "$S/telegram.db" "SELECT COUNT(*) FROM messages"
```

A `PreToolUse` hook (`.claude/hooks/sqlite3-readonly.sh`) injects `--readonly` into bare `sqlite3` commands, so the CLI is covered even when the flag is forgotten. The hook does not see Python, which is why the helper above exists.

A stray 0-byte `.db` is ignored by `.gitignore` rather than committed, so it never shows up in `git status`. Sweep for one with `python3 scripts/paths.py --strays`.

## Grep as Alternative

For simple text search across any JSON:

```bash
Grep pattern="search_term" path="$P/people.json"
```

## Never Do

```bash
# WRONG - will fail on large files
Read file_path="$P/people.json"

# WRONG - will truncate
Read file_path="$P/history.json" limit=500
```
