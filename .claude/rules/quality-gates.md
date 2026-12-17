# Quality Gates

Binary PASS/FAIL checks. Run via Bash tool. All gates must PASS before a command completes. Fix any FAIL immediately.

**Scope is an argument, never a placeholder.** Gates that look at one extraction window take it as `--year 2019` or `--quarter 2026-Q3` — never as a literal hand-substituted into a jq one-liner or a python heredoc, where a partial substitution selects zero milestones and prints `0`, indistinguishable from a clean run. Every gate below prints its denominator, and `scripts/extract_gates.py` hard-FAILs on an empty selection before it scores anything.

---

## Extraction Gates (E1-E24)

Run after `/extract` writes to profile files.

**One command runs most of them:**

```bash
# smoke: allow-nonzero (exits 1 whenever any gate FAILs on live data — that is the verdict, not a broken snippet)
python3 scripts/extract_gates.py --year 2019      # or: --quarter 2026-Q3
```

It selects the in-scope milestones once, aborts with `FAIL: scope selected 0 milestones` if the selection is empty, then prints one line per gate as `E<n>: PASS|FAIL — <count>/<denominator> <detail>` and exits non-zero if any gate FAILs. It covers E1, E2, E5, E8, E9, E10, E12, E13, E16, E17, E18, E19, E20, E21, E22 and E23. E3, E4, E6, E7 and E14 read inputs outside the profile files and are run separately, as documented in their own sections.

E21, E22 and E23 additionally read the source DBs under `--sources-dir` (default `sources/`) through `scripts/density_audit.py`. If that directory is absent they SKIP visibly rather than disappearing from the report.

The script is read-only: it never writes `profile/*.json`.

### E1: source_text present and within the 300-char cap
Covered by `scripts/extract_gates.py`. Counts in-scope milestones whose `source_text` is missing, empty, or longer than the 300-char cap that `.claude/rules/extraction-standards.md` → Source Text Requirement and `docs/history-schema.md` both call MANDATORY.

PASS: 0 of the in-scope milestones

Over-cap entries are **surfaced, never auto-shortened** — truncating a verbatim quote is data loss and stays a human decision, taken quote by quote. The over-cap backlog is a reviewed migration, not something a gate may silently fix.

### E2: verification_level present
Covered by `scripts/extract_gates.py`.

PASS: 0 in-scope milestones with a missing or empty `verification_level`

### E3: first_contact on all people
```bash
jq '[.people[] | select(.first_contact == null or .first_contact == "")] | length' "$(python3 scripts/paths.py --profile)/people.json"
```
PASS: 0

### E4: frequency on all people
```bash
jq '[.people[] | select(.frequency == null)] | length' "$(python3 scripts/paths.py --profile)/people.json"
```
PASS: 0

**The writer for E3, E4 and E18 is `scripts/patch_person.py`.** These three gates name a missing value on a person's own fields, and no other writer can set one: `ingest_backfill.py` writes milestones, `ingest_corrections.py` patches them, `merge_person.py` folds one entry into another and `rename_person.py` changes a name. Applying the fix by editing `people.json` is the hand-edit the writer discipline forbids everywhere else — it bypasses the schema and enum validation the writer performs, and it is how a `sources` token outside the enum or a malformed `first_contact` reaches the file.

### E5: No null arrays
Covered by `scripts/extract_gates.py`. Counts in-scope milestones with `people_involved == null` and people with `shared_events == null`, each against its own denominator.

PASS: both 0

### E6: Coverage ratio
Uses the multi-signal formula from `extraction-standards.md` → Extraction Ratio Formula. Driven by `scripts/coverage.py`, which owns the tier definition; this gate only translates a tier into a verdict.

```bash
SCOPE=2019   # a year (2019) or a single quarter (2026-Q3)
python3 - "$SCOPE" <<'EOF'
import json, subprocess, sys
scope = sys.argv[1]
year = scope.split("-")[0]
cmd = ["python3", "scripts/coverage.py", "--year", year, "--json"]
if "-" not in scope:
    cmd.append("--by-year")
data = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
row = next(r for r in data["rows"] if r["label"] == scope)
verdict = {"GREEN": "PASS", "RED": "FAIL", "YELLOW": "REVIEW", "OVER": "REVIEW",
           "PRE_DIGITAL": "SKIP", "STALE": "REVIEW", "VAGUE_DATE": "REVIEW",
           "EMPTY": "FAIL"}.get(row["status"], "REVIEW")
print(f"scope={scope} expected={row['expected']} actual={row['actual']} "
      f"ratio={row['ratio']} driver={row['driver']} status={row['status']}")
for f in row.get("flags", []):
    print(f"  ! {f}")
print(verdict)
sys.exit(1 if verdict == "FAIL" else 0)
EOF
```
PASS: 🟢 GREEN. 🔴 RED FAILs. 🟡 YELLOW and 🟠 OVER are review triggers — record why the ratio is acceptable before accepting it. ⚪ PRE_DIGITAL SKIPs: a year before the first email has no expected signal at all, so its ratio is an em dash rather than a number — read it as "no verdict", never as 0. ⚫ STALE and 🔵 VAGUE_DATE are review triggers too: STALE means a source DB stopped and the signal it supplied would have set `expected`, so the ratio rests on a denominator known to be too small; VAGUE_DATE means the milestones carry a year with no quarter and cannot be placed in a window.

The mapping uses `.get(..., "REVIEW")`, so a tier added to `coverage.py` later surfaces for review instead of raising `KeyError` and taking the whole gate down with it. A status this gate has never heard of is exactly the thing a human should look at.

Two things this gate reports that a floor-only check cannot:

- **Over-extraction.** The band is two-sided — OVER at ≥150%.
- **A signal that has gone stale.** Any `flags` line means a signal that materially drove the previous period now contributes 0 — emails for any window past the end of `emails.db`, for instance. A missing signal lowers `expected` and inflates the ratio in the passing direction, which is the one direction a coverage ratio cannot notice by itself.

Scope the run to what was actually extracted: a `--quarter` run is graded on that quarter's row, never on the annual aggregate, which blends processed and unprocessed quarters. For a window shorter than a quarter, use `python3 scripts/coverage.py --from-date YYYY-MM-DD --to-date YYYY-MM-DD` and read the window row.

### E7: Milestone count matches agents
Each quarter agent writes its own count into the `extraction_metadata` block it already produces for E14 (`self_review_passed`), adding `milestones_returned`, and `/extract` persists that block to `$JOBS/extract_<scope>_q<N>.json`. This gate sums those files mechanically. It never defaults to zero — with no metadata files it FAILs, rather than comparing against an assumed total and passing on a tautology.

```bash
# smoke: allow-nonzero (absence of agent metadata is this gate's documented FAIL, not a broken snippet)
SCOPE=2019   # a year (2019) or a single quarter (2026-Q3)
python3 - "$SCOPE" <<'EOF'
import json, sys
sys.path.insert(0, "scripts")
import paths
scope, outdir = sys.argv[1], paths.OUTPUT_DIR
files = sorted(outdir.glob(f"extract_{scope}_q*.json"))
history = json.load(open(paths.HISTORY))
written = sum(1 for m in history["milestones"] if (m.get("date") or "").lstrip("~").startswith(scope.split("-")[0]))
if not files:
    print(f"agent_metadata_files=0 written={written}")
    print(f"FAIL: no {outdir}/extract_{scope}_q*.json — agent counts were never persisted, so this gate has nothing to compare against")
    sys.exit(1)
total = 0
for f in files:
    meta = json.load(open(f)).get("extraction_metadata", {})
    n = meta.get("milestones_returned")
    if n is None:
        print(f"FAIL: {f} has no extraction_metadata.milestones_returned")
        sys.exit(1)
    total += n
print(f"agent_files={len(files)} agent_total={total} written={written} dedup_drop={total - written}")
if written > total:
    print("FAIL: written exceeds the agent total — possible duplicate write")
    sys.exit(1)
print("PASS" + (f" (dedup dropped {total - written})" if total > written else ""))
EOF
```
PASS: metadata files present AND `written <= agent_total`

Both directions matter, and they are not symmetric. `written` **above** the agent total means milestones were written that no agent returned — a duplicate write, and a FAIL. `written` **below** the total is the normal case: `/extract` Steps 4.1/4.2 dedup across agents and skip milestones already in `history.json`, so the dedup drop is reported, not failed.

### E8: Chronological order
Covered by `scripts/extract_gates.py`, over the whole `milestones` array (not just the scope), with the number of adjacent pairs compared as the denominator.

PASS: 0 out of order

### E9: quarterly_context exists
Covered by `scripts/extract_gates.py`. Required quarters are derived from the run: the quarters the selected milestones actually fall into, and for a whole-year scope the quarters from Q1 up to today's quarter when the year is the current one.

PASS: 0 missing

A quarter that does not exist yet is never required, and a quarter outside the run's own scope is never required. A gate that cannot pass gets waived, and a waived gate is not a gate.

### E10: Emotional content >= 10%
Covered by `scripts/extract_gates.py`. `.claude/rules/extraction-standards.md` → Emotional Content Requirement owns the rule; the stems themselves are installation data and live in `vocab/emotional.toml`, unpublished, with `vocab/emotional.example.toml` as the fallback. `scripts/emotional_keywords.py` owns the matching for every checker, so no two checkers can disagree about what counts as affect.

**The verdict names the vocabulary it used** — `tuned` or `example` — because the thin starter and a calibrated list yield the same shape of line and very different shares.

PASS: >= 10% of in-scope milestones, **when the scope holds at least 10 of them**

SKIP below that minimum. One affect-bearing milestone is `100/N` percent of the scope, so a 10% floor demands more than 10% for every N under 10 and 100% at N=1 — a verdict about the gate's arithmetic rather than about the data. The minimum is owned by `extraction-standards.md` → Emotional Content Requirement and mirrored as `EMOTIONAL_MIN_N`; the gate prints SKIP with its numerator and denominator intact, so a waived scope stays visible instead of reading as a pass. Review such a scope against its enclosing era, where the pooled share means something. Same principle as E9, which never requires a quarter that does not exist.

Three properties of that module are load-bearing: stems are anchored at a word start, so "danger" does not match `anger`; lemma variants (`anxious`, `angry`, `grieving`) are covered; and the scan covers `event` + `impact` + `source_text` — `source_text` is the most affect-dense field and is often the only place the feeling is stated.

### E11: No duplicate people (name)
```bash
jq '[.people[].name] | group_by(.) | map(select(length>1)) | length' "$(python3 scripts/paths.py --profile)/people.json"
```
PASS: 0

**Name-only. Does NOT catch a wrong identity key on a correctly-named entry** — see E15 — and does NOT catch a `name_variants` token claimed by two entries — see E20.

**A confirmed duplicate is folded with `scripts/merge_person.py`, never by hand.** Deciding that two entries are one person stays a user-approved review — see `docs/people-schema.md` → Identity Precedence — but applying that decision is mechanical, and the writer refuses the two shapes where a merge destroys data rather than removing a duplicate: entries carrying *different* identity keys, which means two people whatever the names say, and a merge that would leave a `name_variants` token claimed by a third entry or equal to a third entry's canonical `name` — the C6 hazard in E20, which silently routes later matches to the wrong person. A hand-edit gets neither refusal, and both failures are invisible afterwards.

### E12: Valid categories
Covered by `scripts/extract_gates.py`, whose `VALID_CATEGORIES` literal is registered in `scripts/enum_drift.py` against `.claude/rules/categories.md`.

PASS: 0 in-scope milestones outside the 11-value enum

Worked example, so this file still reads as a runnable reference — a real year, never a placeholder:

```bash
jq '[.milestones[] | select(.date | startswith("2019")) | .category] | map(select(. as $c | ["career","relationship","family","health","education","finances","relocation","travel","recreation","personal","context"] | index($c) | not)) | length' "$(python3 scripts/paths.py --profile)/history.json"
```

### E13: Valid verification_level
Covered by `scripts/extract_gates.py`, whose `VALID_VL` literal is registered in `scripts/enum_drift.py` against `extraction-standards.md` → Verification Levels.

PASS: 0 in-scope milestones outside `HIGH | MEDIUM | LOW | UNVERIFIED`

### E14: Agent self_review_passed
Check all 4 agent outputs: `extraction_metadata.self_review_passed` must be `true`.
PASS: all true

### E15: Identity-key integrity
Enforces the ID-first rule from `docs/people-schema.md` → Identity Precedence, over the whole file (not sampled). A wrong-but-present `telegram_id` passes E11 while silently corrupting every downstream match and `frequency` recompute.

```bash
python3 scripts/identity_check.py --strict
```
PASS: `identity_defects=0` (C1 cross-entry key collision, C2 telegram_id/name mismatch, C3 orphan telegram_id, C5 layer/volume implausible). C4 (intra-entry duplicate email/phone) is hygiene — report, do not block.

C5 is the load-bearing one: when a wrong id is merged in by name, the other person's label usually lands in `name_variants` as well, so C2 passes. Message volume is the tell.

### E16: Milestone id present and unique
Covered by `scripts/extract_gates.py`. `docs/history-schema.md` → Milestones makes `id` MANDATORY and unique across the whole array, and the id convention lives there too — do not write a second slugifier.

PASS: 0 in-scope milestones with a missing `id` AND 0 duplicate `id` values **file-wide**

Uniqueness is checked over the whole array, not the scope, because a newly written id can collide with an old one. Presence is checked in scope, because omitting `id` is the default output shape of extraction, not an occasional slip.

### E17: Cross-reference integrity
Covered by `scripts/extract_gates.py`. Three checks in one gate:

| Check | Scope | PASS |
|-------|-------|------|
| every `people_involved` ref resolves to a `people[]` entry — by `id` first, falling back to name (tolerating `name_variants`) only for a legacy bare-name ref, per `docs/people-schema.md` → Identity Precedence | in-scope milestones | 0 unresolved |
| every id-keyed ref's display `name` equals that person's current `people[].name` | in-scope milestones | 0 stale display names |
| every `people[].shared_events` value resolves to a milestone `id` | whole file — a back-reference can point at a milestone written in an earlier run | 0 unresolved |
| reciprocity in both directions | in-scope milestone ids | 0 forward-only AND 0 backward-only |

A stale display name is not a dangling reference — the id still resolves — but a drifted copy makes `history.json` read wrong to a human, which is the only reason the ref carries a name. `scripts/rename_person.py` refreshes both sides; never hand-edit one.

V7 measures how *many* relationship milestones have a populated `people_involved`, so an unresolvable ref counts as populated there. This gate is the one that resolves a milestone↔person reference mechanically.

**The remedy is additive**: append the missing `id` to the person's `shared_events`, or the missing `{"id", "name"}` ref to the milestone's `people_involved` (built with `scripts/people_refs.py` `make()`). A stale display name is repaired with `scripts/rename_person.py`, which fixes both sides at once. Never delete a reference to make the gate go green.

### E18: dunbar_layer present and valid
Covered by `scripts/extract_gates.py`, and equivalently:

```bash
jq '[.people[] | select(.dunbar_layer == null or ([.dunbar_layer] | inside(["support_5","sympathy_15","affinity_50","active_150","acquaintances_500","recognized_1500","dormant"]) | not))] | length' "$(python3 scripts/paths.py --profile)/people.json"
```
PASS: 0

`dunbar_layer` is the first of the three headline Validation Checks in `docs/people-schema.md`; E3 and E4 enforce the other two. A person written with only `first_contact` and `frequency` is schema-invalid, and `/fix-structure` has no default for `dunbar_layer`, so it cannot auto-fix one — it has to be decided from contact frequency at write time, then applied with `scripts/patch_person.py` as E4 describes.

### E19: Valid milestone source
Covered by `scripts/extract_gates.py`, whose `VALID_SOURCES` literal is registered in `scripts/enum_drift.py` against `docs/people-schema.md` → Sources Enum (plus `extra_sources` in `corpus.toml`; shared with the people-side check).

PASS: 0 in-scope milestones whose `source` has a part outside the enum

`/extract` permits compound values ("emails + telegram"), so a source is split on `+`, `,` and `;` and each part is trimmed before the membership test. **Scope is the extraction window only.** Historical milestones carrying a non-enum value are a separate reviewed migration: those strings carry provenance detail that must not be thrown away to make a gate pass.

### E20: Ambiguous name_variants
```bash
python3 scripts/identity_check.py --strict
```
PASS: whatever `identity_check.py` reports for C6 — 0 blocking findings

C6 flags a lowercased `name_variants` token claimed by more than one entry, and a variant exactly equal to a *different* entry's canonical `name`.

**`name_variants` is not a join key, and no resolution may rest on one.** Every join resolves on `id`, and every match resolves on the identity keys in `docs/people-schema.md` → Identity Precedence. A nickname shared by several people is ordinary, truthful data — two Alexanders really are both «Саша» — so a repeated single-token variant is not a defect and is never reported as one. Consumers index variants as a **multimap and resolve only when exactly one entry claims the token**: `/extract` tier 5 additionally requires the variant to be multi-token, sending anything ambiguous to `candidates` for review rather than auto-matching it.

What C6 is actually for is the shape where the *file contradicts itself* about who someone is — a variant equal to another entry's canonical `name`, which asserts that two entries are one person.

C6 is **blocking** for an entry whose ambiguous variant is its only identity handle (no telegram_id, email or phone) and **advisory** otherwise — the same precedent as C4. Never auto-merge a C6 pair; each one is a hand review. Once the review concludes the pair is one person, `scripts/merge_person.py` applies it — see E11 — and it refuses a merge that would leave the ambiguity in place.

### E21: Grain — no month cut finer than its era
Covered by `scripts/extract_gates.py`, which reuses `scripts/density_audit.py` for both the axis and the threshold, so the rule and the matcher cannot diverge.

PASS: 0 in-scope months whose `grain` (milestones per distinct milestone-day) reaches its era's BLOAT threshold

**Graded per month, never pooled over the scope.** A bloated month beside two thin ones averages to something unremarkable, which is exactly the averaging-away the per-month audit exists to prevent.

**The era baseline excludes the scope being graded.** `density_audit.py` takes medians over every month on file; left alone, a run large enough to move the median would raise its own bar and pass. A gate has to be graded against the file as it stood before the run.

A month below `GRAIN_MIN_MILESTONES` day-dated milestones SKIPs: 3 milestones landing on one day is grain 3.00 and describes the arithmetic rather than the data. Same convention as E10.

E6 cannot see this. A coverage ratio counts milestones against expected and is satisfied by any mix of days; fragmenting one day into twelve entries raises the ratio in the passing direction.

### E22: Capture — no month clustered onto a handful of days
Covered by `scripts/extract_gates.py`, same module and thresholds as E21.

PASS: 0 in-scope months whose `capture` (distinct milestone-days / source-active days) falls to its era's UNDER threshold

A month whose milestones all land in its first week scores GREEN on the coverage ratio while the rest of it is unwritten — the ratio counts milestones, not the days they cover. Capture is the axis that sees it. Months below `CAPTURE_MIN_ACTIVE_DAYS` SKIP.

**The set of UNDER months is not a fixed worklist.** The threshold is a fraction of the era median, and backfilling a thin month moves days out of the low tail, which raises that median. Repairing one month therefore tightens the bar for every other month in the era, and a month sitting just above the old line crosses it. Re-derive the list after each batch instead of working from a copy — the copy is stale the moment the first month lands. This converges rather than oscillating, because the tail shrinks faster than the median climbs, but a run that treats the first list as the whole job will stop short.

### E23: The dominant source was actually read
Covered by `scripts/extract_gates.py`.

PASS: the share of in-scope milestones whose `source` cites the window's dominant signal is at or above the floor

`coverage.py` sets `expected` from whichever signal dominates the window. When that signal barely appears in the `source` field, the extraction drew from somewhere else: the window is underreported at the source level while the ratio, grain and capture are all satisfied by milestones sourced from anywhere. This is the only gate that sees that.

**The floor is cross-driver, not same-driver**, and this is the one place that asymmetry is deliberate. The question is "was the dominant source read?", and the answer must not depend on which source dominates. A same-driver median would be circular here in a way it is not for grain: whole telegram-driven months cite telegram 0% of the time while telegram set their `expected`, so a floor derived from that distribution would ratify the defect it exists to catch. The reference is therefore the highest per-driver median on file, times the same 0.6 multiple `density_audit.py` uses to turn a median into a floor. Scopes below `CITATION_MIN_MILESTONES` SKIP.

---

### E24: Source citation and capture, per month, over the extraction scope

Per-month twin of E22 and E23, and the gate that makes a citation gap binding. Extraction is what reads a corpus, so extraction is what owns the backlog of months whose driving corpus went unread.

```bash
# smoke: allow-nonzero (reports a live verdict; exit 1 is the finding, not a broken snippet)
python3 scripts/backfill_wave.py worklist --scope 2018 --gate            # narrow scope: every failing month
python3 scripts/backfill_wave.py worklist --scope all --sample --gate    # wide scope: a random draw
```

PASS: `V13: PASS` on the tool's verdict line — 0 **graded** months below the citation floor or the capture line. (The tool still prints the label `V13`; the gate is E24.)

`--scope` accepts `YYYY`, `YYYY-QN`, `YYYY-YYYY` or `all`, and narrows **what is reported, never the thresholds**. Both lines are fractions of file-wide era medians; recomputing them from one year in isolation would grade a scope against itself, the circularity E21 and E23 are each built to avoid.

**What the run is graded on — three modes, and the difference is load-bearing:**

| Mode | Graded set | Use |
|------|-----------|-----|
| neither flag | every failing month in scope | a narrow scope, already bounded |
| `--sample [N]` | a random draw of the failing months; bare `--sample` takes `round(sqrt(failing))` | a wide scope — `all` inherits the whole backlog and is otherwise unrunnable |
| `--months m1 m2 …` | exactly those months | **the post-fix re-check** |

**Verify a sampled batch with `--months`, never by re-drawing.** A repaired month leaves the failing pool, so the pool the seed samples from is not the one it sampled from before — a fresh draw returns a different set and can never confirm the batch it was drawn for. The `--sample` output prints the exact `--months` line to use.

**The draw is seeded and the seed is printed.** `--seed` reproduces it. Record the seed and the drawn months in the session entry: a sample nobody can reconstruct cannot be audited.

**The deferred count is printed on the verdict line and must be reported, not swallowed.** `DEFERRED=97` on a PASS means 97 failing months this run did not touch and that remain below the line. A sampled PASS is a statement about the draw, never about the scope.

Two properties make this gate necessary rather than redundant:

- **A per-milestone sample cannot reach it.** A milestone drawn from a 0%-citation month is individually correct — right date, real quote, accurate citation — while its month's dominant corpus went unread. The defect is a per-month absence, and no per-milestone check can see one. That is why `/validate-data`'s V13 and this gate are different gates rather than one.
- **Every count-based check is satisfied by such a month.** Coverage (E6) counts milestones against expected and is satisfied by milestones from anywhere; grain and capture likewise. A month can be GREEN on all of them with its driving corpus never opened.

**Repairs go through `/extract` → Citation back-fill process**, whose writers are `ingest_backfill.py` and `ingest_corrections.py`. Never close a month by editing `source` strings: the driver holds events the cited corpus does not, so a provenance edit greens the number over the same gap.

**Re-derive after every batch, never work from the printed list.** Repairing a month moves the era median, which moves the line for every other month — the same convergence property documented in E22.

**Scope is a commitment.** Every *graded* month must be fixed before the run can close. Run the command above before choosing a scope and read the count.

**E24 PASS on a sampled draw does not imply E22 PASS.** The capture half here takes its era median over every month on file; E22 re-derives the median with the graded scope excluded, which is the stricter line. `python3 scripts/extract_gates.py --year <Y>` is the authority for that axis.

---

## Validation Gates (V1-V13)

Run after `/validate-data` completes all phases. Replace placeholders with session values.

### V1: Sample size
```bash
# smoke: skip (MILESTONE_COUNT / SAMPLE_SIZE are per-session placeholders, substituted at run time)
python3 -c "
import math; N=MILESTONE_COUNT; actual=SAMPLE_SIZE
floor=max(20,round(math.sqrt(N))); required=min(floor,N)
print(f'N={N} floor={floor} required={required} actual={actual}')
print('CENSUS' if required==N else 'SAMPLE', f'coverage={actual/N*100:.0f}%' if N else '')
print('PASS' if actual>=required else 'FAIL')
"
```
PASS: actual >= min(floor, N), where floor = max(20, √N)

**The floor is capped at the population, because a sample cannot exceed it.** The 20-milestone floor assumes an N far above 20; applied to a scope holding fewer it asks for more milestones than exist and fails on data that is fully verified. A census — every milestone in scope checked — is strictly stronger evidence than any sample of the same population, so it passes by covering everything rather than by covering enough.

**Report which mode the run was in.** `CENSUS` is a claim about the whole scope; `SAMPLE` is a claim about the draw and says nothing about what was not drawn. Collapsing the two is how a narrow run comes to read as a wide one.

Same reasoning as V3's pre-email exemption, E9's refusal to require a quarter that does not exist, and E10's `EMOTIONAL_MIN_N`: a gate that conforming data cannot satisfy is measuring its own arithmetic rather than the corpus.

### V2: Sample scope span
Verify samples include dates from first and last year of scope, and at least 1 from the last quarter.
PASS: confirmed

### V3: Pre-email era samples
If scope includes years before the first email (`eras.md` in the corpus directory): count samples with dates in that range.
PASS: >= 3 (or scope excludes them)

### V4: Timeline-source samples
Count sampled milestones with "timeline" in source field (case-insensitive), and count how many the scope holds at all.
PASS: >= min(3, timeline-sourced milestones in scope)

Timeline-sourced milestones are the unverifiable ones — user-authored, with no local corpus to check them against — which is why the gate reaches for them deliberately instead of letting a random draw decide. A scope the Timeline does not cover holds none of them by construction, and the Timeline is a fixed set of Drive documents with known era boundaries (`eras.md` in the corpus directory, and the Drive registry in the data directory), so a scope outside them can never satisfy a flat floor of 3.

**Zero in scope is only exempt once the Timeline is confirmed not to cover that scope.** Zero in a scope the Timeline *does* cover is the opposite of a pass: it means a corpus that carries claims for the period went uncited, which is a source-mix finding for Check 2B and a coverage finding for 2D. Establish which case it is from the era boundaries before accepting the exemption — the count alone cannot tell them apart.

### V5: People verified
Count people.json entries included in sample with first_contact AND frequency checked.
PASS: >= 2

**Sampled.** A 2-person sample out of a large file cannot surface a wrong `telegram_id` on a correctly-named entry — V11 covers that mechanically.

### V6: Email body in queries
All email SQL queries must include `substr(body, 1, 500)`, not just subject.
PASS: confirmed

### V7: people_involved ratio
```bash
python3 << 'EOF'
import json, sys
sys.path.insert(0, 'scripts'); import paths
with open(paths.HISTORY) as f: data=json.load(f)
rf=[m for m in data['milestones'] if m.get('category') in ('relationship','family')]
wp=[m for m in rf if m.get('people_involved') and len(m['people_involved'])>0]
ratio=len(wp)/len(rf)*100 if rf else 100
print(f"people_involved: {len(wp)}/{len(rf)} = {ratio:.1f}%")
print("PASS" if ratio>40 else "FAIL")
EOF
```
PASS: > 40%

**Population only.** This says nothing about whether the names resolve — V12 does that.

### V8: Coverage table
Coverage ratios computed for all years in scope with expected/actual/ratio/status.
PASS: table complete

### V9: Issues found = fixed
Count issues found in Phase 2 vs fixes applied in Phase 4.
PASS: counts match

### V10: Combined score
```bash
python3 -c "
corr=0; comp=0; adh=0  # Replace with actual normalized scores
combined=(corr+comp+adh)/3
print(f'combined={combined:.1f}')
print('PASS' if combined>=8.0 else 'FAIL')
"
```
PASS: >= 8.0

### V11: Identity-key integrity (whole file, not sampled)
Same gate as E15 — validation must run it too, because a 2-person sample out of a large file (V5) cannot surface a wrong `telegram_id` on a correctly-named entry.

```bash
python3 scripts/identity_check.py --strict
```
PASS: `identity_defects=0`. Any C1/C2/C3 finding is a Phase-4 fix, not a deferral.

### V12: Cross-reference resolvability (whole file, not sampled)
Validation-side twin of E17. Mechanical and whole-file: `/validate-data`'s own bidirectionality check is a 3-milestone spot-check, which cannot survey the thousands of `people_involved` and `shared_events` references in the file.

```bash
# smoke: allow-nonzero (V12 reads the E17 line; the script's exit code covers every gate, not this one)
python3 scripts/extract_gates.py --year 2026   # any in-scope year; E17 reports the whole-file reference counts
```
PASS: E17 line reports 0 unresolvable, 0 forward-only, 0 backward-only

**Read the E17 line, not the exit code.** The script exits non-zero if *any* gate fails, and a grain or capture failure elsewhere in the run says nothing about reference resolvability.

Fixes are additive, exactly as in E17.

### V13: Every sampled milestone's citation verifies against the row it names

```bash
# smoke: allow-nonzero (reports a live verdict; exit 1 is the finding, not a broken snippet)
python3 scripts/sample_citations.py --ids /tmp/vd_sample_ids.json
```

PASS: `V13: PASS` — 0 sampled milestones whose citation names a row that is **wrong or absent** (MISMATCH, MISSING_ROW, NOT_ON_FILE)

This is the mechanical half of Check 2A's `source_text` axis, run over the **whole** Phase-1 sample rather than by an agent reading rows and judging quotes "close enough". That judgement is the one step in the pipeline nobody can audit, and it is exactly where a paraphrase presented as a verbatim quote survives — a condensation with words deleted mid-sentence reads as plausible to a human and fails an exact comparison instantly.

The comparison is the same one the writers apply, so anything passing here would be accepted by `ingest_backfill.py`: whitespace and NBSP collapsed for the comparison only, `>` reply markers dropped, `Subject:` recognised as a label rather than quoted text, and a quote split on `...` with every fragment required to be present in the row.

**UNVERIFIABLE is counted and reported separately, and never folded into the pass.** A `(telegram.db:chat=X,date=Y)` citation names a corpus but no row: it looks like provenance and functions as none, so the quote beneath it has never been checked by anything. It does not fail this gate — the milestone may be perfectly correct — but reporting it as verified is how a corpus comes to believe it is checked when much of it is not. Report the count on the verdict line, the same no-silent-caps rule E22 and E6 follow.

`scripts/resolve_citations.py` converts those to `rowid=` form wherever the quote picks out exactly one row in the named corpus, and refuses when several rows match or none does. It never edits a quote — only the citation that points at it.

**NON_DB is not a defect.** `timeline`, `drive`, `calendar`, `session` and `user-memory` have no local corpus, so there is nothing to compare against; V13 says so rather than inventing a verdict, exactly as E6 SKIPs a pre-digital year instead of scoring it 0.

**Per-month citation coverage is not this gate's job** — that is gate E24, which `/extract` owns. This one asks whether the milestones drawn in *this* sample are evidenced by the rows they cite; E24 asks whether a month's dominant corpus was opened at all. Neither can see the other's defect.

---

## Structure Gates (S1-S7)

Run after `/fix-structure` applies fixes.

### S1: Schema files unchanged, or changed by declaration

Schema files are authoritative and `/fix-structure` never edits them, so any change to one during a structure run is either an approved governance edit or an accident. A bare hash list cannot tell those apart — it also relies on someone having written the pre-session hashes down, which makes the gate as reliable as a human's memory. This compares against `HEAD` instead, and requires an approved change to be **named**.

```bash
# smoke: allow-nonzero (reports a live governance verdict; a declared schema change exits 1 until SCHEMA_CHANGES names it)
SCHEMA_CHANGES=""   # space-separated repo-relative schema paths this session is approved to change
python3 - "$SCHEMA_CHANGES" <<'EOF'
import subprocess, sys
from pathlib import Path

declared = set(sys.argv[1].split()) if len(sys.argv) > 1 else set()
SCHEMAS = ["docs/stable-schema.md", ".claude/rules/active-schema.md",
           "docs/people-schema.md", "docs/history-schema.md",
           ".claude/rules/categories.md"]

pfx = subprocess.run(["git", "rev-parse", "--show-prefix"], capture_output=True, text=True)
if pfx.returncode != 0:
    print("FAIL: not inside a git work tree — S1 cannot compare against HEAD")
    sys.exit(1)
prefix = pfx.stdout.strip()

changed, missing = [], []
for rel in SCHEMAS:
    if not Path(rel).exists():
        missing.append(rel); continue
    d = subprocess.run(["git", "diff", "--stat", "HEAD", "--", rel],
                       capture_output=True, text=True)
    if d.returncode != 0:
        print(f"FAIL: git diff failed for {rel}: {d.stderr.strip()}")
        sys.exit(1)
    if d.stdout.strip():
        changed.append((rel, d.stdout.strip().splitlines()[0].strip()))

for rel in missing:
    print(f"  ! MISSING {rel}")
undeclared = [(r, s) for r, s in changed if r not in declared]
for rel, stat in changed:
    print(f"  {'declared' if rel in declared else 'UNDECLARED'}: {stat}")
print(f"schemas={len(SCHEMAS)} changed_vs_HEAD={len(changed)} "
      f"declared={len(declared)} undeclared={len(undeclared)} missing={len(missing)}")
ok = not undeclared and not missing
print("PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
EOF
```

PASS: no schema file differs from `HEAD`, **or** every differing file is named in `SCHEMA_CHANGES`, and none is missing.

Naming a file in `SCHEMA_CHANGES` is the approval record: it makes an intended schema edit a deliberate, visible act rather than a hash the operator is invited to wave through. An edit nobody declared fails, which is the case this gate exists for — Mandatory Rule 3 forbids changing a schema without approval, and until now nothing checked it.

### S2: All violation types checked
Phase 2 report must include a count for every violation type defined in the Violation Types table of `.claude/skills/fix-structure/SKILL.md`. That table is the single source of truth for the list; the block below is the copy this gate reads, and `scripts/enum_drift.py` compares the two on every run.

```
EXTRA_FIELD | MISSING_FIELD | WRONG_TYPE | INVALID_ENUM | NULL_ARRAY | DEPRECATED | SEMANTIC | CHRONO | STRUCTURAL | REF_DANGLING | REF_ONEWAY | REF_COLLISION | CITATION
```

PASS: every type in the Violation Types table of `.claude/skills/fix-structure/SKILL.md` has a count in the report

The number of types lives in exactly one place: that table. A stale copy of the list reports PASS over real violations, which is the failure mode this gate exists to prevent — so the criterion names the table, never a count.

### S3: No data deleted
Extra fields merged into schema fields with separators, not removed.
PASS: confirmed

### S4: Post-fix re-check
Re-run Phase 2 scripts. Count violations whose fix rule is auto-fixable — i.e. exclude SEMANTIC, STRUCTURAL, REF_COLLISION and CITATION, the four types the Violation Types table sends to the user rather than to an auto-fix.

PASS: 0 auto-fixable violations remaining

Report the flagged-for-user count on a separate advisory line (`flagged_for_user=<n>` by type) so excluding those four from the blocking count does not make them disappear. They are S7's business.

The counting sentence and the PASS criterion must name the same set, or the gate is either permanently unsatisfiable or silently dropping real defects. `/fix-structure` Phase 4.4 states the same exclusion; the two must agree.

### S5: Chronological order
Same check as E8, over the whole file: `python3 scripts/extract_gates.py --year <any in-scope year>` and read the E8 line.
PASS: 0 out-of-order

### S6: Valid JSON
```bash
python3 -c "
import json, sys
sys.path.insert(0, 'scripts'); import paths
for f in [paths.HISTORY, paths.PEOPLE, paths.ACTIVE, paths.STABLE]:
    try: json.load(open(f))
    except Exception as e: print(f'FAIL: {f}: {e}'); sys.exit(1)
print('PASS')
"
```
PASS: all parse

### S7: Violations flagged for user
SEMANTIC, STRUCTURAL, REF_COLLISION and CITATION violations presented to user for review, not auto-fixed.
PASS: confirmed

REF_COLLISION and CITATION are here because S4 excludes them from its blocking count. Without this they would be orphaned — neither blocking nor surfaced.
