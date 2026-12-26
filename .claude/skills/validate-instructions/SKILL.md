---
name: validate-instructions
description: Verify the instruction surfaces agree with each other and with the code — shared rules exist and are referenced, enum literals match their schema, embedded snippets still run, and no instruction file has accumulated history. Read-only.
---

# Validate Instructions

Verify shared rules exist and instruction files reference them.

## Validation Checks

```bash
echo "=== Check 1: Rule, doc, and command files exist ==="
for ref in .claude/rules/active-schema.md .claude/rules/categories.md .claude/rules/extraction-standards.md .claude/rules/json-reading.md .claude/rules/rating-scale.md .claude/rules/quality-gates.md corpus/eras.example.md corpus/corpus.example.toml docs/history-schema.md docs/people-schema.md docs/sources.md docs/stable-schema.md .claude/skills/extract/SKILL.md .claude/skills/validate-data/SKILL.md .claude/skills/fix-structure/SKILL.md .claude/skills/validate-instructions/SKILL.md; do
  test -f "$ref" && echo "✓ $ref" || echo "✗ MISSING: $ref"
done
```

```bash
echo "=== Check 2: Main and command files reference rules or docs ==="
for file in CLAUDE.md; do
  (grep -q '\.claude/rules\|docs/' "$file" 2>/dev/null) && echo "✓ $file" || echo "✗ $file does NOT reference rules/docs"
done
for f in .claude/skills/*/SKILL.md; do
  [ "$f" = ".claude/skills/validate-instructions/SKILL.md" ] && continue
  (grep -q '\.claude/rules\|docs/' "$f" 2>/dev/null) && echo "✓ $f" || echo "✗ $f does NOT reference rules/docs"
done
```

```bash
echo "=== Check 3: No duplicate tables in CLAUDE.md ==="
grep -n "| File | Records | Date Range |" CLAUDE.md 2>/dev/null && echo "✗ Source DB table duplicated" || echo "✓ No source DB duplication"
grep -n "| \*\*HIGH\*\* | 2+ sources" CLAUDE.md 2>/dev/null && echo "✗ Verification levels duplicated" || echo "✓ No verification levels duplication"
```

```bash
echo "=== Check 4: Key sections in single source of truth ==="
echo "## Categories: $(grep -l '## Categories' .claude/rules/*.md docs/*.md 2>/dev/null | wc -l | tr -d ' ') file(s)"
echo "## Verification Levels: $(grep -l '## Verification Levels' .claude/rules/*.md docs/*.md 2>/dev/null | wc -l | tr -d ' ') file(s)"
echo "## Dunbar Layers: $(grep -l '## Dunbar Layers' .claude/rules/*.md docs/*.md 2>/dev/null | wc -l | tr -d ' ') file(s)"
```

```bash
echo "=== Check 5: No changelogs in any md files ==="
for dir in .claude/rules docs; do
  for f in $dir/*.md; do
    grep -q '^<!-- Changelog:' "$f" 2>/dev/null && echo "✗ CHANGELOG FOUND: $f" || true
  done
done
for f in .claude/skills/*/SKILL.md; do
  [ "$f" = ".claude/skills/validate-instructions/SKILL.md" ] && continue
  grep -q '^<!-- Changelog:' "$f" 2>/dev/null && echo "✗ CHANGELOG FOUND: $f" || true
done
grep -q '^<!-- Changelog:' CLAUDE.md 2>/dev/null && echo "✗ CHANGELOG FOUND: CLAUDE.md" || true
echo "✓ Changelog check complete"
```

```bash
echo "=== Check 6: Scripts and instruction surfaces reference each other ==="
echo "--- forward: every script a surface names exists ---"
grep -rhoE "scripts/[A-Za-z0-9_]+\.(py|sh)" .claude/rules docs .claude/skills CLAUDE.md 2>/dev/null | sort -u | while read -r s; do
  test -f "$s" && echo "✓ $s" || echo "✗ MISSING: $s"
done
echo "--- reverse: every script is named by a surface, or imported by one ---"
python3 - <<'CHECK6EOF'
import re, subprocess
from pathlib import Path

tracked = subprocess.run(["git", "ls-files"], capture_output=True, text=True,
                         check=True).stdout.split()
scripts = sorted(f for f in tracked
                 if f.startswith("scripts/") and f.endswith((".py", ".sh")))
prose = [Path(f).read_text(encoding="utf-8", errors="replace") for f in tracked
         if f.endswith((".md", ".yml")) or Path(f).name == "pre-push"]
src = {s: Path(s).read_text(encoding="utf-8", errors="replace") for s in scripts}

orphans = []
for s in scripts:
    stem, base = Path(s).stem, Path(s).name
    named = any(base in t for t in prose)
    imported = any(re.search(rf"\b(?:import\s+{stem}|from\s+{stem}\s+import)\b", t)
                   for other, t in src.items() if other != s)
    if named:
        print(f"✓ {s}")
    elif imported:
        print(f"✓ {s}  (import-only — an internal module, named by no surface)")
    else:
        print(f"✗ UNREFERENCED: {s}")
        orphans.append(s)
print(f"{len(scripts)} scripts, {len(orphans)} unreferenced")
CHECK6EOF
```

```bash
echo "=== Check 7: Enum drift (schemas vs. hardcoded script literals) ==="
python3 scripts/enum_drift.py
```

```bash
echo "=== Check 8: Snippet smoke run (do the embedded blocks actually work?) ==="
python3 - << 'SMOKEEOF'
import re, sys, hashlib, subprocess, pathlib

FENCE   = re.compile(r'^```(\w+)?\s*$')
SKIP    = re.compile(r'^\s*#\s*smoke:\s*skip\s*\(([^)]*)\)')
NONZERO = re.compile(r'^\s*#\s*smoke:\s*allow-nonzero\s*\(([^)]*)\)')
PRINTS  = re.compile(r'print\(|^\s*(echo|jq|grep|sqlite3|md5|shuf|cat|ls|python3)\b', re.M)

# Backstop for a write block that was never marked: profile data must be byte-identical
# after the run. This does not replace the marker rule — it catches a violation of it.
# Resolve the profile location rather than globbing in-tree `profile/`: that directory is
# only the DEFAULT, and config.toml / $PERSONAL_PROFILE_DIR redirect it. Where it is
# redirected, an in-tree glob matches nothing, every hash comparison is over an empty set,
# and the backstop silently protects no file at all — on exactly the installations whose
# data lives somewhere this check never looks.
sys.path.insert(0, 'scripts')
import paths                                      # noqa: E402
PROFILE = sorted(pathlib.Path(paths.PROFILE_DIR).glob('*.json'))
before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in PROFILE}

fails, ran, skipped = [], 0, 0

SMOKE_TARGETS = sorted(pathlib.Path('.claude/skills').glob('*/SKILL.md')) + [
    pathlib.Path('.claude/rules/quality-gates.md'),   # the gates are runnable code too
]
for path in SMOKE_TARGETS:
    if path.as_posix() == '.claude/skills/validate-instructions/SKILL.md':
        continue                    # hosts Check 8 itself; running it would recurse
    lines = path.read_text().splitlines()
    i = 0
    while i < len(lines):
        m = FENCE.match(lines[i])
        if not (m and m.group(1) in ('bash', 'python')):
            i += 1
            continue
        start, j = i + 1, i + 1
        while j < len(lines) and not lines[j].startswith('```'):
            j += 1
        block, loc, lang = '\n'.join(lines[start:j]), f'{path.parent.name}/{path.name}:{start}', m.group(1)
        i = j + 1
        if not block.strip():
            continue

        first = block.strip().splitlines()[0]
        if SKIP.match(first):
            skipped += 1
            print(f'SKIP {loc:28s} ({SKIP.match(first).group(1)})')
            continue
        tolerate = bool(NONZERO.match(first))

        # bash fence -> bash. python fence -> bash only when it is a `python3 <<EOF` wrapper.
        head = next((l for l in block.splitlines() if l.strip() and not l.strip().startswith('#')), '')
        interp = ['bash'] if (lang == 'bash' or head.strip().startswith('python3')) else ['python3', '-']

        try:
            r = subprocess.run(interp, input=block, capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired:
            fails.append((loc, 'timeout after 300s')); print(f'FAIL {loc:28s} timeout'); continue
        ran += 1
        tail = (r.stderr.strip().splitlines() or [''])[-1][:110]
        if r.returncode != 0 and not tolerate:
            fails.append((loc, f'exit {r.returncode}: {tail}')); print(f'FAIL {loc:28s} exit={r.returncode}  {tail}')
        elif 'Traceback (most recent call last)' in r.stderr:
            fails.append((loc, 'traceback')); print(f'FAIL {loc:28s} traceback')
        elif PRINTS.search(block) and not r.stdout.strip():
            fails.append((loc, 'no stdout from a row-producing block')); print(f'FAIL {loc:28s} empty stdout')
        else:
            note = ' (non-zero tolerated)' if (tolerate and r.returncode) else ''
            print(f'ok   {loc:28s} {len(r.stdout.splitlines())} line(s) stdout{note}')

for p in PROFILE:
    if hashlib.sha256(p.read_bytes()).hexdigest() != before[p]:
        fails.append((str(p), 'PROFILE DATA CHANGED — an unmarked write block ran; add "# smoke: skip (writes)" to it'))
        print(f'FAIL {str(p):28s} profile data changed during the smoke run')

print(f'\nblocks_run={ran} skipped={skipped} failures={len(fails)}')
for loc, why in fails:
    print(f'  {loc}: {why}')
print('PASS' if not fails else 'FAIL')
sys.exit(1 if (fails and '--strict' in sys.argv) else 0)
SMOKEEOF
```

```bash
echo "=== Check 9: History-free instructions ==="
python3 scripts/history_check.py
```

```bash
echo "=== VALIDATION COMPLETE ==="
```

## If Issues Found

**Check 1 (missing rule/doc file):** Check if renamed/deleted, update references.

**Check 2 (no rules reference):** Add reference to the appropriate rules or docs file.

**Check 3 (duplicate table):** Remove table from CLAUDE.md, replace with reference to rules/docs file.

**Check 4 (section in multiple files):** Keep section in ONE file only, replace others with reference.

**Check 5 (changelog found):** Remove the changelog block. Use git history for change tracking.

**Check 6 (missing script):** A rule/doc/command cites a script that isn't there — a quality gate that calls it will fail hard. Restore the script or fix the reference. The list is derived by grep, so it never needs updating by hand.

**Check 6 (unreferenced script):** The reverse direction, and it catches a different defect. A script no surface names is one of two things, and the fix differs: dead code to delete, or a live tool nobody is told to use. The second is the dangerous one — a writer that enforces the schema and refuses unsafe operations earns nothing if the instructions never route anyone to it, and the work gets done by hand-editing the file instead, which is exactly what the writer exists to prevent. Name it where its remedy belongs — beside the gate whose failure it repairs — or delete it. An internal module imported by another script and named by no surface is reported as `import-only` and is not a defect: it has a caller, and the caller is what the surfaces name.

**Both directions always run.** Neither is evidence about the other: the forward half asks whether what the docs promise exists, the reverse asks whether what exists is reachable from the docs. `scripts/leakcheck.py` applies the same rule to its own two directions, for the same reason.

**Check 7 (enum drift):** Schema files are authoritative; the literal in the script is wrong. Fix the script, never the schema.

**Check 8 (snippet smoke run):** A block that silently emits zero rows is indistinguishable from one that works. Checks 1-7 are existence and cross-reference assertions; Check 7 does parse the fenced blocks in `.claude/skills/*/SKILL.md`, but only to compare enum-shaped *literals* against schema text — it never executes anything and has no notion of a shell pipeline, so a `grep`/`jq` one-liner is invisible to D1/D2/D3. Check 6's regex only resolves `scripts/<name>.py` path strings. Nothing else runs, or smoke-tests the output of, the embedded blocks — so without Check 8 a dead one-liner passes every other check.

Check 8 extracts every fenced `bash`/`python` block from `.claude/skills/*/SKILL.md` **and `.claude/rules/quality-gates.md`**, runs it against the real profile and source files, and fails on:

The gates file is in scope because its blocks are not illustration — S1, S5, S6, E6, E7, V7 and the rest are the gate implementations, and a gate that cannot run is worse than no gate: it reports nothing while looking like coverage. Blocks there that legitimately exit non-zero (E7 with no agent metadata) or hold per-session placeholders (V1) carry the same two markers as anywhere else.

| Condition | Why it fails |
|---|---|
| Non-zero exit | The block cannot run as written |
| Traceback in stderr, even with exit 0 | A heredoc can swallow the status; the traceback is the real verdict |
| Empty stdout from a block that prints | The dead-snippet case — the block runs and says nothing |

Interpreter choice is mechanical, not guessed: a `bash` fence runs under bash; a `python` fence runs under bash only when its first non-comment line starts `python3` (the `python3 << 'PYEOF'` wrapper the command files use), otherwise under `python3`. `.claude/skills/validate-instructions/SKILL.md` itself is excluded — Check 8 lives in it and would recurse.

**Opt-outs are explicit markers on the block's first line, never heuristics** — a new block that writes must not be able to slip past unlabelled:

| Marker | Meaning |
|---|---|
| `# smoke: skip (reason)` | Do not run. Use for blocks that write, blocks holding placeholders (`<saved_gcal_result_file>`, a sample person's email), and MCP-dependent examples |
| `# smoke: allow-nonzero (reason)` | Run it, but a non-zero exit is a documented gate verdict rather than a broken snippet (`identity_check.py --strict` exits 1 on a live defect). The traceback and empty-stdout checks still apply |

The check sha256-hashes all four `profile/*.json` before and after the run and fails if any byte changed. That is a backstop for the marker rule, not a substitute: a write block that reached execution has already violated the rule, and the hash tells you which file it touched.

A failure is either a real defect in the snippet — fix it — or a block that needs one of the two markers, added by whoever owns that command file. Blocks fed by a prior pipeline step (`/extract`'s stdin and `/tmp/new_milestones.json` consumers) belong in the `skip` category with the upstream step named as the reason.

Severity rule: anything meaning *"this enum is no longer being checked"* fails. A fuzzy resemblance does not — a false positive there would block an unrelated command.

- **D1 (fails)** — a literal disagrees with its schema. `missing from literal` = values the script will wrongly reject; `stale in literal` = values it will wrongly accept. Both are silent: the script keeps reporting PASS. On a `*_SCHEMA_KEYS` set it is worse than a bad enum, because a schema field absent from the key set is classified `EXTRA_FIELD` and merged away — data loss. Also covers heading-anchored jq arrays (quality-gates E12/E13) and reports when such a gate is deleted outright.
- **D2 (fails)** — a registered literal was not found in any scanned block, so that check has stopped running. Either the block was deleted, or it was renamed/refactored (update `REGISTRY`). This must fail rather than warn: a check that vanished is indistinguishable from a check that always passed.
- **D3 (advisory)** — an unregistered list resembles a real enum. Confirm whether it should match; if it must always match, promote it to `ANCHORED` instead of leaving it to the heuristic.
- **SCHEMA PARSE FAILURE (fails)** — the registry can no longer locate an enum in its schema, meaning the schema's layout changed. Repoint the entry; leaving it unresolved silently stops that enum being checked.

Verify the checker itself still detects drift by running it against a mutated copy:
`python3 scripts/enum_drift.py --root /path/to/copy --strict`

**Check 9 (history in an instruction file):** An instruction file states the rule as it is now. It does not narrate how it got that way. Rewrite the finding in the present tense; do not silence it.

`scripts/history_check.py` scans every instruction surface — `CLAUDE.md`, `.claude/rules/*.md`, `.claude/skills/*/SKILL.md`, `docs/*.md`, and the host's own instruction surfaces when `config.toml` names them (`host_instruction_globs`, see CLAUDE.md → The host project) — for three shapes:

| Rule | Shape | Why it fails |
|---|---|---|
| **H1** | Superseded-version narration — "the previous version", "used to", "an earlier version", "had this backwards" | The reader follows the current rule; the discarded one is noise that reads as instruction | <!-- history-ok: banned shapes quoted as specimens -->
| **H2** | Dated incident report — "as of 2026-08-30", "both defects found on 2026-08-17", "past failure" | A postmortem in a rules file ages into a claim about the world that nobody re-checks | <!-- history-ok: banned shapes quoted as specimens -->
| **H3** | A count that decays — "100 milestones exceed the cap today", "10 of 200 entries", "5 tokens are currently claimed" | The number is true on the day it is written and false afterwards, while still reading as fact | <!-- history-ok: banned shapes quoted as specimens -->

**Keep the rationale, drop the tense.** "Stems are anchored at a word start, so *danger* does not match `anger`" carries everything "the old bare-substring regex scored danger as anger" carried, and stays true. <!-- history-ok: banned shapes quoted as specimens --> A count that justifies a rule generalises the same way: "entries sitting outside the table are common and usually deliberate" needs no denominator.

Data facts are not history: a source's date range, a corpus that was deleted and whose citations survive, an enum value valid only for pre-migration entries. Those describe what the data *is*. A line that genuinely needs a date or a live count — a dated balance snapshot in a domain file — opts out explicitly, and the marker is the reason:

```
### Snapshot (as of Jan 31, 2026) <!-- history-ok: dated balance snapshot, not rule history -->
```

The three patterns are a net for the common shapes, not a proof of absence: prose that narrates a change without any of these markers passes. The rule is the prose above; the check is what makes the frequent cases mechanical.

Verify the checker still detects what it is for by running it against an older tree:
`git archive HEAD~5 | tar -x -C /tmp/old && python3 scripts/history_check.py --root /tmp/old/_meta --strict`
