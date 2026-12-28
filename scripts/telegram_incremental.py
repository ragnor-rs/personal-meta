#!/usr/bin/env python3
"""
Incremental Telegram export using Telethon.

Connects to Telegram API, finds new messages since the last export,
and inserts them into the existing telegram.db.

Setup (one-time):
    1. Go to https://my.telegram.org → API development tools → Create app
    2. Note your api_id (number) and api_hash (string)
    3. pip3 install telethon
    4. Run: python3 telegram_incremental.py
       (first run will ask for phone number + 2FA code)

Subsequent runs reuse the session file automatically.

Four modes. Media is OFF by default: a plain run downloads no files at all, and
`client.download_media` is reached only from the `--download-media` branch.

    python3 telegram_incremental.py
        Message sync. Walks every dialog and inserts new message text. Media
        columns record what a message carried; no file is fetched.

        Scope it with `--chat` (repeatable) to sync only named chats, and with
        `--from-date` / `--to-date` to re-walk a window instead of resuming from
        each chat's last stored message id. A window is re-readable: inserts are
        INSERT OR IGNORE, so re-running one over messages already stored costs
        API calls and changes nothing.

    python3 telegram_incremental.py --backfill --chat "Name"
        Backwards walk below a chat's oldest stored message — the one gap an
        ordinary forward sync can never close.

    python3 telegram_incremental.py --download-media --chat "Name" \\
        --from-date 2026-08-01 --to-date 2026-08-31
        Media export. Downloads the actual files for ONE chat over ONE date
        range, and points the DB rows at them. The Desktop export was taken
        without media, so those rows carry the literal placeholder
        "(File not included. Change data exporting settings to download.)"
        in `photo` / `file` — this replaces it with a real local path.
        Scoped by design: the corpus is ~1.2M messages and pulling media for
        all of it is neither wanted nor kind to the API.

    python3 telegram_incremental.py --link-migration --chat <supergroup> --chat <old group>
        Weld a supergroup chat row to the old private_group shell it was upgraded
        from. Touches one column and makes no API call. Needed only when both
        shells were first seen in the same sync, which puts the insert-time link
        prompt permanently out of reach — see link_migration_mode().
"""

import argparse
import asyncio
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from telethon import TelegramClient, events
    from telethon.errors import FloodWaitError
    from telethon.tl.types import (
        User, Chat, Channel,
        MessageMediaPhoto, MessageMediaDocument, MessageMediaGeo,
        MessageMediaGeoLive, MessageMediaContact, MessageMediaPoll,
        MessageService,
        PeerUser, PeerChat, PeerChannel,
    )
except ImportError:
    print("Telethon not installed. Run: pip3 install telethon")
    sys.exit(1)


SOURCES_DIR = Path(__file__).parent.parent / "sources"
DB_PATH = SOURCES_DIR / "telegram.db"

# Secrets (session file + API creds) live OUTSIDE the project tree to keep them
# out of any sync/backup that includes _meta/sources/ (e.g. Google Drive).
# Override with $PERSONAL_TG_SECRETS_DIR if you want a different location.
SECRETS_DIR = Path(
    os.environ.get("PERSONAL_TG_SECRETS_DIR")
    or (Path.home() / ".config" / "personal-telegram")
)
SECRETS_DIR.mkdir(parents=True, exist_ok=True)
try:
    SECRETS_DIR.chmod(0o700)
except OSError:
    pass
SESSION_PATH = SECRETS_DIR / "telethon_session"
CREDS_PATH = SECRETS_DIR / "telegram_creds"

# Will be prompted on first run if not set
API_ID = None
API_HASH = None

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

# Default destination for downloaded media, one subdirectory per chat.
MEDIA_DIR = SOURCES_DIR / "telegram_media"

# Chat types never imported, from corpus.toml. The skip fires
# before get_or_create_chat(), so the `chats` row is never recreated either —
# without that, a wiped chat reads as new and gets pulled back in full.
EXCLUDED_CHAT_TYPES = set(paths.CORPUS["excluded_chat_types"])
# Single chats never imported, by telegram_id: a title drifts, an id does not.
EXCLUDED_CHAT_IDS = {abs(int(i)) for i in paths.CORPUS["excluded_chat_ids"]}


def is_excluded(chat_type, tg_id):
    """True for a chat no mode may import, by its type or by its own telegram_id."""
    return (chat_type in EXCLUDED_CHAT_TYPES
            or (tg_id is not None and abs(int(tg_id)) in EXCLUDED_CHAT_IDS))


def refuse_excluded(tg_id, name, chat_type):
    """Stop a single-chat mode aimed at an excluded chat whose old rows still resolve."""
    if is_excluded(chat_type, tg_id):
        raise SystemExit(f"{name} (telegram_id={tg_id}) is excluded in corpus.toml; nothing fetched.")


# What the Desktop export wrote into `photo` / `file` when media was not included.
NOT_INCLUDED = "(File not included. Change data exporting settings to download.)"

# Requested media type -> the media_type values get_media_type() produces.
MEDIA_TYPE_ALIASES = {
    "photo": {"photo"},
    "video": {"video_file", "video_message"},
    "voice": {"voice_message"},
    "audio": {"audio_file"},
    "animation": {"animation"},
    "sticker": {"sticker"},
    "document": {"file"},
}

# Media selection is done client-side, over the plain message history. The
# server-side InputMessagesFilter* variants look like the faster route and return
# zero matches on legacy basic groups — a silent empty result is worse than the
# extra iteration, and the date range already bounds the work.


def load_or_prompt_credentials():
    """Load API credentials from $SECRETS_DIR/telegram_creds, or prompt user.

    Migration: if the legacy in-tree creds file (_meta/sources/.telegram_creds)
    exists, move it to the secrets dir on first run and warn the user.
    """
    legacy_path = SOURCES_DIR / ".telegram_creds"
    if legacy_path.exists() and not CREDS_PATH.exists():
        CREDS_PATH.write_bytes(legacy_path.read_bytes())
        CREDS_PATH.chmod(0o600)
        legacy_path.unlink()
        print(
            f"!! MIGRATED creds: {legacy_path} -> {CREDS_PATH}\n"
            f"   The old file has been deleted from the project tree.\n"
            f"   If your project was synced (Google Drive, etc.), the api_hash\n"
            f"   has likely been exposed — REGENERATE it at https://my.telegram.org."
        )

    if CREDS_PATH.exists():
        lines = CREDS_PATH.read_text().strip().split("\n")
        api_id = int(lines[0].split("=")[1].strip())
        api_hash = lines[1].split("=")[1].strip()
        return api_id, api_hash

    print("First-time setup: enter your Telegram API credentials.")
    print("Get them at https://my.telegram.org → API development tools")
    api_id = int(input("api_id: ").strip())
    api_hash = input("api_hash: ").strip()

    CREDS_PATH.write_text(f"api_id={api_id}\napi_hash={api_hash}\n")
    CREDS_PATH.chmod(0o600)
    print(f"Credentials saved to {CREDS_PATH}")
    return api_id, api_hash


def ask_yes(prompt):
    """Ask a yes/no question, answering NO whenever nobody is there to answer it.

    Both callers guard an irreversible act — deleting rows, or welding a supergroup
    to an old group shell. Run from a wrapper or a pipe there is no terminal, and a
    bare input() would raise EOFError mid-run; declining is the safe reading of
    silence, and the decision stays available on the next interactive run.
    """
    if not sys.stdin or not sys.stdin.isatty():
        print(f"  {prompt} [non-interactive — answering no]")
        return False
    try:
        return input(f"  {prompt} [y/N] ").strip().lower() == "y"
    except EOFError:
        print("  (no input available — answering no)")
        return False


def get_db_state(conn):
    """Load existing chats and their max message IDs from the DB."""
    chat_map = {}  # telegram_id -> {id, name, type, max_msg_id}
    for row in conn.execute("""
        SELECT c.id, c.telegram_id, c.name, c.type, COALESCE(MAX(m.message_id), 0)
        FROM chats c
        LEFT JOIN messages m ON m.chat_id = c.id
        GROUP BY c.id
    """):
        chat_map[int(row[1])] = {
            "id": row[0],
            "name": row[2],
            "type": row[3],
            "max_msg_id": row[4],
        }
    return chat_map


def get_or_create_chat(conn, telegram_id, name, chat_type, chat_map):
    """Get existing chat ID or create new one."""
    if telegram_id in chat_map:
        entry = chat_map[telegram_id]
        if name and name != entry["name"]:
            conn.execute("UPDATE chats SET name = ?, type = ? WHERE id = ?",
                         (name, chat_type, entry["id"]))
            entry["name"] = name
            entry["type"] = chat_type
        return entry["id"], entry["max_msg_id"]

    # Check for migration pair: new supergroup matching an existing private_group by name
    old_group_id = None
    if chat_type == "private_supergroup":
        row = conn.execute(
            "SELECT id FROM chats WHERE name = ? AND type = 'private_group'", (name,)
        ).fetchone()
        if row and ask_yes(f"Link '{name}' supergroup to old private_group (id={row[0]})?"):
            old_group_id = row[0]

    cursor = conn.execute(
        "INSERT INTO chats (telegram_id, name, type, old_group_id) VALUES (?, ?, ?, ?)",
        (telegram_id, name, chat_type, old_group_id),
    )
    new_id = cursor.lastrowid
    chat_map[telegram_id] = {
        "id": new_id, "name": name, "type": chat_type, "max_msg_id": 0,
    }
    return new_id, 0


def ensure_user(conn, user_id, name, users_cache):
    """Ensure user exists in users table."""
    if user_id is None:
        return None
    if user_id not in users_cache:
        existing = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
        if not existing:
            conn.execute("INSERT INTO users (id, name) VALUES (?, ?)", (user_id, name))
        elif name:
            conn.execute("UPDATE users SET name = ? WHERE id = ?", (name, user_id))
        users_cache.add(user_id)
    return user_id


def get_sender_name(msg):
    """Extract sender display name from a Telethon message."""
    sender = msg.sender
    if sender is None:
        return None
    if isinstance(sender, User):
        parts = [sender.first_name or "", sender.last_name or ""]
        return " ".join(p for p in parts if p) or None
    if isinstance(sender, (Chat, Channel)):
        return sender.title
    return None


def get_sender_id(msg):
    """Extract sender numeric ID."""
    if msg.sender_id:
        return msg.sender_id
    return None


def classify_chat(entity):
    """Classify a Telethon entity into our chat type scheme."""
    if isinstance(entity, User):
        if entity.is_self:
            return "saved_messages"
        return "personal_chat"
    if isinstance(entity, Chat):
        return "private_group"
    if isinstance(entity, Channel):
        if entity.megagroup:
            return "private_supergroup"
        return "channel"
    return "unknown"


def get_telegram_id(dialog):
    """Get the numeric telegram ID for a dialog entity."""
    entity = dialog.entity
    if isinstance(entity, User):
        return entity.id
    if isinstance(entity, Chat):
        return entity.id
    if isinstance(entity, Channel):
        return entity.id
    return None


def format_date(dt):
    """Format datetime to match existing DB format: YYYY-MM-DDTHH:MM:SS"""
    if dt is None:
        return None
    # Telethon returns timezone-aware datetimes (UTC)
    # Convert to local time to match existing data format
    local_dt = dt.astimezone()
    return local_dt.strftime("%Y-%m-%dT%H:%M:%S")


def get_media_type(msg):
    """Extract media_type matching the existing DB scheme."""
    if msg.media is None:
        return None
    if isinstance(msg.media, MessageMediaPhoto):
        return "photo"
    if isinstance(msg.media, MessageMediaDocument):
        doc = msg.media.document
        if doc:
            for attr in doc.attributes:
                attr_name = type(attr).__name__
                if attr_name == "DocumentAttributeSticker":
                    return "sticker"
                if attr_name == "DocumentAttributeAnimated":
                    return "animation"
                if attr_name == "DocumentAttributeVideo":
                    if getattr(attr, "round_message", False):
                        return "video_message"
                    return "video_file"
                if attr_name == "DocumentAttributeAudio":
                    if getattr(attr, "voice", False):
                        return "voice_message"
                    return "audio_file"
            return "file"
    if isinstance(msg.media, (MessageMediaGeo, MessageMediaGeoLive)):
        return "geo"
    if isinstance(msg.media, MessageMediaContact):
        return "contact"
    if isinstance(msg.media, MessageMediaPoll):
        return "poll"
    return "unknown_media"


def insert_message(conn, msg, chat_id, users_cache, stats):
    """Insert a single Telethon message into the DB."""
    msg_id = msg.id
    sender_name = get_sender_name(msg)
    sender_id = get_sender_id(msg)

    ensure_user(conn, sender_id, sender_name, users_cache)

    is_service = isinstance(msg, MessageService)
    msg_type = "service" if is_service else "message"
    date_str = format_date(msg.date)
    date_unixtime = int(msg.date.timestamp()) if msg.date else None
    text = msg.message or ""

    reply_to_msg_id = None
    if msg.reply_to:
        reply_to_msg_id = getattr(msg.reply_to, "reply_to_msg_id", None)

    # Forwarding
    forwarded_from = None
    forwarded_from_id = None
    is_forwarded = 0
    if msg.forward:
        is_forwarded = 1
        fwd = msg.forward
        if fwd.sender:
            if isinstance(fwd.sender, User):
                parts = [fwd.sender.first_name or "", fwd.sender.last_name or ""]
                forwarded_from = " ".join(p for p in parts if p)
            elif isinstance(fwd.sender, (Chat, Channel)):
                forwarded_from = fwd.sender.title
        forwarded_from_id = str(fwd.sender_id) if fwd.sender_id else None

    # Edited
    edited_str = format_date(msg.edit_date) if msg.edit_date else None
    edited_unixtime = int(msg.edit_date.timestamp()) if msg.edit_date else None

    # Media
    media_type = get_media_type(msg)
    mime_type = None
    sticker_emoji = None
    photo = None
    has_photo = 0
    has_file = 0
    has_sticker = 0

    if msg.media:
        if isinstance(msg.media, MessageMediaPhoto):
            has_photo = 1
        if isinstance(msg.media, MessageMediaDocument) and msg.media.document:
            doc = msg.media.document
            mime_type = doc.mime_type
            has_file = 1
            for attr in doc.attributes:
                if type(attr).__name__ == "DocumentAttributeSticker":
                    has_sticker = 1
                    sticker_emoji = getattr(attr, "alt", None)

    # Location
    latitude = None
    longitude = None
    if isinstance(msg.media, (MessageMediaGeo, MessageMediaGeoLive)):
        geo = msg.media.geo
        if geo:
            latitude = geo.lat
            longitude = geo.long

    # Contact
    contact_first = None
    contact_last = None
    contact_phone = None
    if isinstance(msg.media, MessageMediaContact):
        contact_first = msg.media.first_name
        contact_last = msg.media.last_name
        contact_phone = msg.media.phone_number

    # Poll
    poll_json = None
    if isinstance(msg.media, MessageMediaPoll):
        poll_data = {
            "question": msg.media.poll.question.text if msg.media.poll.question else "",
            "answers": [
                a.text.text if hasattr(a.text, 'text') else str(a.text)
                for a in (msg.media.poll.answers or [])
            ],
        }
        poll_json = json.dumps(poll_data, ensure_ascii=False)

    # Reactions
    reactions_json = None
    if hasattr(msg, "reactions") and msg.reactions and msg.reactions.results:
        reactions_data = []
        for r in msg.reactions.results:
            emoticon = getattr(r.reaction, "emoticon", None)
            if emoticon:
                reactions_data.append({"emoji": emoticon, "count": r.count})
        if reactions_data:
            reactions_json = json.dumps(reactions_data, ensure_ascii=False)

    # Service message fields
    action = None
    actor = None
    actor_id = None
    action_duration = None
    discard_reason = None
    if is_service and msg.action:
        action = type(msg.action).__name__.replace("MessageAction", "").lower()
        actor = sender_name
        actor_id = str(sender_id) if sender_id else None

    try:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO messages (
                chat_id, message_id, type, date, date_unixtime,
                from_user_id, from_name, text,
                reply_to_message_id, reply_to_peer_id,
                is_forwarded, forwarded_from, forwarded_from_id, saved_from,
                edited, edited_unixtime,
                media_type, mime_type, file, file_name, file_size,
                duration_seconds, width, height, sticker_emoji, photo, media_spoiler,
                latitude, longitude, live_location_period_seconds,
                contact_first_name, contact_last_name, contact_phone, contact_vcard,
                poll_json, reactions_json,
                via_bot, inline_bot_buttons_json,
                action, actor, actor_id, action_duration_seconds, discard_reason,
                has_photo, has_file, has_sticker
            ) VALUES (
                ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?,
                ?, ?, ?, ?,
                ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?,
                ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?
            )""",
            (
                chat_id, msg_id, msg_type, date_str, date_unixtime,
                sender_id, sender_name, text,
                reply_to_msg_id, None,  # reply_to_peer_id
                is_forwarded, forwarded_from, forwarded_from_id, None,  # saved_from
                edited_str, edited_unixtime,
                media_type, mime_type, None, None, None,  # file, file_name, file_size
                None, None, None, sticker_emoji, photo, 0,  # duration, w, h, ..., media_spoiler
                latitude, longitude, None,  # live_location_period
                contact_first, contact_last, contact_phone, None,  # vcard
                poll_json, reactions_json,
                None, None,  # via_bot, inline_bot_buttons
                action, actor, actor_id, action_duration, discard_reason,
                has_photo, has_file, has_sticker,
            ),
        )
        if cursor.rowcount > 0:
            stats["inserted"] += 1
            return True
        else:
            stats["skipped"] += 1
            return False
    except Exception as e:
        stats["errors"] += 1
        if stats["errors"] <= 20:
            print(f"  Error on msg {msg_id}: {e}")
        return False


def slugify(name):
    """Filesystem-safe directory name. Non-ASCII is kept: chat titles are often
    not Latin, and transliterating them makes a directory nobody recognises."""
    s = re.sub(r"[^\w\-. ]", "_", name or "chat", flags=re.UNICODE).strip(" ._")
    return (s or "chat")[:60]


def parse_day(value, end_of_day=False):
    """Parse a YYYY-MM-DD (or full ISO) argument as LOCAL time, aware.

    The DB stores local-time strings and Telethon works in UTC; parsing the
    argument as local is what makes `--from-date 2026-08-01` mean the same day
    the `date` column shows.
    """
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        raise SystemExit(f"Bad date {value!r} — use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS")
    if len(value) <= 10 and end_of_day:
        dt += timedelta(days=1)  # --to-date is inclusive of the whole day
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def find_chats(conn, spec):
    """Every telegram.db chat matching a spec: telegram_id, 'db:7', or (part of) a name.

    Resolution goes through the DB rather than the API because the DB is where the
    names the user actually sees live, and because it can report every candidate
    when a name is ambiguous instead of silently picking one. Returns the rows and
    lets the caller decide what an empty or ambiguous result means — the sync can
    fall back to the live dialog titles, the single-chat modes cannot.
    """
    rows = []
    if spec.startswith("db:"):
        rows = conn.execute(
            "SELECT id, telegram_id, name, type FROM chats WHERE id = ?",
            (int(spec[3:]),),
        ).fetchall()
    elif re.fullmatch(r"-?\d+", spec):
        rows = conn.execute(
            "SELECT id, telegram_id, name, type FROM chats WHERE telegram_id = ?",
            (abs(int(spec)),),
        ).fetchall()
    if not rows:
        rows = conn.execute(
            "SELECT id, telegram_id, name, type FROM chats WHERE name = ?", (spec,)
        ).fetchall()
    if not rows:
        # SQLite's own lower() folds ASCII only, so `lower(name) LIKE lower(?)`
        # does nothing to a Cyrillic chat title and degrades to a case-SENSITIVE
        # match — which is worse than none, because it reads as a safety net.
        # Python's str.lower is Unicode-aware; register it and fold with that.
        conn.create_function("ulower", 1, lambda s: s.lower() if s else s)
        rows = conn.execute(
            "SELECT id, telegram_id, name, type FROM chats WHERE ulower(name) LIKE ulower(?)",
            (f"%{spec}%",),
        ).fetchall()

    return rows


def resolve_chat(conn, spec):
    """find_chats() narrowed to exactly one row, or exit listing the candidates."""
    rows = find_chats(conn, spec)
    if not rows:
        raise SystemExit(f"No chat in telegram.db matches {spec!r}.")
    if len(rows) > 1:
        print(f"{spec!r} matches {len(rows)} chats — re-run with one of these telegram_ids:")
        for cid, tg_id, name, ctype in rows[:20]:
            n = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id = ?", (cid,)).fetchone()[0]
            print(f"  --chat {tg_id}   {name}  ({ctype}, {n} msgs, db:{cid})")
        raise SystemExit(1)
    return rows[0]


def link_migration_mode(conn, specs, dry_run=False):
    """Weld a supergroup chat row to the old private_group shell it was upgraded from.

    get_or_create_chat() writes old_group_id only in its INSERT, so the link is offered
    exactly once per supergroup: on the run that first sees it. A basic group created and
    upgraded between two syncs lands BOTH shells as new in the same run, and from then on
    that branch is unreachable — every later run returns early on the known telegram_id,
    never reaching the prompt. So "the decision stays available on the next interactive
    run" holds for the dedup pass but not for a link whose pair has already both landed,
    and this mode is the only way to close one.

    The dedup pass at the end of a sync reads old_group_id live, so setting it here is
    what arms that pass; this mode deliberately does not delete anything itself.

    Order-free: the two specs are assigned by their stored `type`, not by position.
    """
    resolved = [resolve_chat(conn, s) for s in specs]
    by_type = {}
    for row in resolved:
        by_type.setdefault(row[3], []).append(row)
    sg, og = by_type.get("private_supergroup", []), by_type.get("private_group", [])
    if len(sg) != 1 or len(og) != 1:
        print("--link-migration needs one private_supergroup and one private_group; got:")
        for cid, tg_id, name, ctype in resolved:
            print(f"  {name}  ({ctype}, telegram_id={tg_id}, db:{cid})")
        raise SystemExit(1)

    (sg_id, sg_tg, sg_name, _), (og_id, og_tg, og_name, _) = sg[0], og[0]
    if sg_id == og_id:
        raise SystemExit("Both --chat specs resolved to the same row; nothing to link.")

    current = conn.execute(
        "SELECT old_group_id FROM chats WHERE id = ?", (sg_id,)).fetchone()[0]
    if current == og_id:
        print(f"Already linked: '{sg_name}' (db:{sg_id}) -> db:{og_id}. Nothing to do.")
        return
    if current is not None:
        raise SystemExit(
            f"'{sg_name}' (db:{sg_id}) is already linked to db:{current}, not db:{og_id}. "
            "Re-pointing it would aim the dedup pass at a different shell, so this mode "
            "will not overwrite an existing link — resolve it by hand."
        )

    counts = {}
    for cid in (sg_id, og_id):
        counts[cid] = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE chat_id = ?", (cid,)).fetchone()[0]
    print(f"  supergroup: {sg_name}  (telegram_id={sg_tg}, db:{sg_id}, {counts[sg_id]} msgs)")
    print(f"  old group:  {og_name}  (telegram_id={og_tg}, db:{og_id}, {counts[og_id]} msgs)")

    if dry_run:
        print("  [dry-run] would set old_group_id — nothing written")
        return
    if not ask_yes(f"Link '{sg_name}' supergroup to old private_group (id={og_id})?"):
        print("Skipped link.")
        return
    conn.execute("UPDATE chats SET old_group_id = ? WHERE id = ?", (og_id, sg_id))
    conn.commit()
    print(f"Linked: chats.id={sg_id}.old_group_id = {og_id}")
    print("Run a plain sync from a terminal to let the dedup pass offer any overlap.")


def select_dialogs(conn, dialogs, specs):
    """Narrow the live dialog list to the chats named by --chat, preserving order.

    A spec resolves through telegram.db first, so the ids and names visible in the
    corpus work here exactly as they do for --download-media. A chat the DB has
    never seen has no row to resolve against, so the live dialog titles are matched
    as a fallback — that is the only way to name a brand-new chat.
    """
    by_tg_id = {}
    for d in dialogs:
        tg = get_telegram_id(d)
        if tg is not None:
            by_tg_id.setdefault(tg, d)

    wanted = set()
    for spec in specs:
        hits = [by_tg_id[abs(int(r[1]))] for r in find_chats(conn, spec)
                if abs(int(r[1])) in by_tg_id]
        if not hits:
            if re.fullmatch(r"-?\d+", spec) and abs(int(spec)) in by_tg_id:
                hits = [by_tg_id[abs(int(spec))]]
            else:
                needle = spec.lower()
                hits = [d for d in dialogs if needle in (d.name or "").lower()]
        if not hits:
            raise SystemExit(
                f"No chat matches {spec!r} — not in telegram.db, and no open dialog "
                "carries that name. A chat the account has left keeps its DB rows but "
                "has no live dialog, so it cannot be synced."
            )
        if len(hits) > 1:
            print(f"{spec!r} matches {len(hits)} chats — re-run with one of these telegram_ids:")
            for d in hits[:20]:
                print(f"  --chat {get_telegram_id(d)}   {d.name}  ({classify_chat(d.entity)})")
            raise SystemExit(1)
        wanted.add(get_telegram_id(hits[0]))

    return [d for d in dialogs if get_telegram_id(d) in wanted]


PEER_FOR_TYPE = {
    "personal_chat": PeerUser,
    "saved_messages": PeerUser,
    "private_group": PeerChat,
    "private_supergroup": PeerChannel,
    "channel": PeerChannel,
}


async def get_entity_for(client, tg_id, name, chat_type=None):
    """Resolve a telegram_id to a Telethon entity, falling back to a dialog scan.

    The DB's chat `type` picks the peer class, so a group id is never resolved as
    the user who happens to share that number. get_entity() still needs the peer in
    the session cache, which a fresh session file does not have — hence the sweep.
    """
    peer_cls = PEER_FOR_TYPE.get(chat_type)
    if peer_cls is not None:
        try:
            return await client.get_entity(peer_cls(tg_id))
        except Exception:
            pass
    async for dialog in client.iter_dialogs():
        if get_telegram_id(dialog) == tg_id:
            return dialog.entity
    async for dialog in client.iter_dialogs():
        if (dialog.name or "") == name:
            return dialog.entity
    raise SystemExit(
        f"Could not resolve chat {name!r} (telegram_id={tg_id}) via the API — "
        "it may be a chat the account has left, which keeps its DB rows but has no live entity."
    )


def link_media_in_db(conn, chat_id, msg, rel_path, file_name, stats):
    """Point the DB row at the downloaded file, replacing the export placeholder.

    Only NULL or placeholder values are overwritten — a path from a real Desktop
    export is evidence of where the file came from and is never clobbered.
    """
    row = conn.execute(
        "SELECT photo, file FROM messages WHERE chat_id = ? AND message_id = ?",
        (chat_id, msg.id),
    ).fetchone()
    if row is None:
        stats["no_db_row"] += 1
        return
    photo, file_col = row
    is_photo = isinstance(msg.media, MessageMediaPhoto)
    col = "photo" if is_photo else "file"
    current = photo if is_photo else file_col
    if current and current != NOT_INCLUDED:
        stats["db_kept"] += 1
        return
    if is_photo:
        conn.execute(
            "UPDATE messages SET photo = ?, has_photo = 1 WHERE chat_id = ? AND message_id = ?",
            (rel_path, chat_id, msg.id),
        )
    else:
        conn.execute(
            "UPDATE messages SET file = ?, file_name = COALESCE(file_name, ?), has_file = 1 "
            "WHERE chat_id = ? AND message_id = ?",
            (rel_path, file_name, chat_id, msg.id),
        )
    stats["db_linked"] += 1


async def backfill_mode(client, conn, args):
    """Walk ONE chat backwards from the oldest message already stored.

    The ordinary sync is forward-only on purpose: an existing chat is fetched
    with `min_id = MAX(message_id)`, and a newly-seen chat only reaches back
    `--new-chat-days`. Both are deliberate — a first sighting of a large public
    chat would otherwise pull years of noise. The consequence is that whatever
    sits before a chat's first stored message stays missing for good, because no
    later run ever looks below its own floor.

    This mode is the escape hatch: it fetches `id < MIN(message_id)` for one
    named chat, so a front gap can be closed on demand without widening the
    default for every dialog.
    """
    chat_id, tg_id, chat_name, chat_type = resolve_chat(conn, args.chat[0])
    refuse_excluded(tg_id, chat_name, chat_type)
    lo, hi, have = conn.execute(
        "SELECT MIN(message_id), MAX(message_id), COUNT(*) FROM messages WHERE chat_id = ?",
        (chat_id,),
    ).fetchone()
    print(f"Chat: {chat_name} ({chat_type}, telegram_id={tg_id}, db:{chat_id})")
    if not have:
        raise SystemExit("No rows for this chat yet — run an ordinary sync first.")
    print(f"Holding {have} messages, ids {lo}..{hi}")
    if lo <= 1:
        print("Already starts at id 1 — nothing before it to fetch.")
        return
    floor = args.stop_at_id or 1
    print(f"Fetching ids {floor}..{lo - 1} (walking backwards from {lo})"
          f"{'   [DRY RUN]' if args.dry_run else ''}")

    entity = await get_entity_for(client, tg_id, chat_name, chat_type)
    users_cache = set()
    stats = {"inserted": 0, "skipped": 0, "errors": 0}
    seen = 0
    try:
        async for msg in client.iter_messages(entity, max_id=lo):
            if msg.id < floor:
                break
            seen += 1
            if not args.dry_run and insert_message(conn, msg, chat_id, users_cache, stats):
                if stats["inserted"] % 100 == 0:
                    conn.commit()
                    print(f"    ... {stats['inserted']} inserted")
            if args.limit and seen >= args.limit:
                print(f"  stopping at --limit {args.limit}")
                break
    except FloodWaitError as e:
        print(f"RATE LIMITED: Telegram asked for {e.seconds}s — stopping, rerun to continue")
    if not args.dry_run:
        conn.commit()
    new_lo = conn.execute("SELECT MIN(message_id) FROM messages WHERE chat_id = ?",
                          (chat_id,)).fetchone()[0]
    print(f"\nWalked {seen} messages; inserted {stats['inserted']}, "
          f"skipped {stats['skipped']}, errors {stats['errors']}")
    print(f"Chat now starts at id {new_lo} (was {lo})")


async def download_media_mode(client, conn, args):
    """Download media for one chat over one date range."""
    wanted = [t.strip().lower() for t in args.media_types.split(",") if t.strip()]
    if "all" in wanted:
        wanted, want_all = list(MEDIA_TYPE_ALIASES), True
    else:
        want_all = False
        unknown = [t for t in wanted if t not in MEDIA_TYPE_ALIASES]
        if unknown:
            raise SystemExit(
                f"Unknown --media-types {unknown} — choose from "
                f"{', '.join(sorted(MEDIA_TYPE_ALIASES))} or 'all'."
            )
    accepted = set().union(*(MEDIA_TYPE_ALIASES[t] for t in wanted))

    chat_id, tg_id, chat_name, chat_type = resolve_chat(conn, args.chat[0])
    refuse_excluded(tg_id, chat_name, chat_type)
    start = parse_day(args.from_date)
    end = parse_day(args.to_date, end_of_day=True)
    if start and end and end <= start:
        raise SystemExit(f"--to-date {args.to_date} is not after --from-date {args.from_date}")

    entity = await get_entity_for(client, tg_id, chat_name, chat_type)

    out_dir = Path(args.media_dir) / f"{slugify(chat_name)}_{tg_id}"
    if not args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)

    span = f"{args.from_date or 'beginning'} .. {args.to_date or 'now'}"
    print(f"Chat: {chat_name} ({chat_type}, telegram_id={tg_id}, db:{chat_id})")
    print(f"Range: {span}   Types: {'all' if want_all else ','.join(wanted)}")
    print(f"Into:  {out_dir}{'   [DRY RUN]' if args.dry_run else ''}")

    kwargs = {"reverse": True}
    if start:
        kwargs["offset_date"] = start   # reverse=True => messages AFTER this moment

    stats = {"downloaded": 0, "planned": 0, "skipped_existing": 0, "bytes": 0, "errors": 0,
             "db_linked": 0, "db_kept": 0, "no_db_row": 0, "matched": 0}

    async for msg in client.iter_messages(entity, **kwargs):
        if end and msg.date and msg.date >= end:
            break
        if msg.media is None:
            continue
        media_type = get_media_type(msg)
        if media_type not in accepted:
            continue
        stats["matched"] += 1

        f = getattr(msg, "file", None)
        ext = (f.ext if f and f.ext else "") or ".bin"
        orig_name = f.name if f else None
        size = f.size if f and f.size else 0
        target = out_dir / f"{msg.date.astimezone().strftime('%Y-%m-%d')}_{msg.id}{ext}"
        rel_path = os.path.relpath(target, SOURCES_DIR.parent)

        if target.exists() and not args.overwrite:
            stats["skipped_existing"] += 1
            if not args.dry_run:
                link_media_in_db(conn, chat_id, msg, rel_path, orig_name, stats)
            continue

        if args.dry_run:
            print(f"  would download {target.name}  ({media_type}, {size / 1024:.0f} KB)")
            stats["planned"] += 1
            stats["bytes"] += size
        else:
            try:
                path = await client.download_media(msg, file=str(target))
            except FloodWaitError as e:
                print(f"  RATE LIMITED: waiting {e.seconds}s...")
                await asyncio.sleep(e.seconds)
                path = await client.download_media(msg, file=str(target))
            except Exception as e:
                stats["errors"] += 1
                print(f"  Error on msg {msg.id}: {e}")
                continue
            if path is None:
                stats["errors"] += 1
                continue
            actual = Path(path)
            stats["downloaded"] += 1
            stats["bytes"] += actual.stat().st_size
            link_media_in_db(
                conn, chat_id, msg, os.path.relpath(actual, SOURCES_DIR.parent), orig_name, stats
            )
            if stats["downloaded"] % 25 == 0:
                conn.commit()
                print(f"  ... {stats['downloaded']} files, {stats['bytes'] / 1024 / 1024:.1f} MB")

        if args.limit and (stats["downloaded"] + stats["planned"] + stats["skipped_existing"]) >= args.limit:
            print(f"  --limit {args.limit} reached, stopping.")
            break

    conn.commit()
    verb = "Would download" if args.dry_run else "Downloaded"
    count = stats["planned"] if args.dry_run else stats["downloaded"]
    print(f"\n=== Media Export Complete ===")
    print(f"Matched: {stats['matched']}  {verb}: {count}  "
          f"Already on disk: {stats['skipped_existing']}  Errors: {stats['errors']}")
    print(f"Bytes: {stats['bytes'] / 1024 / 1024:.1f} MB")
    print(f"DB rows linked: {stats['db_linked']}  kept (already had a path): {stats['db_kept']}  "
          f"not in DB: {stats['no_db_row']}")
    if stats["no_db_row"]:
        print("  Messages with no DB row are newer than the last sync — run the script "
              "without --download-media to import them.")


def parse_args():
    p = argparse.ArgumentParser(
        description="Incremental Telegram export. Default run syncs new message text for "
                    "every chat not excluded in corpus.toml; media is off unless --download-media "
                    "is passed. Scope a sync with --chat and/or --from-date/--to-date."
    )
    p.add_argument("--download-media", action="store_true",
                   help="OFF by default. Media-export mode: download files for one chat "
                        "instead of syncing messages")
    p.add_argument("--backfill", action="store_true",
                   help="Backfill mode: fetch messages OLDER than the oldest one stored for "
                        "--chat. The ordinary sync is forward-only by design, so this is the "
                        "only way to close a gap at the front of a chat")
    p.add_argument("--stop-at-id", type=int,
                   help="Backfill floor: stop once message ids drop below this (default 1)")
    p.add_argument("--new-chat-days", type=int, default=90,
                   help="How far back to reach on a chat's FIRST sighting (default 90). "
                        "Pass 0 for that chat's full history — deliberately not the default, "
                        "since a newly-seen public chat would pull years of noise")
    p.add_argument("--chat", action="append", metavar="SPEC",
                   help="Chat to act on: telegram_id, 'db:<internal id>', or (part of) the "
                        "name. Repeatable in sync mode; exactly one in --download-media and "
                        "--backfill mode. Omitted in a sync = every chat not excluded in corpus.toml")
    p.add_argument("--from-date",
                   help="Inclusive start, YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS (local time). "
                        "In sync mode this replaces the resume-from-last-id walk")
    p.add_argument("--to-date",
                   help="Inclusive end, YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS (local time). "
                        "A bare date covers the whole day")
    p.add_argument("--media-types", default="photo",
                   help="Comma-separated: photo,video,voice,audio,animation,sticker,document — or 'all' (default: photo)")
    p.add_argument("--media-dir", default=str(MEDIA_DIR),
                   help=f"Destination root, one subdir per chat (default: {MEDIA_DIR})")
    p.add_argument("--limit", type=int,
                   help="Stop after this many files (media mode) or messages per chat "
                        "(sync and backfill)")
    p.add_argument("--force-scan", action="store_true",
                   help="Query every chat even when its top message is already stored. "
                        "The skip is what makes a routine sync fast; disable it only to "
                        "re-walk chats whose stored tail is suspect")
    p.add_argument("--link-migration", action="store_true",
                   help="Link a supergroup to the old private_group shell it was upgraded "
                        "from: pass the pair as two --chat specs, in either order. Needed "
                        "only when both shells were first seen in the same sync, which puts "
                        "the insert-time link prompt out of reach for good. Sets one column, "
                        "makes no API call, and deletes nothing")
    dedup = p.add_mutually_exclusive_group()
    dedup.add_argument("--dedup", dest="dedup", action="store_true", default=None,
                       help="Act on the migration-dedup pass: offer to delete messages stored "
                            "in both a supergroup and the old private_group shell it replaced. "
                            "Opt-in, because the delete is guarded by an interactive prompt and "
                            "only a terminal can answer one. Default is to count the candidates "
                            "and report them without prompting")
    dedup.add_argument("--no-dedup", dest="dedup", action="store_false",
                       help="Skip the dedup pass entirely, reporting no candidate count")
    p.add_argument("--overwrite", action="store_true", help="Re-download files already on disk")
    p.add_argument("--dry-run", action="store_true",
                   help="Report what would be fetched, write nothing to the DB or disk")
    args = p.parse_args()
    active = [name for name, on in (("--download-media", args.download_media),
                                    ("--backfill", args.backfill),
                                    ("--link-migration", args.link_migration)) if on]
    if len(active) > 1:
        p.error(f"{' and '.join(active)} are separate modes; run one at a time")
    if args.link_migration:
        if len(args.chat or []) != 2:
            p.error("--link-migration takes exactly two --chat specs — the supergroup and "
                    f"the old private_group, in either order — got {len(args.chat or [])}")
        if args.from_date or args.to_date:
            p.error("--link-migration acts on chat rows, not messages; dates do not apply")
    for mode, flag in (("--download-media", args.download_media), ("--backfill", args.backfill)):
        if flag:
            if not args.chat:
                p.error(f"{mode} requires --chat (this mode is scoped to one chat by design)")
            if len(args.chat) > 1:
                p.error(f"{mode} takes exactly one --chat, got {len(args.chat)}")
    if args.backfill and (args.from_date or args.to_date):
        p.error("--backfill walks by message id, not by date; use --stop-at-id for its floor")
    if args.stop_at_id and not args.backfill:
        p.error("--stop-at-id only applies to --backfill")
    # Validated here, before the client connects — a typo should not cost a login.
    unknown = [t.strip().lower() for t in args.media_types.split(",")
               if t.strip() and t.strip().lower() not in MEDIA_TYPE_ALIASES and t.strip().lower() != "all"]
    if unknown:
        p.error(f"unknown --media-types {unknown} — choose from "
                f"{', '.join(sorted(MEDIA_TYPE_ALIASES))} or 'all'")
    return args


async def main():
    args = parse_args()

    # DB-only mode, dispatched before the client connects: it reads and writes chat
    # rows and never touches the API, so it should not cost a login or a dialog fetch.
    if args.link_migration:
        conn = sqlite3.connect(str(DB_PATH))
        try:
            link_migration_mode(conn, args.chat, dry_run=args.dry_run)
        finally:
            conn.close()
        return

    api_id, api_hash = load_or_prompt_credentials()

    client = TelegramClient(str(SESSION_PATH), api_id, api_hash)
    await client.start()

    if args.download_media or args.backfill:
        me = await client.get_me()
        print(f"Logged in as: {me.first_name} {me.last_name or ''} (ID: {me.id})")
        conn = sqlite3.connect(str(DB_PATH))
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            if args.backfill:
                await backfill_mode(client, conn, args)
            else:
                await download_media_mode(client, conn, args)
        finally:
            conn.close()
            await client.disconnect()
        return

    me = await client.get_me()
    print(f"Logged in as: {me.first_name} {me.last_name or ''} (ID: {me.id})")

    # Connect to DB
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")

    old_count = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    print(f"Current DB: {old_count} messages")

    # Load existing state
    chat_map = get_db_state(conn)
    print(f"Known chats: {len(chat_map)}")

    users_cache = set()
    stats = {"inserted": 0, "skipped": 0, "errors": 0, "new_chats": 0, "chats_updated": 0,
             "excluded": 0, "would_insert": 0, "already_have": 0,
             "up_to_date": 0, "outside_window": 0}

    # Date window. Given, it replaces the resume-from-last-id walk for every chat in
    # the run — including chats the DB has never seen, whose --new-chat-days reach-back
    # the window supersedes. Absent, each chat resumes from its own MAX(message_id).
    window_start = parse_day(args.from_date)
    window_end = parse_day(args.to_date, end_of_day=True)
    if window_start and window_end and window_end <= window_start:
        raise SystemExit(f"--to-date {args.to_date} is not after --from-date {args.from_date}")
    windowed = bool(window_start or window_end)

    # Get all dialogs
    print("Fetching dialog list...")
    dialogs = await client.get_dialogs()
    print(f"Found {len(dialogs)} dialogs")

    if args.chat:
        dialogs = select_dialogs(conn, dialogs, args.chat)
        print(f"Scoped to {len(dialogs)} chat(s): "
              + ", ".join(d.name or "Unknown" for d in dialogs))
    if windowed:
        print(f"Window: {args.from_date or 'beginning'} .. {args.to_date or 'now'} "
              "(re-walked, not resumed)")
    if args.dry_run:
        print("DRY RUN — nothing will be written to the DB")

    for i, dialog in enumerate(dialogs):
        entity = dialog.entity
        tg_id = get_telegram_id(dialog)
        if tg_id is None:
            continue

        name = dialog.name or "Unknown"
        chat_type = classify_chat(entity)

        if is_excluded(chat_type, tg_id):
            print(f"  [{i+1}/{len(dialogs)}] SKIP {name} ({chat_type}) — excluded corpus")
            stats["excluded"] += 1
            continue

        if args.dry_run and tg_id not in chat_map:
            # A dry run must not create the `chats` row it is only pretending to fill.
            chat_id, max_msg_id = None, 0
        else:
            chat_id, max_msg_id = get_or_create_chat(conn, tg_id, name, chat_type, chat_map)

        is_new = max_msg_id == 0
        if is_new:
            stats["new_chats"] += 1

        # Cheap up-to-date test, before any per-chat API call. get_dialogs() already
        # carried each dialog's top message, so "is there anything newer than what we
        # hold?" is answered locally. Without it the run costs one iter_messages round
        # trip per dialog — over a thousand of them, nearly all returning nothing, and
        # that sequential wait is the whole runtime of a routine sync.
        #
        # Message ids are monotonic within a chat, so top.id <= max_msg_id means every
        # message in the chat is already stored. It gives up exactly what the min_id
        # walk gives up anyway: edits and deletions of messages at or below our floor,
        # which that walk never re-read either. Not a new blind spot.
        top = getattr(dialog, "message", None)
        if not args.force_scan and top is not None and not is_new:
            if not windowed and top.id <= max_msg_id:
                stats["up_to_date"] += 1
                continue
            if windowed and window_start and top.date and top.date < window_start:
                # Newest message in the chat predates the window — nothing to walk.
                stats["outside_window"] += 1
                continue

        # For new chats: get last message date, then fetch --new-chat-days before that.
        # For existing: fetch since last known message. An explicit window overrides
        # both — it is the thing being asked for, not a reach-back default.
        offset_date = None
        if is_new and not windowed:
            try:
                last_msgs = await client.get_messages(entity, limit=1)
                if not last_msgs or not last_msgs[0].date:
                    print(f"  [NEW] {name} ({chat_type}, tg_id={tg_id}) — empty, skipping")
                    continue
                last_date = last_msgs[0].date
                offset_date = (None if args.new_chat_days == 0
                               else last_date - timedelta(days=args.new_chat_days))
                print(f"  [NEW] {name} ({chat_type}, tg_id={tg_id}) — last msg {last_date.strftime('%Y-%m-%d')}, fetching from {offset_date.strftime('%Y-%m-%d')}")
            except Exception as e:
                print(f"  [NEW] {name} ({chat_type}, tg_id={tg_id}) — error getting last msg: {e}, skipping")
                continue

        if windowed:
            kwargs = {"reverse": True}
            if window_start:
                kwargs["offset_date"] = window_start   # reverse=True => messages AFTER it
        elif is_new:
            kwargs = {"offset_date": offset_date, "reverse": True}
        else:
            kwargs = {"min_id": max_msg_id}

        batch_inserted = 0
        batch_seen = 0
        try:
            async for msg in client.iter_messages(entity, **kwargs):
                if window_end and msg.date and msg.date >= window_end:
                    break
                batch_seen += 1
                if args.dry_run:
                    have = chat_id is not None and conn.execute(
                        "SELECT 1 FROM messages WHERE chat_id = ? AND message_id = ?",
                        (chat_id, msg.id),
                    ).fetchone()
                    if have:
                        stats["already_have"] += 1
                    else:
                        stats["would_insert"] += 1
                        batch_inserted += 1
                elif insert_message(conn, msg, chat_id, users_cache, stats):
                    batch_inserted += 1
                    if batch_inserted % 100 == 0:
                        conn.commit()
                        print(f"    ... {name}: {batch_inserted} so far")
                if args.limit and batch_seen >= args.limit:
                    print(f"    {name}: --limit {args.limit} reached, moving on")
                    break
        except FloodWaitError as e:
            print(f"  [{i+1}/{len(dialogs)}] RATE LIMITED: waiting {e.seconds}s...")
            await asyncio.sleep(e.seconds)
            # Don't retry this chat, move on — already inserted what we got
        except Exception as e:
            print(f"  [{i+1}/{len(dialogs)}] ERROR fetching {name}: {e}")
            continue

        if batch_inserted > 0:
            stats["chats_updated"] += 1
            count = (f"would add {batch_inserted}" if args.dry_run else f"+{batch_inserted}")
            print(f"  [{i+1}/{len(dialogs)}] {name} ({chat_type}): {count} new"
                  + (f" (saw {batch_seen})" if windowed else ""))
        elif (i + 1) % 100 == 0:
            print(f"  [{i+1}/{len(dialogs)}] ... {stats['inserted']} new msgs total")

        # Commit every 50 chats and pace API calls
        if (i + 1) % 50 == 0:
            conn.commit()
            print(f"  ... {i+1}/{len(dialogs)} dialogs, {stats['inserted']} new msgs")
        if batch_inserted > 0:
            await asyncio.sleep(1)  # pace between chats to avoid rate limits

    if args.dry_run:
        conn.rollback()
        print(f"\n=== Dry Run Complete — nothing written ===")
        print(f"Would insert: {stats['would_insert']}  Already on file: {stats['already_have']}")
        print(f"Chats with new messages: {stats['chats_updated']}, "
              f"unseen chats: {stats['new_chats']}")
        print(f"Skipped as already current: {stats['up_to_date']}  "
              f"outside the window: {stats['outside_window']}")
        print(f"Excluded chats: {stats['excluded']} (by type: {', '.join(sorted(EXCLUDED_CHAT_TYPES))}; "
          f"by id: {len(EXCLUDED_CHAT_IDS)} configured)")
        conn.close()
        await client.disconnect()
        return

    conn.commit()

    # Final stats
    new_count = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    print(f"\n=== Incremental Export Complete ===")
    print(f"Messages: {old_count} -> {new_count} (+{new_count - old_count})")
    print(f"Chats updated: {stats['chats_updated']}, New chats: {stats['new_chats']}")
    print(f"Inserted: {stats['inserted']}, Skipped: {stats['skipped']}, Errors: {stats['errors']}")
    print(f"Chats already current (no API call): {stats['up_to_date']}  "
          f"outside the window: {stats['outside_window']}")
    print(f"Excluded chats: {stats['excluded']} (by type: {', '.join(sorted(EXCLUDED_CHAT_TYPES))}; "
          f"by id: {len(EXCLUDED_CHAT_IDS)} configured)")

    # Dedup: remove messages from supergroups that also exist in their old private_group shell
    # Uses old_group_id column to identify migration pairs
    # Match: date + from_user_id + text; fallback from_name when user_id null; service msgs by date+text
    dedup_query = """
        SELECT m_new.id
        FROM chats sg
        JOIN messages m_old ON m_old.chat_id = sg.old_group_id
        JOIN messages m_new ON m_new.chat_id = sg.id
            AND m_old.date = m_new.date
            AND m_old.text = m_new.text
            AND (
                (m_old.from_user_id IS NOT NULL AND m_new.from_user_id IS NOT NULL
                 AND m_old.from_user_id = m_new.from_user_id)
                OR
                (m_old.from_user_id IS NULL AND m_new.from_user_id IS NULL
                 AND m_old.from_name = m_new.from_name)
                OR
                (m_old.type = 'service' AND m_new.type = 'service')
            )
        WHERE sg.old_group_id IS NOT NULL
    """
    # The delete is guarded by a prompt that tests whether a person is present, and no
    # shell without a terminal can answer one — so acting is opt-in (--dedup) and the
    # default run only counts. Counting is kept in the default: a candidate nobody is
    # told about is a silent one, and the pass re-derives from old_group_id every run,
    # so reporting it costs nothing and loses nothing.
    if args.dedup is not False:
        dedup_count = conn.execute(f"SELECT COUNT(*) FROM messages WHERE id IN ({dedup_query})").fetchone()[0]
        if dedup_count == 0:
            print("\nNo migration duplicates found.")
        else:
            print(f"\nFound {dedup_count} duplicate messages in supergroups (also in old private_group shells).")
            if args.dedup is None:
                print("  Not deleted — the dedup pass is opt-in. To act on it, "
                      "re-run with --dedup from a terminal.")
            elif args.dry_run:
                print(f"  [dry-run] would offer to delete {dedup_count} — nothing written")
            elif ask_yes(f"Delete {dedup_count} dupes from supergroups?"):
                cursor = conn.execute(f"DELETE FROM messages WHERE id IN ({dedup_query})")
                conn.commit()
                print(f"Deleted {cursor.rowcount} duplicate messages.")
            else:
                print("Skipped dedup.")

    # Rebuild FTS if it exists
    try:
        conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
        conn.commit()
        print("FTS index rebuilt.")
    except Exception:
        pass  # FTS may not exist

    conn.close()
    await client.disconnect()


def restore_wal_side_files():
    """Leave telegram.db-shm in place so the sqlite3 CLI can open the DB read-only.

    A clean close of the last WAL writer checkpoints and deletes -wal and -shm.
    `sqlite3 --readonly` will not create -shm, so it then fails with
    "unable to open database file (14)". A read-only open from Python recreates
    both side files, and they outlive the connection.
    """
    if not DB_PATH.exists():
        return
    try:
        ro = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
        ro.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        ro.close()
    except sqlite3.Error as e:
        print(f"warning: could not restore WAL side files: {e}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        restore_wal_side_files()
