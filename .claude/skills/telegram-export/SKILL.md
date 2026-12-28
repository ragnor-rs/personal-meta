---
name: telegram-export
description: Run the Telegram export into _meta/sources/telegram.db — new messages since the last sync (the default), a specific date-time window, specific chats, or media files. Use when the user invokes the telegram-export skill, asks to sync, update, refresh, export or backfill Telegram, to pull recent messages, to re-fetch a date range or one chat, or to download photos/voice/video from a chat.
---

# Telegram export

One script does all of it: `_meta/scripts/telegram_incremental.py`, run from `_meta/scripts/`. It is the only writer for `_meta/sources/telegram.db`, and `telegram.db` is the only live source DB in this repo. Its tables, group-migration rules and exclusions are documented in `docs/sources.md` → telegram.db.

**Default, when the user just says "sync Telegram" / "выгрузи телеграм":**

```bash
# smoke: skip (live Telegram API — executing this performs a real sync)
cd _meta/scripts && python3 telegram_incremental.py
```

That is: new messages only (each chat resumes from its own last stored message id), every chat, **no media**, excluded chats skipped. Do not add flags the user did not ask for.

## Picking the run

| He asked for | Flags |
|---|---|
| New messages since last time (default) | *(none)* |
| …but only some chats | `--chat "Name"` — repeatable, one per chat |
| A date-time window | `--from-date 2026-08-01 --to-date 2026-08-31` |
| A window in one chat | both of the above |
| Messages older than what's stored for a chat | `--backfill --chat "Name"` |
| The actual files, not just the message text | `--download-media --chat "Name"` + a date range |
| Two chat rows that are one chat upgraded to a supergroup | `--link-migration --chat <supergroup> --chat <old group>` |
| "Show me what it would pull first" | add `--dry-run` |

`--download-media`, `--backfill` and `--link-migration` are separate modes, one at a time. The first two take **exactly one** `--chat`; `--link-migration` takes **exactly two**, in either order, and is resolved by each row's stored `type` rather than by position. It touches one column, makes no API call, and deletes nothing. Everything else is a message sync.

## Scoping by chat

`--chat` takes a telegram_id, `db:<internal id>`, or part of the name — resolved against `telegram.db` first, falling back to the live dialog titles for a chat the DB has never seen. Matching is Unicode case-folded, so Russian names work in either case.

An ambiguous spec stops the run and prints the candidates with their telegram_ids; re-run with the id, never guess which one was meant. A chat the account has **left** keeps its DB rows but has no live dialog, so it cannot be synced at all — say so rather than reporting zero new messages.

Chat types in `excluded_chat_types` and single chats in `excluded_chat_ids` (telegram_ids, both in `corpus.toml`) are excluded unconditionally, including when named explicitly.

## Scoping by date

Dates are **local time**, matching the `date` column in the DB. `YYYY-MM-DD` or `YYYY-MM-DDTHH:MM:SS`; a bare `--to-date` covers that whole day. Either bound may be omitted — `--from-date` alone runs to now, `--to-date` alone runs from the chat's beginning, which on a large chat is a lot of API calls.

A window **replaces** the resume-from-last-id walk rather than narrowing it: the script re-reads the range from the server. Inserts are `INSERT OR IGNORE`, so re-running a window over messages already stored changes nothing — it costs time and API calls, not data. That makes a window the right tool for repairing a stretch that imported badly, and the wrong tool for a routine "what's new".

A window also overrides the `--new-chat-days` reach-back (90 days by default) for chats the DB has not seen before.

## Why a routine sync is fast

`get_dialogs()` returns each chat's top message, so the script compares that id against the stored `MAX(message_id)` locally and skips the chat with **no API call** when nothing is newer. A typical sync therefore touches only the handful of chats that moved, and finishes in seconds rather than making 1,100+ sequential round-trips. The skipped count is printed; report it.

It gives up nothing the old walk kept: message ids are monotonic per chat, and edits or deletions at or below the stored floor were never re-read by a `min_id` walk either. `--force-scan` disables the skip, for when a chat's stored tail is suspect.

## Before and after

- **Back up before anything non-routine.** `cp _meta/sources/telegram.db _meta/sources/telegram.db.bak.$(date +%Y%m%d_%H%M)` before a backfill, a wide window, or a run over hundreds of chats. A plain incremental sync does not need one.
- **Dry-run first for anything big.** `--dry-run` writes nothing — not even the `chats` row for a newly-seen chat — and reports what would be inserted versus what is already on file.
- **Report the real numbers**: messages before → after, chats updated, new chats, errors. The script prints them; pass them through instead of saying "done".
- **Nothing downstream runs automatically.** The sync writes `telegram.db` and stops there. `people.json` refresh (`_meta/scripts/refresh_people.py`) and milestone extraction (`/extract`) are separate, later decisions. (The script attempts an FTS rebuild and silently does nothing — this DB has no `messages_fts` table.)
- **Check the frontier, not the script's word**, before claiming a period is covered: `SELECT MAX(date) FROM messages;` and a per-chat `MAX(date)` for the chats in question.

## Media mode

```bash
# smoke: skip (live Telegram API, and "Name" is a placeholder chat spec)
python3 telegram_incremental.py --download-media --chat "Name" \
    --from-date 2026-08-01 --to-date 2026-08-31 --media-types photo --dry-run
```

Scoped to one chat and one date range on purpose — the corpus is ~1.2M messages. `--media-types` defaults to `photo`; the rest are `video, voice, audio, animation, sticker, document`, or `all`. Files land in `_meta/sources/telegram_media/<chat>_<tg_id>/`, and the DB's `photo` / `file` columns are pointed at them — but only where they were NULL or carried the Desktop export's "(File not included…)" placeholder. A real path from an earlier export is never overwritten.

Always dry-run media first and report the projected byte count; `--media-types all` on an active chat is a large download.

If the run reports messages with no DB row, those are newer than the last sync — run a plain sync, then the media run again.

## Backfill mode

```bash
# smoke: skip (live Telegram API; "Name" and the bracketed flags are placeholders)
python3 telegram_incremental.py --backfill --chat "Name" [--stop-at-id N] [--limit N]
```

Walks **backwards** below the chat's oldest stored `message_id`. The ordinary sync is forward-only, so whatever sits before a chat's first stored message is otherwise unreachable forever — this is the only way to close a front gap. It walks by message id, not by date; `--stop-at-id` is its floor. A chat whose oldest stored `message_id` is far above 1 has a front gap of that size, and closing it is what this mode is for.

## Running it

Run it from a Bash tool call — the sandbox reaches the Telegram API. A full sweep is 1100+ dialogs and runs for minutes, so run it in the background rather than against a timeout.

Credentials and the Telethon session live in `~/.config/personal-telegram/`, outside the repo, and are already set up — no login prompt on a normal run.

**No shell reachable from a session has a TTY, and `!` is no exception.** `ask_yes()` tests `sys.stdin.isatty()`, so every interactive prompt in this script — a login code, the link prompt, the dedup prompt — auto-answers **no** from a Bash tool call and from a `!` command alike. Anything needing a keystroke must be run by the user in a terminal app outside Claude Code; hand him the command and say that is why. Never satisfy one of these prompts with a pty wrapper, a piped `y`, or an invented bypass flag: the gate tests whether a person is present, which his approval of the outcome does not answer.

Two prompts can appear mid-run, and neither is something to decide on his behalf — surface the question with the counts.

- **Dedup**, deleting messages duplicated across a linked pair. Declined, the decision stays open for every later run: the pass re-derives its candidates from `old_group_id` each time.
- **Linking** a newly-seen supergroup to the old `private_group` shell it replaced. Declined, the decision is gone for that pair — `get_or_create_chat()` writes `old_group_id` only in its `INSERT`, so the prompt is offered once and never again. A group created and upgraded between two syncs lands both shells as new in the same run, which puts the prompt out of reach before anyone sees it. `--link-migration` is the only way to link such a pair.
