# Security Policy

## Reporting a vulnerability

Report privately through **GitHub's private vulnerability reporting** (Security → Report a vulnerability on this repository). Do not open a public issue.

Expect an acknowledgement within a week.

## What counts as a vulnerability here

This project's job is to read private data and keep it private. The highest-severity class of bug is therefore not remote code execution — it is **any path by which private data reaches a public artifact**:

- A default that writes corpus content somewhere `.gitignore` does not cover.
- A script that embeds corpus-derived values (names, identifiers, chat titles) into a tracked file.
- An error message, log line or gate report that echoes `source_text` or a person's identity keys into output a user would paste into an issue.
- A credential read from, or written to, anywhere inside the repository tree.

Also in scope: SQL injection into the source databases, path traversal in the importers, and anything that makes a writer mutate a profile file it was not asked to touch.

## Design constraints already in place

Treat a regression against any of these as a vulnerability, not a style issue:

- **`*.json` is gitignored at any depth.** A format rule, not a path rule — a path rule is defeated by moving a file one directory down, which has already happened three times in this codebase's history with three different JSON kinds.
- **The corpus lives outside the tree.** `profile/` and the job directory (`python3 scripts/paths.py --output`) are the defaults and both are ignored; `config.toml` points elsewhere and is itself ignored.
- **Credentials live outside the tree.** `$PERSONAL_TG_SECRETS_DIR`, default `~/.config/personal-telegram`. Nothing reads a credential from inside the repository.
- **SQL against the source databases is read-only**, enforced by a `PreToolUse` hook (`.claude/hooks/sqlite3-readonly.sh`).
- **Writers never auto-truncate a quote.** An over-length `source_text` is surfaced, because silently cutting evidence is data loss.

## Out of scope

The private corpus itself, the host project, and anything depending on an attacker already having local filesystem access — at which point the raw exports are readable directly and the engine is not the weak point.
