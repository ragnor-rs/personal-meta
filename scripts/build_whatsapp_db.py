"""Build whatsapp.db from sources/whatsapp/*.txt.

Schema intentionally mirrors telegram.db (same column names where the concept
maps cleanly) so profile-extraction SQL patterns work on both.

Exports are WhatsApp iOS/Android "Email Chat" .txt format:
    M/D/YY, H:MM:SS AM/PM - Name: message

Continuation lines (no timestamp header) are appended with \\n.

Chats are DISCOVERED, never listed: every `.txt` in the source directory is one
chat, its display name taken from the filename with WhatsApp's own
`WhatsApp Chat with ` / `_chat` decoration stripped. A hand-maintained list
would have to be edited before each import and silently drops a chat nobody
remembered to add.

`type` is inferred from the number of distinct senders — 3 or more is a group.
This is a heuristic and it is wrong in one direction: a group where only two
people ever spoke reads as a personal chat. That is visible in the import
summary, and `--group`/`--direct` override it by name.

    python3 scripts/build_whatsapp_db.py --self "Your Name"
    python3 scripts/build_whatsapp_db.py --self "Your Name" --group "Family" "Work"
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

SOURCE_DIR = paths.SOURCES_DIR / "whatsapp"
DB_PATH = paths.SOURCES_DIR / "whatsapp.db"

GROUP_MIN_SENDERS = 3

# WhatsApp decorates the export filename; the chat's own name is what is left.
FNAME_DECORATION = re.compile(r"^WhatsApp Chat with |^WhatsApp Chat - |_chat$")


def chat_name_from_file(path: Path) -> str:
    """'WhatsApp Chat with Jo Smith 0.txt' -> 'Jo Smith 0'.

    The trailing index is kept: two exports of the same conversation are two
    chats, and collapsing them would merge distinct `chat_id`s.
    """
    return FNAME_DECORATION.sub("", path.stem).strip() or path.stem

HEADER_RE = re.compile(
    r"^(?P<m>\d{1,2})/(?P<d>\d{1,2})/(?P<y>\d{2,4}), "
    r"(?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?"
    r"(?:\s(?P<ampm>AM|PM))? - (?P<rest>.*)$"
)

MSG_RE = re.compile(r"^(?P<name>[^:]+?): (?P<text>.*)$", re.DOTALL)

MEDIA_EXT = {
    "jpg": "photo", "jpeg": "photo", "png": "photo", "heic": "photo", "webp": "photo",
    "mp4": "video_file", "mov": "video_file", "3gp": "video_file",
    "opus": "voice_message", "m4a": "audio_file", "mp3": "audio_file", "ogg": "voice_message",
    "pdf": "document", "doc": "document", "docx": "document", "xls": "document", "xlsx": "document",
    "vcf": "contact",
    "webp?": "sticker",
}


def parse_date(m: dict) -> tuple[str, int]:
    year = int(m["y"])
    if year < 100:
        year += 2000
    hour = int(m["H"])
    if m["ampm"]:
        if m["ampm"] == "PM" and hour != 12:
            hour += 12
        if m["ampm"] == "AM" and hour == 12:
            hour = 0
    dt = datetime(year, int(m["m"]), int(m["d"]), hour, int(m["M"]), int(m["S"] or 0))
    return dt.isoformat(sep="T"), int(dt.timestamp())


def classify_media(text: str) -> tuple[str | None, str | None]:
    if "<Media omitted>" in text:
        return "unknown", None
    if text.strip() in {"live location shared", "location shared"}:
        return "location", None
    m = re.search(r"([^\s:/]+\.([A-Za-z0-9]{2,5}))\s*\(file attached\)", text)
    if m:
        fname = m.group(1)
        ext = m.group(2).lower()
        return MEDIA_EXT.get(ext, "document"), fname
    return None, None


def create_schema(conn: sqlite3.Connection) -> None:
    c = conn.cursor()
    c.executescript(
        """
        DROP TABLE IF EXISTS messages;
        DROP TABLE IF EXISTS chats;
        DROP TABLE IF EXISTS users;

        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE,
            is_self INTEGER DEFAULT 0
        );

        CREATE TABLE chats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            type TEXT,
            source_file TEXT
        );

        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL REFERENCES chats(id),
            message_id INTEGER NOT NULL,
            type TEXT DEFAULT 'message',
            date TEXT NOT NULL,
            date_unixtime INTEGER,
            from_user_id INTEGER REFERENCES users(id),
            from_name TEXT,
            text TEXT,
            media_type TEXT,
            file_name TEXT,
            action TEXT,
            has_photo INTEGER DEFAULT 0,
            has_file INTEGER DEFAULT 0,
            has_sticker INTEGER DEFAULT 0
        );

        CREATE INDEX idx_messages_date ON messages(date);
        CREATE INDEX idx_messages_from ON messages(from_user_id);
        CREATE UNIQUE INDEX idx_messages_chat_msg ON messages(chat_id, message_id);
        CREATE INDEX idx_chats_name ON chats(name);
        """
    )
    conn.commit()


def get_or_create_user(conn: sqlite3.Connection, name: str, self_names: set[str]) -> int:
    cur = conn.cursor()
    cur.execute("SELECT id FROM users WHERE name = ?", (name,))
    row = cur.fetchone()
    if row:
        return row[0]
    cur.execute(
        "INSERT INTO users (name, is_self) VALUES (?, ?)",
        (name, 1 if name in self_names else 0),
    )
    return cur.lastrowid


def iter_messages(path: Path):
    """Yield (header_dict, text) per logical message; merges continuation lines."""
    header: dict | None = None
    buf: list[str] = []
    with path.open("r", encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\n")
            m = HEADER_RE.match(line)
            if m:
                if header is not None:
                    yield header, "\n".join(buf)
                header = m.groupdict()
                buf = [header.pop("rest")]
            else:
                if header is not None:
                    buf.append(line)
    if header is not None:
        yield header, "\n".join(buf)


def senders_in(path: Path) -> set[str]:
    """Distinct message senders, for the group/direct inference."""
    out = set()
    for _header, full_text in iter_messages(path):
        m = MSG_RE.match(full_text)
        if m:
            out.add(m.group("name").strip())
    return out


def import_chat(conn: sqlite3.Connection, path: Path, chat_name: str,
                chat_type: str, self_names: set[str]) -> int:
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO chats (name, type, source_file) VALUES (?, ?, ?)",
        (chat_name, chat_type, path.name),
    )
    chat_id = cur.lastrowid

    count = 0
    msg_idx = 0
    for header, full_text in iter_messages(path):
        msg_idx += 1
        date_iso, unix_ts = parse_date(header)
        m = MSG_RE.match(full_text)
        if m:
            sender = m.group("name").strip()
            text = m.group("text")
            user_id = get_or_create_user(conn, sender, self_names)
            media_type, file_name = classify_media(text)
            cur.execute(
                """INSERT INTO messages
                   (chat_id, message_id, type, date, date_unixtime,
                    from_user_id, from_name, text, media_type, file_name,
                    has_photo, has_file, has_sticker)
                   VALUES (?, ?, 'message', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    chat_id, msg_idx, date_iso, unix_ts,
                    user_id, sender, text, media_type, file_name,
                    1 if media_type == "photo" else 0,
                    1 if media_type in {"document", "video_file", "audio_file", "voice_message"} else 0,
                    1 if media_type == "sticker" else 0,
                ),
            )
        else:
            cur.execute(
                """INSERT INTO messages
                   (chat_id, message_id, type, date, date_unixtime,
                    text, action)
                   VALUES (?, ?, 'service', ?, ?, ?, ?)""",
                (chat_id, msg_idx, date_iso, unix_ts, full_text, full_text[:120]),
            )
        count += 1
    conn.commit()
    return count


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source-dir", type=Path, default=SOURCE_DIR)
    ap.add_argument("--db", type=Path, default=DB_PATH)
    ap.add_argument("--self", dest="self_names", nargs="*", default=[], metavar="NAME",
                    help="your own display name(s) in the exports; sets users.is_self")
    ap.add_argument("--group", nargs="*", default=[], metavar="CHAT",
                    help="force these chat names to type 'group'")
    ap.add_argument("--direct", nargs="*", default=[], metavar="CHAT",
                    help="force these chat names to type 'personal_chat'")
    a = ap.parse_args()

    if not a.source_dir.is_dir():
        raise SystemExit(f"{a.source_dir} is not a directory — nothing to import")
    files = sorted(a.source_dir.glob("*.txt"))
    if not files:
        raise SystemExit(f"no .txt exports in {a.source_dir}")
    if not a.self_names:
        print("  ! --self not given: no user will be marked is_self")

    self_names, forced_group, forced_direct = set(a.self_names), set(a.group), set(a.direct)
    if a.db.exists():
        a.db.unlink()
    conn = sqlite3.connect(a.db)
    create_schema(conn)
    total = 0
    for path in files:
        chat_name = chat_name_from_file(path)
        n_senders = len(senders_in(path))
        if chat_name in forced_group:
            chat_type, how = "group", "forced"
        elif chat_name in forced_direct:
            chat_type, how = "personal_chat", "forced"
        else:
            chat_type = "group" if n_senders >= GROUP_MIN_SENDERS else "personal_chat"
            how = f"{n_senders} senders"
        n = import_chat(conn, path, chat_name, chat_type, self_names)
        print(f"  {chat_name:30s} {chat_type:14s} {n:6d} msgs  ({how})")
        total += n
    unknown = (forced_group | forced_direct) - {chat_name_from_file(p) for p in files}
    for name in sorted(unknown):
        print(f"  ! --group/--direct named {name!r}, which matches no export")
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM messages")
    msg_n = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM chats")
    chat_n = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM users")
    user_n = cur.fetchone()[0]
    cur.execute("SELECT MIN(date), MAX(date) FROM messages")
    lo, hi = cur.fetchone()
    conn.close()
    print(f"\n  TOTAL: {msg_n} messages, {chat_n} chats, {user_n} users")
    print(f"  Range: {lo}  →  {hi}")
    print(f"  DB:    {a.db}")


if __name__ == "__main__":
    main()
