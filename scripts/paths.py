#!/usr/bin/env python3
"""Where the data lives, resolved once.

This repository holds the engine. The corpus it runs against is private and is
never committed, so every script asks this module for a path instead of
building one from its own location — a path built relative to `__file__`
hard-codes one layout, and there are two in use.

Resolution order, highest first:

  1. ``$PERSONAL_PROFILE_DIR`` / ``$PERSONAL_OUTPUT_DIR`` — per-run override,
     and the way a one-off command points at a copy without editing anything.
  2. ``config.toml`` at the repository root, keys ``profile_dir`` and
     ``output_dir``. Relative values resolve against the repository root. See
     ``config.example.toml``; the real file is gitignored, because where
     somebody keeps their corpus is their business and not this project's.
  3. The defaults below: ``profile/`` in-tree and gitignored, and for job
     files a temp directory OUTSIDE any repository. A fresh clone therefore
     works with no configuration at all — drop a profile into ``profile/``
     and the gates run, and no job file is ever written into a tree.

The directories are NOT created on import. A missing profile is a real
condition a caller has to handle, and a module that quietly mkdirs one turns
"you have no data" into "every gate reports zero", which reads like a clean
run. Use `require()` at the point of use to fail loudly instead.

    from paths import HISTORY, PEOPLE, OUTPUT_DIR, require
    history = json.loads(require(HISTORY).read_text(encoding="utf-8"))
"""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO / "config.toml"

DEFAULT_PROFILE_DIR = "profile"
# Job files are scratch: a writer reads one, applies it, and the record of the
# change is the change itself. They used to persist in the tree, where they
# became a second, unschema'd copy of the corpus that no gate ever cleaned —
# every `why` string quoting the rows, people and content it justified. The
# default is therefore outside any repository and is never committed.
DEFAULT_OUTPUT_DIR = None


def _load_config() -> dict:
    """Read config.toml, or return {}. A malformed file raises rather than
    falling back: silently reverting to the default layout would run the
    engine against the wrong corpus, which is worse than not running."""
    if not CONFIG_PATH.exists():
        return {}
    try:
        with CONFIG_PATH.open("rb") as fh:
            return tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit(f"{CONFIG_PATH}: {exc}") from exc


_CONFIG = _load_config()


def _resolve(env_var: str, config_key: str, default: str) -> tuple[Path, str]:
    """Return (path, where-it-came-from). The provenance string is carried so
    an error message can name the thing the reader has to edit."""
    raw = os.environ.get(env_var)
    if raw:
        return Path(raw).expanduser().resolve(), f"${env_var}"
    raw = _CONFIG.get(config_key)
    if raw:
        p = Path(str(raw)).expanduser()
        p = p if p.is_absolute() else REPO / p
        return p.resolve(), f"{CONFIG_PATH.name}:{config_key}"
    if default is None:
        import tempfile
        return Path(tempfile.gettempdir(), "personal-jobs").resolve(), "default (temp dir)"
    return (REPO / default).resolve(), f"default ({default}/)"


PROFILE_DIR, PROFILE_ORIGIN = _resolve("PERSONAL_PROFILE_DIR", "profile_dir", DEFAULT_PROFILE_DIR)
CORPUS_DIR, CORPUS_ORIGIN = _resolve("PERSONAL_CORPUS_DIR", "corpus_dir", "corpus")
OUTPUT_DIR, OUTPUT_ORIGIN = _resolve("PERSONAL_OUTPUT_DIR", "output_dir", DEFAULT_OUTPUT_DIR)

# The host project this engine is installed into, if any. Nothing about a host is
# written in this repository: its location, which of its files are instruction
# surfaces, and which of its directories to leave out of a scan are all
# installation settings in config.toml. Unset, there is no host — every host
# scan matches nothing and says so.
_host_raw = os.environ.get("PERSONAL_HOST_DIR") or _CONFIG.get("host_dir")
if _host_raw:
    _hp = Path(str(_host_raw)).expanduser()
    HOST_DIR = (_hp if _hp.is_absolute() else REPO / _hp).resolve()
else:
    HOST_DIR = None
HOST_INSTRUCTION_GLOBS = list(_CONFIG.get("host_instruction_globs", []))
HOST_NOTE_GLOBS = list(_CONFIG.get("host_note_globs", ["*.md", "*/*.md", "*/*/*.md"]))
HOST_SKIP_DIRS = set(_CONFIG.get("host_skip_dirs", []))


def host_files(globs: list[str]) -> list[tuple[Path, Path]]:
    """(path, host-relative path) for each host file matching `globs`.

    Files inside this repository and under `host_skip_dirs` are left out, so a
    host glob never re-reads the engine as if it were host content."""
    if HOST_DIR is None:
        return []
    out, seen = [], set()
    for g in globs:
        for p in sorted(HOST_DIR.glob(g)):
            rp = p.resolve()
            if not p.is_file() or rp in seen or REPO == rp or REPO in rp.parents:
                continue
            rel = rp.relative_to(HOST_DIR)
            if rel.parts and rel.parts[0] in HOST_SKIP_DIRS:
                continue
            seen.add(rp)
            out.append((p, rel))
    return out


ACTIVE = PROFILE_DIR / "active.json"
STABLE = PROFILE_DIR / "stable.json"
PEOPLE = PROFILE_DIR / "people.json"
HISTORY = PROFILE_DIR / "history.json"

SOURCES_DIR = REPO / "sources"
VOCAB_DIR = REPO / "vocab"


def load_vocab(name: str) -> tuple[dict, str]:
    """Read `vocab/<name>.toml`, falling back to the tracked `.example` copy.

    The word lists a matcher runs on are installation data: an affect stem list
    is tuned against one corpus's collisions, and a calendar category list is
    the vocabulary of one diary. So the tuned file is gitignored and only the
    starter ships.

    Returns the parsed table and which file it came from. **Callers must report
    the origin**, because a run scored against the starter list is a different
    claim from one scored against the tuned list, and the numbers look
    identical. Same no-silent-fallback reasoning as `connect_source`.
    """
    real, example = VOCAB_DIR / f"{name}.toml", VOCAB_DIR / f"{name}.example.toml"
    path = real if real.exists() else example
    if not path.exists():
        raise SystemExit(
            f"no vocabulary for {name!r}: neither {real} nor {example} exists"
        )
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh), ("tuned" if path is real else "example")
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit(f"{path}: {exc}") from exc


def load_corpus() -> tuple[dict, str]:
    """Settings describing this installation's corpus, and where they came from.

    `corpus.toml` in CORPUS_DIR overrides the tracked starter key by key, so a
    partial file is valid. No value describing a corpus belongs in code.
    """
    real = CORPUS_DIR / "corpus.toml"
    out: dict = {}
    for path in (REPO / "corpus" / "corpus.example.toml", real):
        if path.exists():
            try:
                with path.open("rb") as fh:
                    out.update(tomllib.load(fh))
            except tomllib.TOMLDecodeError as exc:
                raise SystemExit(f"{path}: {exc}") from exc
    return out, ("configured" if real.exists() else "example")


CORPUS, CORPUS_SETTINGS = load_corpus()


def connect_source(name: str, *, write: bool = False):
    """Open a source corpus read-only, or fail naming the path it resolved to.

    Use this instead of `sqlite3.connect()` for every corpus read, including a
    one-off. Both the `sqlite3` CLI and the Python driver **create** a missing
    database rather than failing, so a name resolved against the wrong
    directory opens a brand-new empty file, returns zero rows, and reports that
    as an absence — a verdict indistinguishable from a real one, and the reason
    a stray 0-byte `.db` turns up beside whatever directory a session was in.
    `mode=ro` is the only form that refuses instead of creating.

    Takes a bare filename, resolved against `SOURCES_DIR`. A relative path is
    rejected rather than resolved: it would resolve against the current
    directory, which is the whole defect. `write=True` is for the importers
    that build a corpus and is the only path allowed to create.
    """
    import sqlite3

    p = Path(name)
    if not p.is_absolute():
        if len(p.parts) > 1:
            raise ValueError(
                f"connect_source({name!r}): pass a bare filename, not a path. "
                f"A relative path resolves against the current directory and "
                f"creates an empty database there. Sources live in {SOURCES_DIR}."
            )
        p = SOURCES_DIR / p

    if write:
        p.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(p))
    else:
        if not p.exists():
            raise FileNotFoundError(
                f"no source database at {p}\n"
                f"  Sources directory: {SOURCES_DIR} "
                f"({'exists' if SOURCES_DIR.exists() else 'MISSING'})\n"
                f"  Nothing was created — this is a real absence, not an empty result."
            )
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)

    # Several corpora hold bytes that are not valid UTF-8, so a strict decode
    # aborts a sweep partway through on data that is otherwise readable.
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    return con


def require(path: Path) -> Path:
    """Return `path`, or raise naming the setting that would fix it.

    Raised rather than returned-as-None: a caller that treats a missing profile
    as an empty one scores every gate against zero milestones and prints a
    verdict that looks like a pass.
    """
    if path.exists():
        return path
    origin = OUTPUT_ORIGIN if OUTPUT_DIR in path.parents or path == OUTPUT_DIR else PROFILE_ORIGIN
    raise FileNotFoundError(
        f"{path} not found — data location came from {origin}. "
        f"Set it in {CONFIG_PATH.name} or via the matching PERSONAL_*_DIR variable."
    )


def load_json(path: Path):
    """Read a profile file, or exit with the one sentence that fixes it.

    Use this instead of `json.load(open(...))` anywhere a profile file is read
    at startup. A fresh clone has no profile, and a FileNotFoundError traceback
    tells the reader where the engine looked but not what to do about it.
    """
    path = Path(path)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(
            f"no profile at {path}\n"
            f"  Generate a synthetic one:  python3 scripts/make_sample.py\n"
            f"  Or point at a real one in config.toml / $PERSONAL_PROFILE_DIR"
            f"  (python3 scripts/paths.py shows what resolved)."
        ) from None
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path} is not valid JSON: {exc}") from None


def ensure_output_dir() -> Path:
    """Create and return OUTPUT_DIR. Writers call this; readers must not."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    return OUTPUT_DIR


def describe() -> str:
    """One line per configurable location, for a --where flag or an error."""
    return (f"profile_dir = {PROFILE_DIR}  [{PROFILE_ORIGIN}]\n"
            f"output_dir  = {OUTPUT_DIR}  [{OUTPUT_ORIGIN}]\n"
            f"corpus_dir  = {CORPUS_DIR}  [{CORPUS_ORIGIN}; settings: {CORPUS_SETTINGS}]")


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Resolve where the data lives.")
    ap.add_argument("--profile", action="store_true", help="print profile_dir alone")
    ap.add_argument("--output", action="store_true", help="print output_dir alone")
    ap.add_argument("--corpus", action="store_true", help="print corpus_dir alone")
    ap.add_argument("--strays", action="store_true",
                    help="list empty .db files under the host tree, or this repository without one (never committed, so invisible to git status)")
    a = ap.parse_args()
    # Bare paths, so a shell can do: P=$(python3 scripts/paths.py --profile)
    if a.profile:
        print(PROFILE_DIR)
    elif a.output:
        print(OUTPUT_DIR)
    elif a.corpus:
        print(CORPUS_DIR)
    elif a.strays:
        # A corpus opened createable at a wrong path leaves a 0-byte database
        # that reads as a real one and answers every query with zero rows.
        # `*.db` is gitignored, so only a filesystem sweep finds it.
        host = HOST_DIR or REPO
        strays = sorted(p for p in host.rglob("*.db")
                        if ".git" not in p.parts and p.stat().st_size == 0)
        for p in strays:
            print(f"STRAY (0 bytes): {p}")
        print(f"scanned {host} — {len(strays)} stray database(s)")
        raise SystemExit(1 if strays else 0)
    else:
        print(describe())
