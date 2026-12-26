## What this changes

<!-- The mechanism, not the finding. -->

## Checks

```
python3 -m py_compile scripts/*.py
python3 scripts/enum_drift.py
python3 scripts/history_check.py
python3 scripts/coverage.py --self-check
python3 scripts/milestone_overlap.py --self-check
python3 scripts/milestone_ids.py
python3 scripts/emotional_keywords.py
```

- [ ] All of the above pass
- [ ] `extract_gates.py` run against a corpus — paste the verdict line, and explain any FAIL
- [ ] No real names, emails, phone numbers, identifiers, chat titles or home paths added anywhere
- [ ] New examples use `docs/example-cast.md`
- [ ] A changed figure was changed in its single source of truth, not in a copy
- [ ] Instruction files state the current rule, with no history

## Gate output

```
```
