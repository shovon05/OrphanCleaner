# 🧹 Mac Orphan Cleaner

Find the files that uninstalled apps leave behind in `~/Library`, review them, and remove them **with an undo button**.

![tests](../../actions/workflows/test.yml/badge.svg) ![python](https://img.shields.io/badge/python-3.9%2B-blue) ![license](https://img.shields.io/badge/license-MIT-green)

One file. No dependencies. No `sudo`.

## Install

```bash
git clone https://github.com/YOUR_USERNAME/mac-orphan-cleaner.git
cd mac-orphan-cleaner && ./install.sh
```

## Use

```bash
orphan              # interactive menu
orphan scan         # show leftovers, changes nothing
orphan clean        # pick with arrows and space, then quarantine
orphan sessions     # list quarantine sessions
orphan restore ID   # undo
orphan purge ID     # delete forever and free the space
```

Without installing, use `python3 orphan_cleaner.py` in place of `orphan`.

To protect items, add their names to `~/.orphan-cleaner/whitelist`, one per line (`com.example.*` works).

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
