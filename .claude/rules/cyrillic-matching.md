# Cyrillic Matching in SQLite

**Single source of truth for case-insensitive matching against Cyrillic text.** Binds on every command that queries `sources/*.db` — `/extract`, `/validate-data`, `/fix-structure` — and on any ad-hoc query.

## The problem

SQLite's `LIKE` is case-insensitive **for ASCII A-Z only**. Against Cyrillic it is case-SENSITIVE, so a lowercase fragment misses a capitalised sentence start:

```sql
SELECT COUNT(*) FROM messages WHERE text LIKE '%трава%';   -- misses "Трава…"
```

The miss is silent and indistinguishable from an absence, which is what makes it dangerous: a zero row count reads as "this is not in the corpus" and gets reported as a fabricated quote, an unextracted month, or a person who was never mentioned.

**`lower()` does not fix it and must never be used for this.** Stock SQLite ships without ICU and folds ASCII only:

```sql
SELECT lower('ЖАР-ПТИЦА');  -- 'ЖАР-ПТИЦА'  — unchanged
SELECT lower('ABCÉ');           -- 'abcÉ'           — ASCII folded, É not
```

So `lower(text) LIKE lower('%Жар-птица%')` folds neither side and degrades to an exact-case match. It is worse than writing no rule at all, because it reads as a safety net while providing none. <!-- history-ok: the banned shape quoted as a specimen -->

## The three correct approaches

**1. Register Python's `str.lower` as a SQL function.** Unicode-aware, keeps the query shape, and is the right answer for any script that holds a connection:

```python
conn.create_function("ulower", 1, lambda s: s.lower() if s else s)
conn.execute("SELECT ... WHERE ulower(name) LIKE ulower(?)", (f"%{spec}%",))
```

**2. Filter in Python.** Pull the candidate rows and test with `needle in text.lower()`. The right answer for an ad-hoc sweep, where registering a function costs more than it saves.

**3. Match a mid-sentence fragment that skips the first character**, sidestepping the leading capital entirely. The right answer when verifying a quote by hand in a one-off query:

```sql
-- CORRECT: leading capital avoided, so case cannot matter
SELECT COUNT(*) FROM messages WHERE text LIKE '%ар-птица%';
-- ALSO CORRECT: collapse newlines when the stored quote joined wrapped lines
SELECT COUNT(*) FROM messages
WHERE replace(replace(text, char(10), ' '), char(13), ' ') LIKE '%рагмент цитаты%';
```

Try **2+ distinct fragments** before concluding a quote is absent. Reserve `lower()` for text known to be ASCII.

## Where this already applies

`scripts/telegram_incremental.py` (chat-title lookup) and `scripts/refresh_people.py` (surname → `telegram_id` matching) both register `ulower`. The second is the one whose failure mode is worst: a case mismatch there means a person never acquires an identity key, and an unkeyed person is then invisible to every ID-first match in `docs/people-schema.md` → Identity Precedence.

## Related

- `.claude/skills/validate-data/SKILL.md` → quote verification, which depends on this
- `.claude/rules/extraction-standards.md` → WebSearch Requirements, which mandates searching entities in their own language
- The writers' quote check is exact and contiguous by design — see `scripts/ingest_corrections.py`. Case-folding does not apply there; a `source_text` quote must match the row verbatim.
