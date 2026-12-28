# Source Files Reference

**The contract each source type satisfies: schemas, query patterns, and the traps in each importer.** Referenced by `CLAUDE.md` and every command.

This file describes source *kinds*. The registry of what actually exists in a given installation — Drive IDs, record counts, date ranges, which chat is misnamed — is corpus data and lives beside the corpus, as `sources-inventory.md` in the configured data directory. A count written here would be a frozen snapshot of somebody else's corpus.

## Language

A corpus in a language other than English needs its query language decided per source, not per project: a service export (IMDB, Last.fm, Steam, Usenet) is English whatever the user speaks, while a messenger corpus is in whatever the social circle writes. Mixed corpora (`notes.db`, `social.db`) are filtered by `source` first, because the sub-corpora differ from each other.

Where a source is non-English, `.claude/rules/cyrillic-matching.md` binds: SQLite's `LIKE` and `lower()` fold ASCII only, so a lowercase query fragment silently misses a capitalised sentence start, and the miss is indistinguishable from an absence.

## Live sources (MCP)

MCP integrations give live API access. They complement the local databases rather than replacing them.

| MCP | Best for | Not for |
|-----|----------|---------|
| **Gmail** | Recent mail not yet in `emails.db`, spot-checking a `source_text` quote, finding a specific message, drafting replies | Bulk extraction, counting, date-range analysis — use `emails.db` |
| **Google Calendar** | All calendar queries, schedule lookup, cross-referencing an event date, creating events | — (fully replaces any ICS export) |
| **Google Drive** | Live Sheets/Docs that have no local mirror | Bulk binary downloads — prefer a local DB if one exists |

**Right source, right time.** Historical bulk queries go to SQLite: SQL returns exactly the needed columns and rows, where MCP returns full API objects with metadata. Recent or live data goes to MCP. Writes go to MCP only.

**Gmail MCP constraints:** no batch operations (each body is a separate read), max 500 results per search page, day-level date precision, no COUNT/GROUP BY/JOIN. Search syntax: `from:`, `to:`, `subject:`, `after:YYYY/M/D`, `before:YYYY/M/D`, `has:attachment`, `label:`, `OR`, `-exclude`.

**Google Calendar MCP:** queries history with no time limit via `timeMin`/`timeMax` (RFC3339), auto-expands recurring events into occurrences, reaches shared calendars via `calendarId`, paginates with `nextPageToken`. Set `timeZone` to the user's own.

**Google Drive MCP:** `read_file_content(fileId)` returns markdown (tables for Sheets, text for Docs) in a single call; `download_file_content(fileId, exportMimeType)` returns raw bytes. The text view **lags the file**, so download the bytes before judging a value. When a Sheet exceeds the token budget, export CSV and pipe it through a local filter script.

## Databases (SQLite)

### telegram.db

**Tables:** `chats` (id, telegram_id, name, type, old_group_id), `messages` (chat_id, message_id, date, from_user_id, from_name, text, …), `users` (id, name). No FTS index — use `LIKE` or external grep.

**Chat types:** `personal_chat`, `private_group`, `private_supergroup`, `channel`.

**Attribution is `from_user_id`.** For a forwarded message the author is `forwarded_from`, not the poster.

**Exports include pre-join history**, and can be truncated at the front. Check `MIN(date)` of the user's own messages before reading silence as absence, and `MIN(message_id)` before any "earliest mention" claim.

**There is no membership table.** Departure events lose their target, so posting proves past presence and nothing proves current membership.

**Group migration (private_group → private_supergroup):** Telegram migrates groups automatically and both entries exist with different `telegram_id`s, linked by `chats.old_group_id`. After migration Telegram copies all pre-migration messages to the supergroup, so both have identical messages in the overlap window. Dedup keeps the originals in the old group, matching on date + `from_user_id` + text, falling back to `from_name` when the id is null, and on date + text alone for service messages — sender attribution changes on migration, from a person to a channel. Some supergroups carry history older than the old group's export window; those are not duplicates.

**Excluding a chat is enforced at sync time.** `corpus.toml` names whole chat types (`excluded_chat_types`) and single chats by telegram_id (`excluded_chat_ids`); `is_excluded()` in `scripts/telegram_incremental.py` applies both and `scripts/import_telegram_update.py` imports it, so a Desktop export cannot reintroduce what the live sync skips. The skip fires *before* the chat row is created: a chat present with zero messages reads as new and gets pulled back in full. Excluding a chat does not delete rows already stored. Absence of an excluded chat's material is by design, never a coverage gap to backfill.

**Incremental update:** `scripts/telegram_incremental.py` (Telethon). For an existing chat it fetches messages with id greater than the maximum known; for a new chat, the last 90 days relative to that chat's last message. Dedup runs after import, with confirmation.

**Media is off by default.** A Desktop export taken without media leaves the literal string `(File not included. Change data exporting settings to download.)` in `photo` / `file`; Telethon-synced rows carry `media_type` and no path. Files are pulled per chat and per date range, never corpus-wide:

```bash
python3 scripts/telegram_incremental.py --download-media --chat "<chat>" \
    --from-date 2026-09-01 --to-date 2026-09-16 [--dry-run]
```

`--chat` takes a telegram_id, `db:<internal id>`, or part of a name — an ambiguous name lists every candidate and exits rather than guessing. `--media-types` defaults to `photo`. Files land in `sources/telegram_media/<chat>_<telegram_id>/<date>_<message_id>.<ext>` and the `photo` / `file` column is repointed at the local path; a path from a real Desktop export is never overwritten. Both scoping flags are mandatory in spirit — an unscoped pull over a large corpus is neither wanted nor kind to the API.

**Chat titles drift.** The sync updates `name` whenever Telegram reports a new title, so a name in an older note may no longer match, and a title is never evidence of a chat's topic. Verify content first.

### whatsapp.db

Built from iOS/Android "Email Chat" `.txt` exports in `sources/whatsapp/` by `scripts/build_whatsapp_db.py`. Rebuild is idempotent — it drops and recreates every table. The schema deliberately mirrors telegram.db's column names wherever the concept maps, so extraction SQL works on both.

**Tables:** `chats` (id, name, type, source_file) with type `personal_chat` | `group`; `messages` (chat_id, message_id, type, date, date_unixtime, from_user_id, from_name, text, media_type, file_name, action, has_photo/has_file/has_sticker); `users` (id, name, is_self).

`message_id` is a per-chat sequence invented at import — WhatsApp exports carry no real IDs.

**Media detection:** `<Media omitted>` → `media_type='unknown'` (the export has no filename); `NAME.ext (file attached)` → type inferred from the extension; `live location shared` → `location`.

**Limitations vs telegram.db:** no reactions, no reply or forward threading, no edit timestamps, no file sizes, no stable per-message IDs. Dedup against telegram.db on `date` + `from_name` + `text`.

### social.db

One `posts` table unifying Twitter, Facebook, Instagram and VK (posts, comments, DMs).

| Column | Notes |
|--------|-------|
| `source` | `twitter` \| `facebook` \| `instagram` \| `vk` |
| `type` | `post` \| `reply` \| `comment` \| `dm` |
| `created_date` | ISO 8601 UTC. Indexed. |
| `sender` | Author name. Twitter DMs carry a numeric senderId instead. |
| `is_from_self` | 1 = user, 0 = other, NULL = unknown (Twitter DMs only) |
| `content` | Message text, UTF-8, byte-exact |
| `context` | Thread title / FB post title / "reply to @X" |
| `thread_id` | Groups DMs into conversations. Indexed. |
| `parent_id` | Tweet `in_reply_to_status_id` for replies |
| `source_id`, `media_refs`, `location`, `engagement`, `lang`, `url`, `original_path` | Platform-specific metadata |

```sql
-- own activity in a window
SELECT created_date, source, type, content, context FROM posts
WHERE created_date >= '2020-01-01' AND created_date < '2020-04-01' AND is_from_self = 1
ORDER BY created_date;

-- DMs with one person
SELECT created_date, sender, content FROM posts
WHERE source='facebook' AND type='dm' AND thread_id LIKE '%<handle>%' ORDER BY created_date;

-- non-ASCII content search
SELECT source, created_date, sender, content FROM posts
WHERE content GLOB '*[а-яА-Я]*' AND content LIKE '%searchterm%';
```

**Import notes:** Facebook's UTF-8 double-encoding is fixed at import (no `Ð`/`Ñ` mojibake in the DB); VK Russian is decoded from windows-1251 with HTML-entity emoji unescaped; text-less messages (sticker/photo/reaction only) are not imported.

### notes.db

Single `notes` table (id, source, title, content, created_date, modified_date, category, labels, original_path). Three sub-corpora — **always filter by `source`**, because their date ranges, languages and keying rules all differ.

**Incremental update:** `scripts/import_notes.py --keep <dir> --obsidian <dir>`. Idempotent and never deletes: a note removed from Keep since the last export stays in the DB. `--dry-run` previews, `--report` prints stats. It covers `google_keep` and `obsidian` only.

#### evernote

Imported by a tool that is not in this repository — `import_notes.py` has no `--evernote` mode, so the corpus cannot be re-imported or refreshed.

Dates come from the HTML export (notebook folders, one file per note plus an `Evernote_index.html` each). They are **not near the top of the file**: each note embeds base64 web fonts and inline SVG first. A head-of-file scan finds nothing and reads as "this export has no dates".

```
<meta itemprop="title"   content="Note title">
<meta itemprop="created" content="YYYYMMDDTHHMMSSZ">
<meta itemprop="updated" content="YYYYMMDDTHHMMSSZ">
```

Three properties of the date backfill are load-bearing:

- **Rows match on `original_path`, never on title.** Titles collide and some differ from the filename by formatting. Every evernote row carries `original_path`, equal to the export's own path.
- **Timestamps are stored as UTC, verbatim.** They are not shifted to local time: choosing an offset would move a late-evening note across a day boundary on a guess. Convert at the point of use.
- **`created` is when the note was written, not what it is about.** A note may describe a day months before it was typed. A milestone drawn from such a note dates the event from the content, so a title-derived date and `created_date` legitimately disagree.

#### google_keep

Keep has no API and no MCP. The only route is Google Takeout → select **Keep** only → unzip `Takeout/Keep/` into the notes directory, then run the importer with `--keep`. Unzip with Python's `zipfile` rather than `unzip`, which mangles non-ASCII filenames. Trashed notes (`isTrashed`) are skipped; `.html` siblings and attachment images are ignored, the `.json` being authoritative.

Two traps, both load-bearing:

- **Untitled notes are keyed on `created_date`, not `original_path`.** Takeout names an untitled note after the *export* timestamp, not the note — one export writes a dozen files stamped within the same second holding notes created years apart. Filenames change on every export, so matching on path would duplicate every untitled note on each run.
- **Timestamps carry a fixed offset.** `createdTimestampUsec` / `userEditedTimestampUsec` are epoch UTC and the stored rows are shifted by `--keep-tz-offset-hours`. Changing it breaks the match key and re-inserts every note. The offset need not track the user's real local time — treat these as day-level, not wall-clock.

#### obsidian

A vault directory, optionally mirrored to Drive. `created_date` and `modified_date` both come from the first `YYYY.MM.DD` in the filename, and are NULL when absent. Keyed on `original_path`. Categories map to top-level vault folders.

A Drive-synced local path is readable in Finder but macOS TCC denies terminal access (`Operation not permitted`) unless the terminal has Full Disk Access; read via Drive MCP otherwise, or copy the files out with `osascript` + Finder. Compare Drive and DB counts folder-for-folder before importing — they normally match, and a difference is the only reason to re-run.

## Tabular exports

**Google Contacts CSV** — First/Middle/Last Name, Nickname, Organization (Name/Title/Dept), Birthday, Notes, Labels, up to 4 Emails, up to 2 Phones, Address, Relations, Websites. Cross-reference for `people.json`: match emails and phones to deduplicate people across sources, and read birthdays and organisation for context. Identity precedence is in `docs/people-schema.md` — match on keys, never on names.

**IMDB ratings CSV** — Const, Your Rating, Date Rated, Title, Original Title, URL, Title Type, IMDb Rating, Runtime, Year, Genres, Num Votes, Release Date, Directors.

**Last.fm scrobbles CSV** — uts (Unix timestamp), utc_time, artist, artist_mbid, album, album_mbid, track, track_mbid.

**YouTube Takeout** — `history/watch-history.html`, `history/search-history.html`, `music (library and uploads)/music library songs.csv`. HTML with timestamps, video titles and channel names.

**Steam** — an HTML page saved from the profile, carrying the library with playtime and achievement counts.

## Google Calendar — MCP plus filter script

There is no local ICS export; the Calendar MCP is the only route. Use `gcal_list_events` with `timeMin` / `timeMax` and the user's own `timeZone`.

Raw calendar output is noisy — routines, work timeslots, numeric trackers. `scripts/calendar_filter.py` codifies the noise rules, scoring and `people.json` cross-reference so agents produce consistent, schema-compliant candidates.

```bash
# counts only
python3 scripts/calendar_filter.py --events <saved_gcal_result> \
  --people "$(python3 scripts/paths.py --profile)/people.json" --stats

# tier-A output, ready for /extract Step 4 dedup
python3 scripts/calendar_filter.py --events <saved_gcal_result> \
  --people "$(python3 scripts/paths.py --profile)/people.json" --min-tier A > /tmp/cal_q.json
```

**Filter behaviour**

- **Drops:** birthdays, routines (workout/breakfast/meditation/…), numeric trackers, numbered work slots, recurring 2–4 letter acronyms (project shortcodes), study and prep blocks.
- **Scores:** +2 location, +2 known-person match (with case stemming, so `Эмиля` matches `Эмиль`), +2 travel prefix (`To …` / `На …` / `Встреча`), +1 non-recurring / **−2 recurring**, +1 all-day, −2 errands, −3 study.
- **Tiers:** A (≥3) auto-accept, B (1–2) cross-corroborate only, C (<1) skip.
- **Category:** infers `travel | family | relationship | health | finances | recreation | career | personal` from summary, location and matched names.
- **Output:** `date`, `event`, `category`, `impact=""`, `source="Google Calendar"`, `source_text="\"Title\" (Google Calendar: YYYY-MM-DD \"Title\")"`, `verification_level="MEDIUM"`, `people_involved`.

**Verification upgrade:** MEDIUM → HIGH when `/extract` Step 4 dedup finds a matching entry from `emails.db` or `telegram.db` within ±1 day.

**Three things a calendar cannot tell you**

- **A recurring event is a standing slot, never an occurrence.** A weekly slot is not evidence of any one occurrence. Scoring puts these at −2 so a bare name match lands in tier C; promoting one to a dated milestone needs a message or email corroborating *that specific date*, not the series.
- **A booking is not an event.** A calendar block proves a slot was held, exactly as a ledger row proves money moved — neither proves the thing happened. See `.claude/rules/extraction-standards.md` → Milestone Unit.
- **The `event` text is the calendar title, verbatim.** `build_milestone` copies `summary` into both `event` and `source_text` precisely so the claim cannot outrun its evidence. Rewriting `event` downstream to add an action the title does not contain makes the milestone assert something no source says, and every mechanical gate still passes because the quote itself is faithful. This holds for every source, not just calendar.
