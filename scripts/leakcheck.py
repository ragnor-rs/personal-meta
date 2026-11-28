#!/usr/bin/env python3
"""Differential private-data scan: does anything published also exist in the corpus?

Every other way of looking for a leak guesses what private data looks like —
an email regex, a phone pattern, a list of names someone remembered. Each of
those catches the shapes it was told about and is silent on the rest, and the
silence is indistinguishable from a clean result.

This asks the only question that does not require guessing:

    for every artifact in the tracked files, does that exact value also occur
    in the private corpus?

A value present in both is the definition of a leak, whatever shape it has. It
catches the classes a pattern scan structurally cannot: a bare integer that is
somebody's account id, a sentence fragment lifted verbatim out of a message, a
chat title, a company name nobody thought to add to a list.

Three checks, because they fail differently:

  FORWARD   artifacts extracted from public files, tested against the corpus.
            Catches a real value carried into the repo under any disguise.
  REVERSE   distinctive vocabulary extracted from the corpus (person names,
            chat titles, organisations, locations, handles), searched for in
            the public files. Catches a name that is in the corpus but in no
            field the forward extractor happens to tokenise.
  ANCHORED  matcher literals that anchor an exact multi-word match, reported
            whether or not they occur in the corpus. See `anchored_literals`.

Neither differential direction is complete alone, and running one is not
evidence about the other, so both always run and both are reported.

**The differential question has a blind spot, and ANCHORED exists for it.**
Both directions above ask "does a published value also occur in the private
data?". A value the engine *invented* to describe private data is in no corpus
at all — a skip-list entry naming one person's recurring calendar event is the
engine's own vocabulary, so no amount of corpus searching can reach it. That
class is found by shape instead of by comparison, which is why ANCHORED is not
differential and why a clean FORWARD/REVERSE pass is not evidence about it.

**The corpus includes the host's own notes** (`HOST_GLOBS`), not just the
profile files and the source DBs. The host's instruction surfaces and domain
directories are private, and prose lifted from one of them into a published doc
is invisible to a scan that only reads `profile/` and `sources/`.

    python3 scripts/leakcheck.py                  # both directions, metadata only
    python3 scripts/leakcheck.py --deep           # + message and mail bodies
    python3 scripts/leakcheck.py --no-allow       # audit the allowlist itself
    python3 scripts/leakcheck.py --json

Reviewed overlaps live in `leakcheck-allow.txt` and are skipped by default; the
file says what each group is and why it is not a leak. An entry is either global
(a bare value) or scoped to one tracked file (`path :: value`) — see
`load_allow`, which is also where the reason a REVERSE entry must be scoped is
written down. A tracked file's own repo-relative path is exempt structurally
instead (`tracked_path_allow`): git publishes the file under that name, so no
string spelling it can leak anything, and the exemption therefore holds under
`--no-allow` as well — auditing the allowlist is not auditing what git publishes
by itself.

The allowlist is itself a tracked file, so it is scanned like any other and its
entries can suppress their own occurrences inside it. That fixed point is the
reason no value drawn from the corpus may be written here as an entry.

Exit 1 on any finding that is not allowlisted.

**The corpus is required.** With no corpus this cannot run, and it says so
rather than reporting zero findings — a scan with nothing to compare against
is not a clean scan.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sqlite3
import subprocess
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths  # noqa: E402

REPO = paths.REPO

# --- what counts as an artifact in a public file -----------------------------
# Each extractor is (kind, regex, min_len). Thresholds are set where the value
# stops being able to occur by coincidence: a 6-digit integer can be a year
# range or a row id, but it can also be an account id, so it is checked; a
# 3-letter word cannot be evidence of anything and is not.
EXTRACTORS = [
    ("ID",      re.compile(r"\b\d{6,18}\b"), 6),
    ("EMAIL",   re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), 5),
    ("PHONE",   re.compile(r"\+\d[\d\s().-]{7,}\d"), 9),
    # A handle, not a decorator and not an email local-part: require the @ to be
    # preceded by a boundary that is not a word character or a dot, and reject
    # `@property`-style Python decorators by demanding a digit or underscore.
    ("HANDLE",  re.compile(r"(?:(?<![\w.@])@|t\.me/)([A-Za-z][A-Za-z0-9]*[_0-9][A-Za-z0-9_]+)"), 4),
    # A Drive/Sheet id is mixed-case AND contains digits. Without both, this
    # matches every long snake_case identifier in the codebase and buries the
    # real finding under them — a scan nobody reads catches nothing.
    ("DRIVEID", re.compile(r"\b(?=[A-Za-z0-9_-]{25,45}\b)(?=[^\s]*[A-Z])(?=[^\s]*[a-z])"
                           r"(?=[^\s]*\d)[A-Za-z0-9_-]{25,45}\b"), 25),
    # A Cyrillic run long enough to be a phrase rather than a word. This is the
    # extractor that finds a message quoted verbatim into a comment.
    ("CYRILLIC", re.compile(r"[А-Яа-яЁё][А-Яа-яЁё\s,.'’!?-]{11,}"), 12),
    # A quoted Latin string long enough to be a sentence.
    ("QUOTED",  re.compile(r"[\"«]([^\"»\n]{20,120})[\"»]"), 20),
    # Capitalised 2-3 word sequences: names, companies, places.
    ("PROPER",  re.compile(r"\b[A-ZА-ЯЁ][a-zа-яё]{2,}(?:\s+[A-ZА-ЯЁ][a-zа-яё]{2,}){1,2}\b"), 7),
]

_COPYRIGHT = re.compile(r"^Copyright\s+\(c\)\s+\d{4}\s+(.+?)\s*$", re.M)


def _builtin_allow() -> set[str]:
    """The copyright holder's own name, read out of LICENSE rather than hardcoded.

    That name is published by definition — it is in the licence — so finding it
    in the corpus is not a leak. Reading it from LICENSE instead of spelling it
    out here keeps the only subject-specific string in this scanner out of the
    scanner, and makes a fork allow its own author instead of this one's.
    """
    license_file = REPO / "LICENSE"
    if not license_file.exists():
        return set()
    match = _COPYRIGHT.search(license_file.read_text(encoding="utf-8", errors="replace"))
    if not match:
        return set()
    full = match.group(1).strip()
    return {full} | {part for part in full.split() if len(part) > 2}


def tracked_path_allow(files: list[Path]) -> set[str]:
    """Every tracked file's own repo-relative path.

    A path git publishes cannot be leaked by a string that spells it: the file
    ships under that exact name whatever this scanner says about it. The paths
    reach the corpus because the session notes record which rule and which
    script a run touched, so every new script this engine gains eventually
    appears in both — same mechanism as the LICENSE name above, and the same
    reason it is computed rather than listed.

    Exact paths only, never the bare filename. `docs/people-schema.md` is
    published by its path; `people` is an ordinary word, and exempting the
    components would hole the scan for whatever a file happens to be named
    after.
    """
    return {str(p.relative_to(REPO)) for p in files}


# Values allowed to appear in both, with the reason. Anything here is a
# deliberate, reviewed decision — not a convenience.
BUILTIN_ALLOW = _builtin_allow()

# Tokens too common to mean anything. Kept deliberately short: every entry here
# is a hole in the scan, so each must be a word that cannot carry identity.
STOPWORDS = {
    "Google Drive", "Google Calendar", "Google Contacts", "Google Keep", "Google Takeout",
    "Saved Messages", "Full Disk", "Code Connect", "Pull Request", "Source Text",
}


# Setting names and headings the corpus starters themselves publish.
def _config_vocab() -> set[str]:
    starters = REPO / "corpus"
    toml = starters / "corpus.example.toml"
    md = starters / "eras.example.md"
    keys = set(re.findall(r"^(\w+)\s*=", toml.read_text(encoding="utf-8"), re.M)) if toml.exists() else set()
    heads = set(re.findall(r"^#+ (.+)$", md.read_text(encoding="utf-8"), re.M)) if md.exists() else set()
    return keys | heads


CONFIG_VOCAB = _config_vocab()

# Typographic folds as a translation table: one C-level pass instead of ten
# Python-level str.replace calls. Across a large corpus that is the difference
# between a scan somebody runs and one they skip.
_FOLD = str.maketrans({"\u00a0": " ", "\u2019": "'", "\u2018": "'",
                       "\u201c": '"', "\u201d": '"', "\u2013": "-",
                       "\u2014": "-", "\u00ab": '"', "\u00bb": '"'})
_WS = re.compile(r"\s+")


def _norm(s: str) -> str:
    """NFKC + fold typographic variants + collapse whitespace + casefold.

    A quote lifted from a message and retyped into a comment routinely differs
    from the stored row only by a curly apostrophe or a doubled space. Comparing
    raw bytes reports that as "not present" - the exact false negative this tool
    exists to prevent.
    """
    folded = unicodedata.normalize("NFKC", s or "").translate(_FOLD)
    return _WS.sub(" ", folded).strip().casefold()


def _norm_fast(s: str) -> str:
    """`_norm` minus the whitespace collapse - for the corpus side only.

    Collapsing whitespace over a large corpus costs more than every regex match put
    together. The flexibility moves to the needles instead: `_needle_rx` turns
    each run of spaces into a whitespace class, so a quote wrapped across two
    lines in the corpus still matches one written on a single line in a
    comment. The same comparison, paid once per needle rather than per megabyte.
    """
    return unicodedata.normalize("NFKC", s or "").translate(_FOLD).casefold()


def _needle_rx(norms) -> "re.Pattern":
    """One alternation over whitespace-flexible literals."""
    return re.compile("|".join(re.escape(n).replace("\\ ", "\\s+") for n in norms))


def tracked_files() -> list[Path]:
    """Every file git would publish. Not a glob: the question is what ships."""
    r = subprocess.run(["git", "-C", str(REPO), "ls-files"],
                       capture_output=True, text=True, check=True)
    out = [REPO / p for p in r.stdout.split("\n") if p.strip()]
    if not out:  # pre-first-commit: fall back to what is staged or untracked
        r = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "-uall"],
                           capture_output=True, text=True, check=True)
        out = [REPO / l[3:] for l in r.stdout.split("\n") if l.strip()]
    return [p for p in out if p.is_file()]


# A lone capitalised token inside matcher vocabulary. This is the class every
# regex above structurally cannot see: PROPER needs two capitalised words in a
# row and CYRILLIC needs a 12-character run, so a bank, a clinic or a venue
# named once inside a category regex passes the whole forward scan. That is not
# hypothetical — it is how a broker, two banks, a clinic and a venue reached a
# published file while the scan reported PASS.
#
# The surface is deliberately narrow: `re.compile` patterns and the string
# elements of collection literals, i.e. the vocabulary this engine MATCHES ON.
# Scanning every string in every file would bury the finding under ordinary
# English, and a report nobody reads catches nothing.
VOCAB_TOKEN = re.compile(r"(?<![\w\\])([A-ZА-ЯЁ][A-Za-zА-Яа-яЁё]{3,}|[A-ZА-ЯЁ]{3,})\b")

# The same surface, lowercased. The uppercase-initial requirement above is a real
# hole: a proper noun written in lower case inside a regex — a venue, a brand, a
# clinic — matches none of the patterns in EXTRACTORS either (PROPER needs two
# capitalised words, CYRILLIC a 12-character run), so it passes the whole forward
# scan. It reaches a finding only because it is checked against the corpus like
# any other artifact; `_DICT` keeps the candidate list down to something a human
# will actually read.
VOCAB_TOKEN_LOWER = re.compile(r"(?<![\w\\])([a-zа-яё]{5,})\b")


def _dictionary() -> set[str]:
    """Ordinary words, so the lowercase pass reports proper nouns rather than prose.

    Absent, the lowercase pass still runs and still only reports corpus hits —
    it just reports more of them. `main` prints whether a dictionary was found,
    because a quietly-degraded filter reads exactly like a clean one.
    """
    for cand in ("/usr/share/dict/words", "/usr/dict/words"):
        p = Path(cand)
        if p.exists():
            try:
                return {w.strip().lower() for w in
                        p.read_text(errors="replace").split("\n") if len(w.strip()) >= 5}
            except OSError:
                pass
    return set()


_DICT = _dictionary()

# Word lists hold lemmas, so every inflected form reads as "not a word" and floods
# the report: `accounts`, `answers`, `flagged`, `thresholds` are all absent from
# /usr/share/dict/words. Stripping a suffix before the lookup is what makes the
# filter usable — without it this check reports 214 ordinary English words and
# buries the handful of real names among them.
_SUFFIXES = ("s", "es", "ed", "d", "ing", "ly", "est", "er", "ers", "ion", "ions")


def _ordinary(token: str) -> bool:
    """Is this an ordinary dictionary word, in any inflected form?

    Latin only, and deliberately so: there is no Russian word list to check
    against, so a Cyrillic token can never be judged ordinary here and is left
    to the CYRILLIC extractor and the reviewed CYRILLIC allowlist section. That
    is a real limitation of this filter and is reported as one — see `main`,
    which prints whether a dictionary was found at all.
    """
    if not _DICT:
        return False
    t = token.lower()
    if t in _DICT:
        return True
    return any(t.endswith(s) and t[: -len(s)] in _DICT for s in _SUFFIXES)

# A literal that anchors a complete multi-word match asserts that this exact
# string occurs in the author's own data: `^na meeting` is not a category, it is
# one recurring entry in one calendar. A generic filter is written `workout`, not
# `^monday workout`. The shape is the signal, so this needs no corpus — which is
# the whole point, because the strings it catches are in no corpus.
ANCHORED_LITERAL = re.compile(r"\^([^|()\[\]{}?*+\\$^]{4,40})\$?")


def anchored_literals(path: Path, text: str) -> list[tuple[str, int]]:
    """(phrase, lineno) for anchored multi-word matches in this file's literals."""
    if path.suffix != ".py":
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    out: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        is_compile = (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                      and node.func.attr == "compile")
        if not (is_compile or isinstance(node, (ast.Set, ast.List, ast.Tuple, ast.Dict))):
            continue
        for lit in [n for n in ast.walk(node)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)]:
            for m in ANCHORED_LITERAL.finditer(lit.value):
                phrase = m.group(1).strip()
                if len(phrase.split()) > 1:
                    out.append((phrase, lit.lineno))
    return out


def matcher_vocabulary(path: Path, text: str) -> list[tuple[str, int]]:
    """(token, lineno) for capitalised tokens in this file's matcher vocabulary."""
    if path.suffix != ".py":
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    literals: list[ast.Constant] = []

    def strings_in(node):
        return [n for n in ast.walk(node)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)]

    for node in ast.walk(tree):
        is_compile = (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                      and node.func.attr == "compile")
        if is_compile or isinstance(node, (ast.Set, ast.List, ast.Tuple, ast.Dict)):
            literals.extend(strings_in(node))
    out = []
    for lit in literals:
        for m in VOCAB_TOKEN.finditer(lit.value):
            out.append((m.group(1), lit.lineno))
        for m in VOCAB_TOKEN_LOWER.finditer(lit.value):
            tok = m.group(1)
            if not _ordinary(tok):
                out.append((tok, lit.lineno))
    return out


def extract_artifacts(files: list[Path]) -> dict[str, list[tuple]]:
    """artifact -> [(kind, relpath, lineno, line)] for every public occurrence."""
    found: dict[str, list[tuple]] = defaultdict(list)
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        rel = str(path.relative_to(REPO))
        lines = text.split("\n")
        for lineno, line in enumerate(lines, 1):
            for kind, rx, min_len in EXTRACTORS:
                for m in rx.finditer(line):
                    val = (m.group(1) if m.groups() else m.group(0)).strip()
                    if len(val) < min_len or val in STOPWORDS or val in CONFIG_VOCAB:
                        continue
                    # QUOTED looks for a quoted *sentence*. A span with almost no
                    # letters is not one: on a line of code holding two short
                    # quoted literals, the regex pairs the closing quote of the
                    # first with the opening quote of the second and captures the
                    # punctuation between them. That span then matches comparable
                    # punctuation anywhere in the corpus, which is a finding about
                    # Python syntax rather than about anyone's data.
                    if kind == "QUOTED" and sum(c.isalpha() for c in val) < 8:
                        continue
                    found[val].append((kind, rel, lineno, line.strip()[:160]))
        for token, lineno in matcher_vocabulary(path, text):
            if token in STOPWORDS:
                continue
            ctx = lines[lineno - 1].strip()[:160] if 0 < lineno <= len(lines) else ""
            found[token].append(("VOCAB", rel, lineno, ctx))
    return found


# --- the corpus side ---------------------------------------------------------

# The host project's own private surfaces, relative to this repository's root —
# the same convention and the same optionality as `history_check.py` -> HOST_GLOBS
# (see CLAUDE.md -> The host project). A standalone clone has no host, these match
# nothing, and `main` prints the count it actually read: a silent zero would read
# exactly like a clean scan.
HOST_GLOBS = [
    "../*.md",
    "../*/*.md",
    "../*/*/*.md",
]
# `_data` is the corpus and is loaded by name below; `_meta` is this repository
# and is the thing being scanned, not something to scan against.
HOST_SKIP_DIRS = {"_meta", "_data"}


def corpus_host_sources() -> list[tuple[str, str]]:
    """(label, text) for the host's private notes, if a host is installed."""
    blobs: list[tuple[str, str]] = []
    seen: set[Path] = set()
    for glob in HOST_GLOBS:
        for p in sorted(REPO.glob(glob)):
            rp = p.resolve()
            if not p.is_file() or rp in seen:
                continue
            try:
                rel = rp.relative_to(REPO.parent.resolve())
            except ValueError:
                continue
            if rel.parts and rel.parts[0] in HOST_SKIP_DIRS:
                continue
            seen.add(rp)
            try:
                blobs.append((f"host/{rel}", p.read_text(encoding="utf-8")))
            except (UnicodeDecodeError, OSError):
                pass
    return blobs


def corpus_text_sources() -> list[tuple[str, str]]:
    """(label, text) for every private text blob, loaded once."""
    blobs: list[tuple[str, str]] = list(corpus_host_sources())
    for p in sorted(paths.CORPUS_DIR.glob("*")):
        if p.suffix in (".md", ".toml") and ".example." not in p.name and p.name != "README.md":
            blobs.append((f"corpus/{p.name}", p.read_text(encoding="utf-8")))
    for name, p in [("profile/people", paths.PEOPLE), ("profile/history", paths.HISTORY),
                    ("profile/active", paths.ACTIVE), ("profile/stable", paths.STABLE)]:
        if p.exists():
            blobs.append((name, p.read_text(encoding="utf-8")))
    data_dir = paths.PROFILE_DIR.parent
    for p in sorted(data_dir.glob("*.md")) + sorted(data_dir.glob("*/*.json")):
        if p.is_file() and p not in {paths.PEOPLE, paths.HISTORY, paths.ACTIVE, paths.STABLE}:
            try:
                blobs.append((f"data/{p.name}", p.read_text(encoding="utf-8")))
            except (UnicodeDecodeError, OSError):
                pass
    return blobs


def corpus_db_specs(deep: bool) -> list[tuple[str, "Path", list[tuple[str, list[str]]]]]:
    """(label, db path, [(table, [columns])]) per corpus, tiered by cost.

    METADATA columns — chat titles, display names, senders, subjects — are a few
    megabytes and hold most of what actually leaks: the name of a group, the
    person a chat is with, who sent a mail. They are always searched.

    BODY columns are far larger and cost two orders of magnitude more for the
    narrower case of a message quoted verbatim into a comment. They are searched
    under --deep. The default therefore finishes in seconds and SAYS which tier
    it ran, because a fast PASS that silently skipped the message bodies would
    be exactly the kind of false clean this tool exists to refuse.
    """
    sd = paths.SOURCES_DIR
    meta = [
        ("telegram.db", sd / "telegram.db",
         [("chats", ["name"]), ("users", ["name"])]),
        ("whatsapp.db", sd / "whatsapp.db",
         [("chats", ["name"]), ("users", ["name"])]),
        ("emails.db", sd / "emails.db", [("emails", ["sender", "recipient", "subject"])]),
        ("notes.db", sd / "notes.db", [("notes", ["title"])]),
        ("social.db", sd / "social.db", [("posts", ["sender", "context"])]),
    ]
    if not deep:
        return meta
    return meta + [
        ("telegram.db:text", sd / "telegram.db", [("messages", ["text", "from_name"])]),
        ("whatsapp.db:text", sd / "whatsapp.db", [("messages", ["text", "from_name"])]),
        ("emails.db:body", sd / "emails.db", [("emails", ["body"])]),
        ("notes.db:content", sd / "notes.db", [("notes", ["content"])]),
        ("social.db:content", sd / "social.db", [("posts", ["content"])]),
    ]


def corpus_numeric_ids() -> set[str]:
    """Every identifier the corpus holds as a NUMBER rather than as text.

    A telegram_id sits in an integer column, so searching message text for it
    finds nothing and the leak reads as clean. This is the half a text scan
    misses, and it is the half that leaked.
    """
    ids: set[str] = set()
    if paths.PEOPLE.exists():
        for p in json.loads(paths.PEOPLE.read_text(encoding="utf-8"))["people"]:
            for t in ([p.get("telegram_id")] + (p.get("telegram_ids") or [])):
                if t:
                    ids.add(str(int(t)))
    tg = paths.SOURCES_DIR / "telegram.db"
    if tg.exists():
        con = sqlite3.connect(f"file:{tg}?mode=ro", uri=True)
        for q in ("SELECT DISTINCT telegram_id FROM chats WHERE telegram_id IS NOT NULL",
                  "SELECT DISTINCT id FROM users",
                  "SELECT DISTINCT from_user_id FROM messages WHERE from_user_id IS NOT NULL"):
            try:
                ids.update(str(abs(int(r[0]))) for r in con.execute(q) if r[0] is not None)
            except sqlite3.Error:
                pass
        con.close()
    return ids


# A timestamp in any spelling: ISO, space-separated, or compact (20010203T040506Z).
TIMESTAMP = re.compile(r"(?<!\d)(\d{4})-?(\d\d)-?(\d\d)[T ](\d\d):?(\d\d):?(\d\d)(?!\d)")
# Digits with optional thousands separators, long enough not to be ordinary.
COUNT = re.compile(r"(?<![\w.,-])(\d{1,3}(?:,\d{3})+|\d{4,})(?![\w-])")
DAY = re.compile(r"(?<!\d)(\d{4}-\d\d-\d\d)(?!\d)")


def corpus_facts(files: list[Path]) -> list[dict]:
    """Published facts ABOUT the corpus: a row's exact timestamp, the first or
    last day of a table, a table's row count. None is a text value, so neither
    differential direction can see one."""
    stamps, days, counts = defaultdict(list), defaultdict(list), defaultdict(list)
    for path in files:
        try:
            lines = path.read_text(encoding="utf-8").split("\n")
        except (UnicodeDecodeError, OSError):
            continue
        rel = str(path.relative_to(REPO))
        for ln, line in enumerate(lines, 1):
            at = (rel, ln, line.strip()[:160])
            for m in TIMESTAMP.finditer(line):
                stamps["{}-{}-{} {}:{}:{}".format(*m.groups())].append(at)
            for m in DAY.finditer(line):
                days[m.group(1)].append(at)
            for m in COUNT.finditer(line):
                counts[int(m.group(1).replace(",", ""))].append(at)
    out: list[dict] = []

    def add(value, kind, label, where):
        out.extend({"value": str(value), "kind": kind, "corpus": [label], "file": f,
                    "line": n, "context": c} for f, n, c in where)

    for db in sorted(paths.SOURCES_DIR.glob("*.db")):
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        con.text_factory = lambda b: b.decode("utf-8", "replace")
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                            "AND name NOT LIKE 'sqlite_%'")]
        for t in tables:
            n = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            # A round count or a bare year-sized one cannot identify a corpus.
            if n in counts and n > 2100 and n % 1000:
                add(n, "ROWCOUNT", f"{db.name}:{t}", counts[n])
            for col in [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')]:
                if "date" not in col or col.endswith("unixtime"):
                    continue
                lo, hi = con.execute(f'SELECT MIN("{col}"), MAX("{col}") FROM "{t}" '
                                     f'WHERE "{col}" LIKE \'____-__-__%\'').fetchone()
                for edge in {str(v)[:10] for v in (lo, hi) if v}:
                    if edge in days:
                        add(edge, "BOUNDARY", f"{db.name}:{t}.{col}", days[edge])
                if stamps:
                    q = ",".join("?" * len(stamps))
                    for (s,) in con.execute(f"SELECT DISTINCT substr(replace(\"{col}\",'T',' '),1,19) "
                                            f"FROM \"{t}\" WHERE substr(replace(\"{col}\",'T',' '),1,19) IN ({q})",
                                            list(stamps)):
                        add(s, "TIMESTAMP", f"{db.name}:{t}.{col}", stamps[s])
        con.close()
    return out


def search_corpus(needles: set[str], deep: bool, progress=print) -> dict[str, set[str]]:
    """needle -> {corpus labels it occurs in}.

    One normalised blob per corpus, then `str.find` per needle. That looks like
    the naive choice and is the fast one: `str.find` is C `memmem`, while a
    regex alternation of a few hundred differently-starting literals has no fast
    path in CPython and tries every branch at every position. Measured on this
    corpus the alternation ran over ten minutes and did not finish; the same
    work with `find` takes under two.
    """
    hits: dict[str, set[str]] = defaultdict(set)
    if not needles:
        return hits
    by_norm: dict[str, set[str]] = {}
    for n in needles:
        k = _norm(n)
        if k:
            by_norm.setdefault(k, set()).add(n)
    norms = list(by_norm)

    def feed(label: str, text: str) -> None:
        blob = _norm(text)
        if not blob:
            return
        for k in norms:
            if blob.find(k) >= 0:
                hits_for = by_norm[k]
                for orig in hits_for:
                    hits[orig].add(label)

    for label, text in corpus_text_sources():
        feed(label, text)

    for label, path, tables in corpus_db_specs(deep):
        if not path.exists():
            continue
        progress(f"    … {label}", file=sys.stderr, flush=True)
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        con.text_factory = lambda b: b.decode("utf-8", "replace")
        for table, cols in tables:
            try:
                cur = con.execute(f"SELECT {','.join(cols)} FROM {table}")
            except sqlite3.Error:
                continue
            # One blob per column set: `find` is only cheap when it runs over a
            # large contiguous string, not once per row.
            buf = [c for row in cur for c in row if isinstance(c, str) and c]
            if buf:
                feed(label, "\n".join(buf))
        con.close()
    return hits


# --- reverse direction -------------------------------------------------------

# A capitalised run in host prose: names, places, organisations, venues. Latin and
# Cyrillic both, since the host notes are mixed-language like the rest of the corpus.
HOST_PROPER = re.compile(r"\b([A-ZА-ЯЁ][A-Za-zА-Яа-яЁё]{4,})\b")


def corpus_vocabulary() -> dict[str, str]:
    """Distinctive corpus terms -> what kind of thing each is.

    The forward scan tokenises public files and asks the corpus about each
    token. That misses a term the extractors do not produce — a one-word chat
    title, a company name inside a longer phrase. This is the other direction.

    The host's notes contribute their proper nouns. They are free prose rather
    than keyed fields, so there is nothing to read a `name` out of; a
    capitalised token the dictionary does not know is the available proxy, and
    without the dictionary filter this direction would be ordinary English.
    """
    vocab: dict[str, str] = {}
    for _label, text in corpus_host_sources():
        for m in HOST_PROPER.finditer(text):
            tok = m.group(1)
            if not _ordinary(tok):
                vocab.setdefault(tok, "host-note")
    if paths.PEOPLE.exists():
        for p in json.loads(paths.PEOPLE.read_text(encoding="utf-8"))["people"]:
            for n in [p.get("name")] + (p.get("name_variants") or []):
                if n and len(n.strip()) >= 5:
                    vocab[n.strip()] = "person"
            for e in (p.get("emails") or []):
                vocab[e] = "email"
            for ph in (p.get("phones") or []):
                vocab[ph] = "phone"
            if (loc := p.get("location")):
                vocab.setdefault(loc, "location")
    if paths.STABLE.exists():
        st = json.loads(paths.STABLE.read_text(encoding="utf-8"))
        for key in ("company_profiles", "online_profiles"):
            v = st.get(key) or {}
            if isinstance(v, dict):
                for name in v:
                    if len(str(name)) >= 4:
                        vocab[str(name)] = key.rstrip("s")
    tg = paths.SOURCES_DIR / "telegram.db"
    if tg.exists():
        con = sqlite3.connect(f"file:{tg}?mode=ro", uri=True)
        con.text_factory = lambda b: b.decode("utf-8", "replace")
        try:
            for (name,) in con.execute("SELECT DISTINCT name FROM chats WHERE name IS NOT NULL"):
                if name and len(name.strip()) >= 5:
                    vocab.setdefault(name.strip(), "chat-title")
        except sqlite3.Error:
            pass
        con.close()
    return vocab


# Corpus terms that cannot carry identity however often they occur: platform
# names, and the nouns a chat export uses for its own furniture. A people.json
# location or a chats row legitimately holds "Telegram" or "Unknown", and every
# mention of the platform in a doc then reports as a finding, which buries the handful that mean something.
# Every entry is a hole in the scan, so each must be a word that cannot identify
# anyone, and the count of what they hid is printed rather than dropped.
GENERIC_TERMS = {
    "telegram", "whatsapp", "signal", "viber", "skype", "discord", "slack",
    "twitter", "facebook", "instagram", "linkedin", "youtube", "tiktok",
    "reddit", "medium", "github", "gmail", "google", "unknown", "deleted account",
    "saved messages", "friends", "replies", "stickers", "channel", "group",
    "notes", "calendar", "contacts", "favorites", "archive",
}


def search_public(vocab: dict[str, str], files: list[Path]) -> tuple[list[dict], list[dict]]:
    """Every corpus term that appears in a public file.

    Returns (findings, suppressed) — suppressed holds the GENERIC_TERMS hits,
    reported as a count so the filter stays visible instead of silently
    shrinking the scan.
    """
    terms = {t: k for t, k in vocab.items() if t not in BUILTIN_ALLOW and t not in STOPWORDS}
    by_norm = {}
    for t in terms:
        n = _norm(t)
        if n:
            by_norm.setdefault(n, set()).add(t)
    norms = sorted(by_norm, key=len, reverse=True)
    chunks = [norms[i:i + 400] for i in range(0, len(norms), 400)]
    regexes = [re.compile(r"(?<![\w])(" + "|".join(re.escape(n) for n in c) + r")(?![\w])")
               for c in chunks]
    out: list[dict] = []
    suppressed: list[dict] = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        rel = str(path.relative_to(REPO))
        for lineno, line in enumerate(text.split("\n"), 1):
            ln = _norm(line)
            if not ln:
                continue
            for rx in regexes:
                for m in rx.finditer(ln):
                    for orig in by_norm.get(m.group(1), ()):
                        row = {"term": orig, "kind": terms[orig], "file": rel,
                               "line": lineno, "context": line.strip()[:160]}
                        bucket = suppressed if _norm(orig) in GENERIC_TERMS else out
                        bucket.append(row)
    return out, suppressed


DEFAULT_ALLOW = REPO / "leakcheck-allow.txt"


def allowlist_echo_allow(allow_path: Path, values: set[str],
                         files: list[Path]) -> set[str]:
    """The entries the allowlist is permitted to spell inside itself.

    The allowlist is a tracked file, so writing a value here creates an
    occurrence of that value in a tracked file — and the entry then suppresses
    the finding reporting it. Left alone that is a fixed point: the one file the
    scan can never report is the file listing what the scan ignores.

    Exempting the allowlist wholesale would seal the fixed point in. The way out
    is a condition: an entry may be echoed here only if another tracked file
    already publishes that exact string. Then the entry asserts nothing git did
    not already ship, and the echo is genuinely inert. An entry that occurs
    nowhere else is the allowlist leaking on its own account and stays a finding
    — which is what a value drawn from the corpus looks like.

    The comparison is byte-exact, deliberately, while everything else here is
    normalised: a corpus spelling usually differs from the published one only in
    case or punctuation, and that difference is the leak. A chat title written
    with an interior capital is not published by the lowercase ordinary word it
    collided with.
    """
    corpus_of_repo = []
    for p in files:
        if p == allow_path:
            continue
        try:
            corpus_of_repo.append(p.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, OSError):
            continue
    blob = "\n".join(corpus_of_repo)
    return {v for v in values if v in blob}


def load_allow(path: Path | None) -> tuple[set[str], set[tuple[str, str]]]:
    """(global values, {(tracked path, normalised value)}) read from the allowlist.

    Two syntaxes, because an entry's blast radius is part of what gets reviewed:

        Big Five                        global — exempt in every tracked file
        docs/example-cast.md :: Acme    scoped — exempt in that file only

    A bare value holes the scan repo-wide and for good. List a surname globally
    because an invented cast uses it, and a real person with that surname quoted
    into any file afterwards is exempt too, with nothing saying so. Scoping an
    entry to the file whose occurrence was actually read keeps the hole the size
    of the review.

    The scoped form is also what keeps a REVERSE entry from publishing the thing
    it suppresses. A reverse finding's value is drawn from the corpus, not from
    the file, so listing it verbatim writes a private spelling into a tracked
    file — the scan's own output becoming the leak. Comparison is normalised, so
    naming the tracked file's own spelling suppresses the finding just as well
    while publishing nothing that was not already published.

    A value containing `::` has to use the scoped form; there is no escape.
    """
    allow = set(BUILTIN_ALLOW)
    scoped: set[tuple[str, str]] = set()
    if path and path.exists():
        for ln in path.read_text(encoding="utf-8").split("\n"):
            ln = ln.split("#", 1)[0].strip()
            if not ln:
                continue
            if "::" in ln:
                rel, _, val = ln.partition("::")
                rel, val = rel.strip(), val.strip()
                if rel and val:
                    scoped.add((rel, _norm(val)))
            else:
                allow.add(ln)
    return allow, scoped


def self_check() -> int:
    """Regression assertions for the allowlist's own two rules.

    Both rules fail invisibly, which is why they are asserted here rather than
    trusted to a scan: an entry spelling a corpus value suppresses the finding
    that reports it, and a global entry exempts every file the repo later gains.
    Neither failure appears in a scan's output, so running one cannot catch it.
    """
    import tempfile

    # Every fixture value below is invented and occurs in no real corpus. That is
    # a requirement, not neatness: a test that reuses a value from a finding
    # writes that value into a tracked file, which is the defect under test.
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        alw = d / "allow.txt"
        alw.write_text("# comment\nzzyzx plok\n\n"
                       "docs/example-cast.md :: zzyzx\n"
                       "bad :: \n", encoding="utf-8")
        allow, scoped = load_allow(alw)
        assert "zzyzx plok" in allow, "a bare line is a global value"
        assert "docs/example-cast.md :: zzyzx" not in allow, "a scoped line is not global"
        assert ("docs/example-cast.md", _norm("zzyzx")) in scoped, scoped
        assert len(scoped) == 1, "a scoped line with no value is not an entry"

        # Case-insensitive on the value, so naming the tracked spelling suppresses
        # a corpus spelling that differs only in case — the whole point of scoping.
        assert ("docs/example-cast.md", _norm("zZyZx")) in scoped

        published = d / "published.md"
        published.write_text("the published token zzyzx\n", encoding="utf-8")
        echo = allowlist_echo_allow(alw, {"zzyzx", "zZyZx", "plokqwrt"}, [alw, published])
        assert echo == {"zzyzx"}, echo
        assert "zZyZx" not in echo, ("a spelling only the allowlist carries is a "
                                     "finding, not an exemption — case is where a "
                                     "corpus value hides")
        assert "plokqwrt" not in echo, "a value in no other tracked file is not inert"

        # ANCHORED: shape only, so these fixtures need no corpus. The regression
        # that matters is the skip-list shape — an anchored multi-word match is a
        # specific entry in one person's data, and it is in no corpus to be found
        # differentially.
        src = (
            "import re\n"
            "SKIP = [r'^na meeting', r'^therapy session$', r'^monday workout',\n"
            "        r'^sleep$', r'^workout\\b', r'^(?:a|b) thing$']\n"
            "RX = re.compile(r'^out of office')\n"
        )
        f = d / "fixture.py"
        f.write_text(src, encoding="utf-8")
        got = {p for p, _ in anchored_literals(f, src)}
        assert "na meeting" in got, got
        assert "therapy session" in got, got
        assert "monday workout" in got, got
        assert "out of office" in got, "a bare re.compile literal counts too"
        assert "sleep" not in got, "single word is a category, not a specific entry"
        assert "workout" not in got, "single word, and \\b is not part of the phrase"
        assert not any("?" in p or "(" in p for p in got), \
            "an alternation is a pattern, not one person's entry"

        m = TIMESTAMP.search('content="20010203T040506Z"')
        assert m and m.groups() == ("2001", "02", "03", "04", "05", "06"), "compact stamp"
        assert TIMESTAMP.search("2001-02-03T04:05:06"), "ISO stamp"
        assert COUNT.search("holds 12,345 rows").group(1) == "12,345"

        # The lowercase vocabulary pass: a proper noun in lower case must survive
        # where an ordinary word does not. This is the hole that let a venue
        # through while the forward scan reported PASS.
        lit = "zzyzxium plokqwrt"
        toks = {t for t, _ in matcher_vocabulary(f, f"X = [r'{lit}']")}
        assert "zzyzxium" in toks, toks
        if _DICT:
            assert not ({t for t, _ in matcher_vocabulary(f, "X = [r'because']")} & {"because"}), \
                "an ordinary dictionary word is not matcher vocabulary"
    print("leakcheck self-check: PASS")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--self-check", action="store_true",
                    help="run the allowlist regression assertions and exit")
    ap.add_argument("--allow", type=Path,
                    help=f"file of allowlisted values, one per line "
                         f"(default: {DEFAULT_ALLOW.name} if present)")
    ap.add_argument("--no-allow", action="store_true",
                    help="ignore the allowlist and report every overlap")
    ap.add_argument("--json", action="store_true", dest="as_json")
    ap.add_argument("--forward-only", action="store_true")
    ap.add_argument("--reverse-only", action="store_true")
    ap.add_argument("--limit", type=int, default=40, help="findings shown per direction")
    ap.add_argument("--deep", action="store_true",
                    help="also search message bodies and mail bodies (~2 min). The "
                         "default searches metadata only and says so; a fast PASS is "
                         "not evidence about the bodies it did not read.")
    a = ap.parse_args()

    if a.self_check:
        return self_check()

    if not paths.PROFILE_DIR.exists():
        print(f"FAIL: no corpus at {paths.PROFILE_DIR}.\n"
              "This scan compares the published files against the private data; with "
              "nothing to compare against it cannot run, and reporting zero findings "
              "would be a false clean.", file=sys.stderr)
        return 2

    # The repo's own reviewed allowlist is the default, so a bare run reports the
    # unreviewed remainder. `--allow` points elsewhere; `--no-allow` turns it off
    # and shows every overlap, which is what a fresh audit of the allowlist wants.
    allow_path = None if a.no_allow else (a.allow or DEFAULT_ALLOW)
    allow, scoped = load_allow(allow_path)
    files = tracked_files()
    # Structural, not reviewed: applied under --no-allow too, because an audit of
    # the allowlist is not an audit of what git publishes by itself.
    own_paths = tracked_path_allow(files)
    allow |= own_paths
    origin = allow_path.name if allow_path and allow_path.exists() else "none"
    print(f"[*] {len(files)} tracked files   corpus: {paths.PROFILE_DIR}   "
          f"allowlist: {origin} ({len(allow) - len(own_paths)} global, "
          f"{len(scoped)} file-scoped) + {len(own_paths)} tracked paths",
          file=sys.stderr, flush=True)

    # The allowlist's own echo of its entries, exempt only where another tracked
    # file already publishes the same string byte for byte. See
    # `allowlist_echo_allow`: this is the one exemption that is conditional,
    # because it is the one that would otherwise be circular.
    echo_rel, echo_norms = None, set()
    orphan: list[dict] = []
    if allow_path and allow_path.exists():
        listed = {ln.split("#", 1)[0].strip() for ln in
                  allow_path.read_text(encoding="utf-8").split("\n")}
        listed = {(v.partition("::")[2].strip() if "::" in v else v) for v in listed}
        listed.discard("")
        echo_ok = allowlist_echo_allow(allow_path, listed, files)
        echo_norms = {_norm(v) for v in echo_ok}
        try:
            echo_rel = str(allow_path.resolve().relative_to(REPO))
        except ValueError:  # an --allow file from outside the repo is not published
            echo_rel = None
        for v in sorted(listed - echo_ok):
            orphan.append({"value": v, "kind": "ALLOWLIST", "corpus": ["allowlist-only"],
                           "file": echo_rel or str(allow_path), "line": 0,
                           "context": "listed here and published in no other tracked file"})

    def exempt(value: str, rel: str) -> bool:
        """Is this value exempt in THIS file? Scope is per occurrence, not per value."""
        if rel == echo_rel:
            return _norm(value) in echo_norms
        return value in allow or (rel, _norm(value)) in scoped

    # ANCHORED runs regardless of --forward-only/--reverse-only: those flags select
    # between the two differential directions, and this is not one of them.
    anchored: list[dict] = []
    print("[*] ANCHORED: anchored multi-word matcher literals …", file=sys.stderr, flush=True)
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        rel = str(path.relative_to(REPO))
        lines = text.split("\n")
        for phrase, lineno in anchored_literals(path, text):
            if exempt(phrase, rel):
                continue
            ctx = lines[lineno - 1].strip()[:160] if 0 < lineno <= len(lines) else ""
            anchored.append({"value": phrase, "kind": "ANCHORED", "corpus": ["shape-only"],
                             "file": rel, "line": lineno, "context": ctx})
    print(f"    {len(anchored)} unreviewed anchored literal(s)", file=sys.stderr, flush=True)

    forward: list[dict] = []
    if not a.reverse_only:
        print("[*] FORWARD: extracting artifacts from public files …", file=sys.stderr, flush=True)
        artifacts = extract_artifacts(files)
        # A value stays a candidate while ANY of its occurrences is unexempt, and
        # the exempt occurrences are dropped where the findings are built. Filtering
        # whole values here instead would make one scoped entry exempt the value
        # everywhere, which is the scoping this parameter exists to avoid.
        cand = {v for v, occ in artifacts.items()
                if any(not exempt(v, rel) for _, rel, _, _ in occ)}
        print(f"    {len(cand)} distinct artifacts", file=sys.stderr, flush=True)

        print("[*] FORWARD: checking numeric ids against corpus id columns …", file=sys.stderr, flush=True)
        numeric = corpus_numeric_ids()
        for val in sorted(cand):
            if val.isdigit() and val in numeric:
                for kind, rel, ln, ctx in artifacts[val]:
                    if exempt(val, rel):
                        continue
                    forward.append({"value": val, "kind": kind, "corpus": ["id-column"],
                                    "file": rel, "line": ln, "context": ctx})
        print(f"    {len(forward)} id hit(s)", file=sys.stderr, flush=True)

        tier = "DEEP (metadata + message/mail bodies)" if a.deep else "metadata only — pass --deep for bodies"
        print(f"[*] FORWARD: scanning corpus text — {tier}", file=sys.stderr, flush=True)
        textual = {v for v in cand if not v.isdigit()}
        hits = search_corpus(textual, deep=a.deep)
        for val, where in hits.items():
            for kind, rel, ln, ctx in artifacts[val]:
                if exempt(val, rel):
                    continue
                forward.append({"value": val, "kind": kind, "corpus": sorted(where),
                                "file": rel, "line": ln, "context": ctx})
        print(f"    {len(forward)} total forward finding(s)", file=sys.stderr, flush=True)

        facts = [r for r in corpus_facts(files) if not exempt(r["value"], r["file"])]
        forward += facts
        print(f"    {len(facts)} corpus-fact finding(s) (timestamp / boundary / row count)",
              file=sys.stderr, flush=True)

    reverse: list[dict] = []
    generic: list[dict] = []
    if not a.forward_only:
        print("[*] REVERSE: building corpus vocabulary …", file=sys.stderr, flush=True)
        vocab = corpus_vocabulary()
        print(f"    {len(vocab)} distinctive terms", file=sys.stderr, flush=True)
        kept, generic = search_public(vocab, files)
        reverse = [r for r in kept if not exempt(r["term"], r["file"])]
        generic = [r for r in generic if not exempt(r["term"], r["file"])]
        print(f"    {len(reverse)} reverse finding(s), "
              f"{len(generic)} generic-term hit(s) suppressed "
              f"({len({r['term'] for r in generic})} distinct)",
              file=sys.stderr, flush=True)

    # --- blocking vs advisory ------------------------------------------------
    # Two of the checks are broad by design and have not been reviewed down to
    # zero: the lowercase half of the matcher-vocabulary pass, and the host
    # notes' proper nouns. Both are low-precision because neither has a reliable
    # way to tell a venue from an ordinary word — there is no Russian word list
    # at all, and an English one holds lemmas.
    #
    # They are reported and counted, and they do not fail the run. A gate that
    # cannot go green gets bypassed, and a bypassed gate is decoration — the
    # same reason `.githooks/pre-push` runs the metadata tier rather than
    # `--deep`. Reviewing these down to zero is a pre-publication step, exactly
    # like `--deep`: the counts are printed so a pass can never be mistaken for
    # having read them.
    def _advisory(row: dict, keyname: str) -> bool:
        if row["kind"] == "host-note":
            return True
        return row["kind"] == "VOCAB" and row.get(keyname, "")[:1].islower()

    adv = [r for r in forward if _advisory(r, "value")]
    forward = [r for r in forward if not _advisory(r, "value")]
    adv += [r for r in reverse if _advisory(r, "term")]
    reverse = [r for r in reverse if not _advisory(r, "term")]

    total_findings = len(forward) + len(reverse) + len(orphan) + len(anchored)
    if a.as_json:
        # stdout is the data and nothing else, so `| jq` works without a filter.
        print(json.dumps({
            "tier": "deep" if a.deep else "metadata-only",
            "bodies_searched": bool(a.deep),
            "forward": forward, "reverse": reverse, "allowlist_only": orphan,
            "anchored": anchored, "advisory": adv, "suppressed_generic": generic,
            "verdict": "FAIL" if total_findings else "PASS",
        }, ensure_ascii=False, indent=2))
    else:
        for label, rows, keyname in (("FORWARD", forward, "value"),
                                     ("REVERSE", reverse, "term"),
                                     ("ANCHORED", anchored, "value"),
                                     ("ALLOWLIST", orphan, "value")):
            print(f"\n=== {label}: {len(rows)} finding(s) ===")
            by_val: dict[str, list[dict]] = defaultdict(list)
            for r in rows:
                by_val[r[keyname]].append(r)
            for i, (val, rs) in enumerate(sorted(by_val.items(), key=lambda kv: -len(kv[1]))):
                if i >= a.limit:
                    print(f"  … {len(by_val) - a.limit} more distinct value(s) not shown "
                          f"(--limit, or --json for all)")
                    break
                where = rs[0].get("corpus") or [rs[0]["kind"]]
                print(f"  {val!r}  [{rs[0]['kind']}] in {', '.join(where)}")
                for r in rs[:3]:
                    print(f"      {r['file']}:{r['line']}  {r['context'][:110]}")
                if len(rs) > 3:
                    print(f"      … and {len(rs) - 3} more occurrence(s)")

    total = total_findings
    tier = "deep" if a.deep else "metadata-only"
    out = sys.stderr if a.as_json else sys.stdout
    adv_distinct = len({r.get("value") or r.get("term") for r in adv})
    print(f"\nleakcheck: forward={len(forward)} reverse={len(reverse)} "
          f"anchored={len(anchored)} allowlist_only={len(orphan)} "
          f"advisory={len(adv)} ({adv_distinct} distinct, NOT blocking) "
          f"suppressed_generic={len(generic)}  hosts={len(corpus_host_sources())} "
          f"dict={'yes' if _DICT else 'NO — Latin filter disabled'}  "
          f"tier={tier}  {'FAIL' if total else 'PASS'}", file=out)
    if adv:
        print(f"ADVISORY: {adv_distinct} distinct unreviewed term(s) from the lowercase "
              "matcher-vocabulary pass and the host notes. These do NOT fail the run — "
              "neither check can tell a venue from an ordinary word on its own. Review "
              "them to zero before making the repository public, the same way --deep is "
              "a pre-publication step; `--json` lists them under \"advisory\". A PASS "
              "above is not a statement about this list.", file=out)
    if orphan:
        print("An ALLOWLIST finding means this file is the only thing publishing "
              "that string: the entry is the leak. Delete it and scope the exemption "
              "to the tracked spelling instead.", file=out)
    if anchored:
        print("An ANCHORED finding is a literal that anchors a complete multi-word "
              "match, so it asserts that this exact string occurs in the author's own "
              "data. It is reported on shape, NOT on a corpus hit — the class exists "
              "precisely because such a string is in no corpus. Replace it with a "
              "generic pattern, move it to the taxonomy file beside the corpus, or — "
              "if it genuinely describes a data format rather than one person's life — "
              "allowlist it scoped to its file.", file=out)
    if not a.deep and not a.reverse_only:
        print("NOTE: message and mail bodies were NOT searched. Re-run with --deep "
              "before publishing; this result says nothing about them.", file=out)
    return 1 if total else 0


if __name__ == "__main__":
    raise SystemExit(main())
