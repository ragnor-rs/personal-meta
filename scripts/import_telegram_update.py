#!/usr/bin/env python3
"""
Incremental import: add new messages from Telegram Desktop export into existing telegram.db.

- Adds new chats (e.g., private groups now exported with all members' messages)
- Adds new messages (INSERT OR IGNORE — no duplicates)
- Updates users table with any new senders
- Does NOT touch existing messages

Usage:
    python3 import_telegram_update.py /path/to/DataExport_2026-02-13/result.json
"""

import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
# Single source of truth for the exclusion, so the two ingest paths cannot diverge:
# a chat type skipped by the live sync but accepted from a Desktop export would
# come back through this door and the exclusion would be hollow.
from telegram_incremental import EXCLUDED_CHAT_TYPES


DB_PATH = Path(__file__).parent.parent / "sources" / "telegram.db"


def flatten_text(text_field):
    """Flatten Telegram's text field (can be string or array of strings/objects)."""
    if text_field is None:
        return ""
    if isinstance(text_field, str):
        return text_field
    if isinstance(text_field, list):
        parts = []
        for item in text_field:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(item.get("text", ""))
        return "".join(parts)
    return str(text_field)


def parse_user_id(from_id_str):
    """Extract the numeric user id from Telegram's 'user123456789' form."""
    if not from_id_str:
        return None
    if from_id_str.startswith("user"):
        try:
            return int(from_id_str[4:])
        except ValueError:
            return None
    if from_id_str.startswith("channel"):
        try:
            return int(from_id_str[7:])
        except ValueError:
            return None
    try:
        return int(from_id_str)
    except ValueError:
        return None


def ensure_user(conn, from_id_str, from_name, users_cache):
    """Ensure user exists in users table, return numeric ID."""
    uid = parse_user_id(from_id_str)
    if uid is None:
        return None

    if uid not in users_cache:
        existing = conn.execute("SELECT id FROM users WHERE id = ?", (uid,)).fetchone()
        if not existing:
            conn.execute(
                "INSERT INTO users (id, name) VALUES (?, ?)", (uid, from_name)
            )
        else:
            if from_name:
                conn.execute("UPDATE users SET name = ? WHERE id = ?", (from_name, uid))
        users_cache.add(uid)

    return uid


def get_or_create_chat(conn, chat_tg_id, chat_name, chat_type, chat_map):
    """Get existing chat ID or create new one. Returns internal chat_id."""
    if chat_tg_id in chat_map:
        # Update name/type if needed
        old = chat_map[chat_tg_id]
        if chat_name and chat_name != old["name"]:
            conn.execute(
                "UPDATE chats SET name = ?, type = ? WHERE id = ?",
                (chat_name, chat_type, old["id"]),
            )
            old["name"] = chat_name
            old["type"] = chat_type
        return old["id"]
    else:
        cursor = conn.execute(
            "INSERT INTO chats (telegram_id, name, type) VALUES (?, ?, ?)",
            (chat_tg_id, chat_name, chat_type),
        )
        new_id = cursor.lastrowid
        chat_map[chat_tg_id] = {"id": new_id, "name": chat_name, "type": chat_type}
        return new_id


def import_message(conn, msg, chat_id, users_cache, stats):
    """Import a single message. Returns True if inserted, False if skipped."""
    msg_id = msg.get("id")
    msg_type = msg.get("type", "message")
    date = msg.get("date")
    date_unixtime = msg.get("date_unixtime")
    if date_unixtime:
        try:
            date_unixtime = int(date_unixtime)
        except (ValueError, TypeError):
            date_unixtime = None

    from_name = msg.get("from") or msg.get("actor")
    from_id_str = msg.get("from_id") or msg.get("actor_id")
    from_user_id = ensure_user(conn, from_id_str, from_name, users_cache)

    text = flatten_text(msg.get("text"))

    reply_to = msg.get("reply_to_message_id")
    reply_to_peer = msg.get("reply_to_peer_id")

    forwarded_from = msg.get("forwarded_from")
    forwarded_from_id = msg.get("forwarded_from_id")
    is_forwarded = 1 if forwarded_from else 0
    saved_from = msg.get("saved_from")

    edited = msg.get("edited")
    edited_unixtime = msg.get("edited_unixtime")
    if edited_unixtime:
        try:
            edited_unixtime = int(edited_unixtime)
        except (ValueError, TypeError):
            edited_unixtime = None

    media_type = msg.get("media_type")
    mime_type = msg.get("mime_type")
    file_path = msg.get("file")
    file_name = msg.get("file_name")
    file_size = msg.get("file_size")
    duration = msg.get("duration_seconds")
    width = msg.get("width")
    height = msg.get("height")
    sticker_emoji = msg.get("sticker_emoji")
    photo = msg.get("photo")
    media_spoiler = 1 if msg.get("media_spoiler") else 0

    has_photo = 1 if photo else 0
    has_file = 1 if file_path else 0
    has_sticker = 1 if media_type == "sticker" else 0

    loc = msg.get("location_information")
    latitude = loc.get("latitude") if loc else None
    longitude = loc.get("longitude") if loc else None
    live_loc_period = msg.get("live_location_period_seconds")

    contact = msg.get("contact_information")
    contact_first = contact.get("first_name") if contact else None
    contact_last = contact.get("last_name") if contact else None
    contact_phone = contact.get("phone_number") if contact else None
    contact_vcard = msg.get("contact_vcard")

    poll = msg.get("poll")
    poll_json = json.dumps(poll, ensure_ascii=False) if poll else None

    reactions = msg.get("reactions")
    reactions_json = json.dumps(reactions, ensure_ascii=False) if reactions else None

    via_bot = msg.get("via_bot")
    inline_buttons = msg.get("inline_bot_buttons")
    inline_json = json.dumps(inline_buttons, ensure_ascii=False) if inline_buttons else None

    action = msg.get("action")
    actor = msg.get("actor")
    actor_id = msg.get("actor_id")
    action_duration = msg.get("duration_seconds") if action == "phone_call" else None
    discard_reason = msg.get("discard_reason")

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
                chat_id, msg_id, msg_type, date, date_unixtime,
                from_user_id, from_name, text,
                reply_to, reply_to_peer,
                is_forwarded, forwarded_from, forwarded_from_id, saved_from,
                edited, edited_unixtime,
                media_type, mime_type, file_path, file_name, file_size,
                duration, width, height, sticker_emoji, photo, media_spoiler,
                latitude, longitude, live_loc_period,
                contact_first, contact_last, contact_phone, contact_vcard,
                poll_json, reactions_json,
                via_bot, inline_json,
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
        if stats["errors"] <= 10:
            print(f"  Error on msg {msg_id}: {e}")
        return False


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} /path/to/result.json")
        sys.exit(1)

    export_path = Path(sys.argv[1])
    if not export_path.exists():
        print(f"Export file not found: {export_path}")
        sys.exit(1)

    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")

    old_msg_count = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    old_chat_count = conn.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
    print(f"Current DB: {old_msg_count} messages, {old_chat_count} chats")

    # Build chat map: telegram_id -> {id, name, type}
    chat_map = {}
    for row in conn.execute("SELECT id, telegram_id, name, type FROM chats"):
        chat_map[int(row[1]) if row[1] else None] = {
            "id": row[0], "name": row[2], "type": row[3]
        }

    # Load export
    print(f"Loading {export_path} ({export_path.stat().st_size // 1024 // 1024} MB)...")
    with open(export_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    chats = data.get("chats", {}).get("list", [])
    left_chats = data.get("left_chats", {}).get("list", [])
    print(f"Export contains {len(chats)} chats + {len(left_chats)} left chats")

    stats = {"inserted": 0, "skipped": 0, "errors": 0, "new_chats": 0, "excluded": 0}
    users_cache = set()

    for i, chat in enumerate(chats):
        chat_tg_id = chat.get("id")
        chat_name = chat.get("name", "")
        chat_type = chat.get("type", "unknown")
        messages = chat.get("messages", [])

        if chat_type in EXCLUDED_CHAT_TYPES:
            print(f"  [{i+1}/{len(chats)}] SKIP {chat_name} ({chat_type}) — excluded corpus")
            stats["excluded"] += 1
            continue

        is_new = chat_tg_id not in chat_map
        chat_id = get_or_create_chat(conn, chat_tg_id, chat_name, chat_type, chat_map)
        if is_new:
            stats["new_chats"] += 1

        before = stats["inserted"]
        for msg in messages:
            import_message(conn, msg, chat_id, users_cache, stats)
        added = stats["inserted"] - before

        if added > 0 or is_new:
            print(f"  [{i+1}/{len(chats)}] {chat_name} ({chat_type}): +{added} new msgs" +
                  (" [NEW CHAT]" if is_new else ""))

        if (i + 1) % 100 == 0:
            print(f"  ... {i+1}/{len(chats)} chats processed, {stats['inserted']} new msgs so far")
            conn.commit()

    conn.commit()

    # Process left_chats (groups the user has left)
    if left_chats:
        print(f"\nProcessing {len(left_chats)} left chats...")
        for i, chat in enumerate(left_chats):
            chat_tg_id = chat.get("id")
            chat_name = chat.get("name", "")
            chat_type = chat.get("type", "unknown")
            messages = chat.get("messages", [])

            if chat_type in EXCLUDED_CHAT_TYPES:
                print(f"  [{i+1}/{len(left_chats)}] SKIP {chat_name} ({chat_type}) — excluded corpus")
                stats["excluded"] += 1
                continue

            is_new = chat_tg_id not in chat_map
            chat_id = get_or_create_chat(conn, chat_tg_id, chat_name, chat_type, chat_map)
            if is_new:
                stats["new_chats"] += 1

            before = stats["inserted"]
            for msg in messages:
                import_message(conn, msg, chat_id, users_cache, stats)
            added = stats["inserted"] - before

            if added > 0 or is_new:
                print(f"  [{i+1}/{len(left_chats)}] {chat_name} ({chat_type}): +{added} new msgs" +
                      (" [NEW/LEFT]" if is_new else ""))

            if (i + 1) % 100 == 0:
                conn.commit()

        conn.commit()

    # Rebuild FTS
    print("Rebuilding full-text search index...")
    try:
        conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
        conn.commit()
        print("FTS rebuilt.")
    except Exception as e:
        print(f"FTS rebuild warning: {e}")

    # Final stats
    new_msg_count = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    new_chat_count = conn.execute("SELECT COUNT(*) FROM chats").fetchone()[0]

    print(f"\n=== Import Complete ===")
    print(f"Messages: {old_msg_count} -> {new_msg_count} (+{new_msg_count - old_msg_count})")
    print(f"Chats: {old_chat_count} -> {new_chat_count} (+{stats['new_chats']})")
    print(f"Inserted: {stats['inserted']}, Skipped (duplicates): {stats['skipped']}, Errors: {stats['errors']}")

    conn.close()


if __name__ == "__main__":
    main()
