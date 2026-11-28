# Corpus description

Everything that describes a particular corpus — which sources exist, when they start and stop, languages, tuned weights — lives here and is gitignored. Only this file and the `*.example.*` starters are tracked.

| File | Holds | Starter |
|---|---|---|
| `corpus.toml` | settings the scripts read | `corpus.example.toml` |
| `eras.md` | source availability the skills read | `eras.example.md` |

```bash
cp corpus/corpus.example.toml corpus/corpus.toml
cp corpus/eras.example.md corpus/eras.md
```

Set `corpus_dir` in `config.toml`, or `$PERSONAL_CORPUS_DIR`, to keep them elsewhere; `python3 scripts/paths.py --corpus` prints the directory. Missing keys fall back to the starter, and `python3 scripts/paths.py` says which file is in use.

**Nothing here may be copied into a tracked file** — no date, count, range, language or coverage note. `scripts/leakcheck.py` treats this directory as private data.
