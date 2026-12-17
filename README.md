# 🧹 Mac Orphan Cleaner

Find the files that uninstalled apps leave behind in `~/Library`, review them, and remove them **with an undo button**.

![tests](../../actions/workflows/test.yml/badge.svg) ![python](https://img.shields.io/badge/python-3.9%2B-blue) ![license](https://img.shields.io/badge/license-MIT-green)

One file. No dependencies. No `sudo`.

## Quick start

```bash
python3 orphan_cleaner.py            # scan only, changes nothing
python3 orphan_cleaner.py clean      # choose items and move them to quarantine
python3 orphan_cleaner.py sessions   # list quarantined sessions
python3 orphan_cleaner.py restore ID # undo
python3 orphan_cleaner.py purge ID   # delete forever and free the space
```

In `clean`, type `safe` to select all rebuildable items, or numbers such as `1,3,5-8`.

## How it decides

1. Lists what is installed: apps, nested helpers and plug-ins, Spotlight results, signing Team IDs and app groups, Homebrew packages, running processes and working startup items.
2. Lists entries in `~/Library` that match none of those, plus startup items pointing to a missing program.
3. Skips macOS and developer-tool names, open files, symlinks and anything changed in the last 14 days (`--min-age`).

| Type | Meaning |
|---|---|
| `safe` | Cache, log or state with an app identifier, or a broken startup item |
| `review` | Settings, app data or a plain folder name. Check before removing |

## Limits

- Matching is a best-effort guess. No cleaner can prove a file is unused, so read the list first.
- Only your own `~/Library` is scanned, not `/Library` or `/System`.
- Command-line tools installed outside Homebrew may appear under `review`.
- Some folders need **Full Disk Access** for Terminal (System Settings → Privacy & Security).

## Tests

```bash
python3 -m unittest discover tests
```

## License

MIT
