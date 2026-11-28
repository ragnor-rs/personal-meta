# Backfill agent brief

The prompt to give one subagent for one month. Substitute `{MONTH}` throughout and
add a CONTEXT line if a neighbouring month turned up a lead worth chasing.

The agent writes its
own files and returns three lines; the parent never handles the JSON.

---

Extract life milestones for **{MONTH}**. Work in the repository root.

READ FIRST, fully: `.claude/rules/extraction-standards.md` and `.claude/rules/categories.md`.

## Sources

Read BODIES, never subject lines alone.

```
python3 - <<'EOF'
import sys; sys.path.insert(0, 'scripts'); import paths
e=paths.connect_source('emails.db')
for r in e.execute("select rowid,date_parsed,sender,subject,substr(body,1,450) from emails where date_parsed like '{MONTH}%' order by date_parsed"):
    print('MAIL', r)
n=paths.connect_source('notes.db')
for r in n.execute("select rowid,created_date,title,substr(content,1,900) from notes where created_date like '{MONTH}%'"):
    print('NOTE', r)
EOF
```

If the month is telegram-driven, that corpus is too large to read linearly. Work it in
passes: volume per chat per day to find where the signal is, then all of the subject's own
outbound messages in full, then the substantive threads.

```
python3 - <<'EOF'
import sys; sys.path.insert(0, 'scripts'); import paths
t=paths.connect_source('telegram.db')
for r in t.execute("""select c.name, substr(m.date,1,10) d, count(*) n
                      from messages m join chats c on m.chat_id=c.id
                      where m.date like '{MONTH}%' group by 1,2 having n>5 order by d, n desc"""):
    print(r)
EOF
```

**Telegram export shape.** For most chats an export preserves only the subject's own messages —
the interlocutors are absent. Rows with a NULL `from_name` are other people, not the
subject; never attribute those to the subject. Service rows with `action='join_group_by_link'` carry no
text but are hard evidence of a community joined.

Some email bodies may be mojibake. Where a body is
unreadable, a subject-line quote is correct, not lazy. Social-network
notification mails quote the subject's own posts verbatim — mine those; skip bare follower notices.

## Do not duplicate

`jq -r '.milestones[] | select(.date|startswith("{MONTH}")) | "\(.date) \(.event)"' profile/history.json`

## Milestone Unit rule — the part that matters most

One milestone is ONE CHANGE: a decision, an event, a state that shifted. Not the
artifact evidencing it.

- **Never extract**: order, payment or booking confirmations, receipts, invoices,
  subscription renewals, marketing blasts, password resets, account registrations,
  delivery notices, calendar invites, follower notifications. In telegram: link-drops
  with no comment, stickers, single-word replies, and group chatter the subject is a bystander to.
- **Never extract** several entries for steps of one change. Fold them and quote the
  decisive line.
- **Do extract**: decisions and their reasoning, refusals, conflicts, emotional states,
  relationship dynamics, introductions brokered, things shipped, started or abandoned,
  beliefs and values stated, health events, travel actually taken.

## Citation rule

`source_text` must be a quote **actually present in the row you cite** — this is verified
mechanically and a batch is rejected whole if any quote fails. A decisive line often
survives only as a `>`-quoted block inside a later reply: cite the carrier row and quote
text really in it. Prefer text inside a single physical line. Never cite a rowid for text
that lives in another message.

The citation suffix is `(<db>:rowid=N)`, never `id=`: both ingesters match `rowid=` alone,
so an `id=` citation is skipped by the quote check and lands unverified. `telegram.db` and
`whatsapp.db` carry their own `id` column whose value equals the rowid, so select `rowid`
explicitly and cite what it returns.

## Targets

- Count distinct source-active days across all corpora first. Place milestones on more
  than 36% of them (24% if telegram-driven).
- Grain at or below ~1.5 milestones per distinct milestone-day. Do not stack a day.
- If the corpus will not honestly support the target, say so in the notes rather than
  padding. A thin month honestly reported is worth more than invented density.

## Per milestone

`date` (YYYY-MM-DD, the date of the change, which may differ from the mail's date) ·
`event` (one sentence naming what is different afterwards) · `impact` (only what the
source supports — no invented proper nouns, no generalising into a life pattern, no
unverified firsts) · `category` (one of career|relationship|family|health|education|
finances|relocation|travel|recreation|personal|context) · `source` (emails|telegram|
notes|social|calendar, optionally ` + web-search`) · `source_text` (verbatim + a
` (<db>:rowid=N)` suffix, whole field ≤300 chars, quotes stay in their original language) ·
`verification_level` (HIGH = 2+ independent sources, MEDIUM = single source explicit,
LOW = inferred) · `people_involved`: `[]` — the parent assigns person ids.

Non-English entities → WebSearch in their own language first.

## Output — write these two files yourself

`$JOBS/backfill_{MONTH}.json`:

```json
{"month": "{MONTH}", "source_active_days": N, "existing_milestones": N, "milestones": [ ... ]}
```

`$JOBS/notes_{MONTH}.md` — corrections to existing entries (with rowids),
judgement calls, what you deliberately skipped and why, anything a human should decide.

**Do not touch `profile/*.json`.** The parent is the only writer.

Return **three lines only**:

```
{MONTH}: N new milestones
capture X% -> Y%, grain Z
defects in existing entries: N (see notes_{MONTH}.md)
```
