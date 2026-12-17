# Mac Orphan Cleaner

[![Tests](https://github.com/shovon05/OrphanCleaner/actions/workflows/test.yml/badge.svg)](https://github.com/shovon05/OrphanCleaner/actions/workflows/test.yml)
![Python](https://img.shields.io/badge/python-3.9%2B-blue)
![Platform](https://img.shields.io/badge/platform-macOS-lightgrey)
![License](https://img.shields.io/badge/license-MIT-green)

A lightweight, interactive macOS terminal cleaner that finds leftover files from uninstalled apps in `~/Library` and unnecessary Homebrew dependencies/caches — **with an undoable quarantine** and zero external dependencies.

- **One-file Python CLI** — No `pip install`, no background daemons, no `sudo`.
- **1-2-3 Interactive Terminal UI** — Navigate with arrow keys or number keys (`1–6`).
- **Safe by Default** — Scanning never deletes anything. Cleaning moves items to `~/.orphan-cleaner` so you can restore anytime. Space is freed only when you purge.
- **Homebrew Health Check** — Detects unused formula dependencies (`brew autoremove`) and stale caches (`brew cleanup`).
- **Clean Uninstaller** — Removes every installed trace (`~/.local/bin/orphan`, `~/.orphan-cleaner`, and PATH entry) while leaving your dev folder untouched.

---

## Install & Run

```bash
git clone https://github.com/shovon05/OrphanCleaner.git
cd OrphanCleaner
./install.sh
```

Or run directly without installing:

```bash
python3 orphan_cleaner.py
```

---

## Interactive Menu

Run `orphan` (or `python3 orphan_cleaner.py`) with no arguments:

1. **Scan & Clean** — Deep directory-by-directory scan of `~/Library` + Homebrew health check, clear `safe` vs `review` breakdown, total reclaimable space, and one-click or manual quarantine.
2. **Quick Scan (Dry Run)** — Preview what can be cleaned without changing anything.
3. **Homebrew Cleanup** — Inspect and remove unused Homebrew dependencies and stale caches.
4. **Quarantine & Restore** — Restore (undo) a previous clean or permanently delete a session to free disk space.
5. **Whitelist** — Add or remove protected app/folder patterns (e.g. `com.example.*`).
6. **Exit**

### Direct CLI Commands

```bash
orphan scan             # dry-run scan with folder-by-folder breakdown
orphan scan --json      # JSON output for automation
orphan clean            # scan, pick items, and move to quarantine
orphan brew             # check & clean Homebrew unused deps and caches
orphan sessions         # list quarantine sessions
orphan restore [ID]     # undo a quarantine session
orphan purge [ID]       # permanently delete a session to free space
orphan uninstall        # cleanly remove installed files from your Mac
```

---

## How It Decides

1. **Indexes installed software**: scans `/Applications`, `~/Applications`, nested helpers/plug-ins, Spotlight results, code-signing Team IDs and App Groups, Homebrew formulae/casks, running processes, and active startup items.
2. **Inspects `~/Library` folder by folder**: checks `Caches`, `Saved Application State`, `HTTPStorages`, `Logs`, `Application Support`, `Preferences`, `Containers`, `Group Containers`, `Application Scripts`, `WebKit`, and broken `LaunchAgents`.
3. **Protects what matters**: skips macOS system services, developer tools, open files, symlinks, whitelisted names (`~/.orphan-cleaner/whitelist`), and anything modified in the last 14 days (`--min-age`).

| Tier | Meaning |
|---|---|
| `safe` | Rebuildable cache, log, saved state, or broken startup item |
| `review` | Settings or app data folder — verify before removing |

---

## Clean Uninstall

To completely remove the installed command and app state (without touching your source repository):

```bash
./uninstall.sh
# or:
orphan uninstall
```

---

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
