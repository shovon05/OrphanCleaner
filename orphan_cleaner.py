#!/usr/bin/env python3
"""Mac Orphan Cleaner - Find and safely remove leftover files from uninstalled apps.

Nothing is deleted by scanning. Cleaning moves items to a quarantine folder
(~/.orphan-cleaner) so you can restore them anytime. Space is freed only when
you purge a quarantine session or run Homebrew cleanup.
"""
import argparse
from contextlib import contextmanager
from fnmatch import fnmatch
import json
import os
import plistlib
import re
import select
import shutil
import subprocess
import sys
import termios
import time
import tty
from pathlib import Path

VERSION = "2.0.0"
HOME = Path.home()
INSTALL_BIN = HOME / ".local/bin/orphan"
ZSHRC_MARKER_START = "# >>> Mac Orphan Cleaner >>>"
ZSHRC_MARKER_END = "# <<< Mac Orphan Cleaner <<<"

# Folders inside ~/Library to inspect.
# True = rebuildable data (caches/logs/saved state); False = may hold user data.
SCAN_FOLDERS = {
    "Caches": True,
    "Saved Application State": True,
    "HTTPStorages": True,
    "Logs": True,
    "Application Support": False,
    "Preferences": False,
    "Containers": False,
    "Group Containers": False,
    "Application Scripts": False,
    "WebKit": False,
}

FOLDER_NOTES = {
    "Caches": "Temporary app cache (safe to rebuild)",
    "Saved Application State": "Window positions and state (safe to rebuild)",
    "HTTPStorages": "Network request cache (safe to rebuild)",
    "Logs": "Diagnostic and crash logs (safe to remove)",
    "Application Support": "App data, databases, or plugins (review first)",
    "Preferences": "App settings (.plist files) (review first)",
    "Containers": "Sandboxed app data (review first)",
    "Group Containers": "Shared app suite data (review first)",
    "Application Scripts": "App automation scripts (review first)",
    "WebKit": "In-app browser data (review first)",
    "LaunchAgents": "Broken startup item pointing to missing app (safe)",
}

APP_FOLDERS = [
    "/Applications",
    "/System/Applications",
    "/System/Library/CoreServices",
    str(HOME / "Applications"),
    "/Library/PreferencePanes",
    "/Library/QuickLook",
    "/Library/Input Methods",
    "/Library/Screen Savers",
    "/Library/Audio/Plug-Ins",
    str(HOME / "Library/PreferencePanes"),
    str(HOME / "Library/QuickLook"),
    str(HOME / "Library/Input Methods"),
    str(HOME / "Library/Screen Savers"),
    str(HOME / "Library/Audio/Plug-Ins"),
]

BUNDLE_ENDINGS = (
    ".app", ".appex", ".xpc", ".prefPane", ".qlgenerator",
    ".saver", ".component", ".vst", ".vst3", ".plugin",
)

# Directories inside a bundle that never hold nested helper bundles.
PRUNE_BUNDLE_DIRS = {
    "Resources", "Frameworks", "Developer", "_CodeSignature",
    "MacOS", "SharedSupport", "Headers", "Modules", "Versions",
}

# Names that belong to macOS or developer tools. Never touched.
PROTECTED_NAMES = set("""
apple icloud cloudkit cloudocs clouddocs addressbook accounts audio biome caches
callhistorydb colorsync containers coredata crashreporter diagnosticreports dock
fileprovider finder fonts geoservices homekit keychains knowledge launchservices
mail messages metadata mobilesync music notes passkit photos preferences safari
security siri spotlight syncservices tcc trial webkit byhost
android cargo cocoapods code cursor docker git go gradle homebrew jetbrains maven
node npm pip pnpm python rust ssh swift vscode xcode yarn zsh
kotlin flutter dart ruby perl php lua zig dotnet aws gcloud terraform
""".split())

PROTECTED_PREFIXES = (
    "com.apple.", "group.com.apple.", "apple.", "org.apple.",
    "systemgroup.com.apple.", "com.openssh.", "org.python.",
)

SHARED_VENDORS = {"com.github", "io.github", "org.apache", "org.gnu", "net.sourceforge"}
COMMON_WORDS = {
    "app", "helper", "agent", "daemon", "desktop", "client", "shared",
    "group", "systemgroup", "data", "cache", "updater", "macos", "launcher",
    "service", "com", "org", "net", "edu", "gov", "dev",
}

REVERSE_DNS = re.compile(r"^[a-z0-9-]+\.[a-z0-9-]+(\.[a-z0-9_-]+)+$")
UUID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
SESSION_ID = re.compile(r"^\d{8}-\d{6}$")
TEAM_PREFIX = re.compile(r"^[a-z0-9]{10}\.(?=.+\..+)")
BREW_SIZE_RE = re.compile(r"\((\d+(?:\.\d+)?)\s*(B|KB|K|MB|M|GB|G)\)\s*$", re.IGNORECASE)

# --- Terminal styling (ANSI) ---
USE_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def style(text, code):
    return f"\033[{code}m{text}\033[0m" if USE_COLOR else text


def bold(text):
    return style(text, "1")


def dim(text):
    return style(text, "2")


def green(text):
    return style(text, "32")


def yellow(text):
    return style(text, "33")


def red(text):
    return style(text, "31")


def cyan(text):
    return style(text, "36")


def clear_screen():
    if sys.stdout.isatty():
        sys.stdout.write("\033[H\033[2J\033[3J")
        sys.stdout.flush()


def term_width():
    return max(min(shutil.get_terminal_size((78, 24)).columns, 96), 54)


def draw_box(title, subtitle=None):
    """Draw a Mole-inspired rounded header box."""
    width = term_width() - 4
    inner = width - 2
    print()
    print("  " + cyan("╭" + "─" * inner + "╮"))
    t_pad = max(inner - len(title) - 2, 0)
    print("  " + cyan("│") + "  " + bold(cyan(title)) + " " * t_pad + cyan("│"))
    if subtitle:
        sub = subtitle[: inner - 2]
        s_pad = max(inner - len(sub) - 2, 0)
        print("  " + cyan("│") + "  " + dim(sub) + " " * s_pad + cyan("│"))
    print("  " + cyan("╰" + "─" * inner + "╯"))


def run(command, timeout=30):
    """Run a command and return its combined output. Return '' on failure."""
    try:
        result = subprocess.run(command, capture_output=True, timeout=timeout)
        return (result.stdout + b"\n" + result.stderr).decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def run_split(command, timeout=30):
    """Run a command and return (returncode, stdout, stderr)."""
    try:
        result = subprocess.run(command, capture_output=True, timeout=timeout)
        return (
            result.returncode,
            result.stdout.decode("utf-8", "replace"),
            result.stderr.decode("utf-8", "replace"),
        )
    except (OSError, subprocess.SubprocessError) as err:
        return 1, "", str(err)


def simple(text):
    """Normalize text for loose name matching: 'Visual Studio-Code' -> 'visualstudiocode'."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def read_plist(path):
    """Safely load a plist dictionary, returning {} if unreadable or invalid."""
    try:
        with open(path, "rb") as file:
            data = plistlib.load(file)
        return data if isinstance(data, dict) else {}
    except (OSError, plistlib.InvalidFileException, ValueError, TypeError):
        return {}


def clean_name(file_name):
    """Strip common extensions, team IDs, and 'group.' prefix."""
    name = file_name.lower()
    for ending in (".plist", ".savedstate", ".binarycookies", ".log"):
        if name.endswith(ending):
            name = name[: -len(ending)]
    name = TEAM_PREFIX.sub("", name)
    return name[6:] if name.startswith("group.") else name


class Installed:
    """Index of all currently installed apps, packages, and active services."""

    def __init__(self):
        self.ids = set()
        self.names = set()
        self.vendors = set()
        self.teams = set()
        self.app_count = 0

    def add_id(self, bundle_id):
        raw = bundle_id.strip().lower()
        if not raw:
            return
        self.ids.add(raw)
        normalized = clean_name(raw)
        parts = normalized.split(".")
        if len(parts) < 2:
            return
        self.ids.add(normalized)
        vendor = ".".join(parts[:2])
        if vendor not in SHARED_VENDORS:
            self.vendors.add(vendor)
            self.add_name(parts[1])
        self.add_name(parts[-1])

    def add_name(self, name):
        name = simple(name)
        if len(name) >= 3 and name not in COMMON_WORDS:
            self.names.add(name)


def find_bundles(folders):
    """Find installed apps and plugins, including nested helpers."""
    found = set()
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        for root, subfolders, _ in os.walk(folder, onerror=lambda _err: None):
            subfolders[:] = [
                d for d in subfolders
                if d not in PRUNE_BUNDLE_DIRS and not d.endswith(".framework")
            ]
            for name in subfolders:
                if name.endswith(BUNDLE_ENDINGS):
                    found.add(os.path.join(root, name))

    query = "kMDItemContentType == 'com.apple.application-bundle'"
    for line in run(["mdfind", query], timeout=20).splitlines():
        if (
            line.startswith("/")
            and "/.Trash/" not in line
            and not line.startswith("/Volumes/")
            and os.path.isdir(line)
        ):
            found.add(line)
    return found


def is_broken_agent(plist):
    """Return True if a LaunchAgent plist points to a missing local executable."""
    data = read_plist(plist)
    arguments = data.get("ProgramArguments")
    program = data.get("Program") or (
        arguments[0] if isinstance(arguments, list) and arguments else ""
    )
    return (
        isinstance(program, str)
        and program.startswith("/")
        and not program.startswith("/Volumes/")
        and not os.path.exists(program)
    )


def find_brew():
    return shutil.which("brew") or (
        "/opt/homebrew/bin/brew" if os.path.exists("/opt/homebrew/bin/brew") else None
    )


def collect_installed(folders=APP_FOLDERS, progress_cb=None):
    """Collect identifiers for all installed apps, tools, and running processes."""
    installed = Installed()

    if progress_cb:
        progress_cb("Scanning installed applications and plugins...")
    for bundle in find_bundles(folders):
        info = read_plist(os.path.join(bundle, "Contents", "Info.plist"))
        if bundle.endswith(".app"):
            installed.app_count += 1
        installed.add_id(str(info.get("CFBundleIdentifier", "")))
        installed.add_name(Path(bundle).stem)
        for key in ("CFBundleName", "CFBundleDisplayName", "CFBundleExecutable"):
            installed.add_name(str(info.get(key, "")))
        if bundle.endswith((".app", ".appex")):
            signing = run(["codesign", "-dv", "--entitlements", "-", "--xml", bundle], timeout=10)
            installed.teams.update(
                t.lower() for t in re.findall(r"TeamIdentifier=(\w{10})", signing)
            )
            for group in re.findall(r"<string>([a-zA-Z0-9-]+(?:\.[a-zA-Z0-9_-]+)+)</string>", signing):
                installed.add_id(group)

    if progress_cb:
        progress_cb("Checking Homebrew packages...")
    brew = find_brew()
    if brew:
        for kind in ("--formula", "--cask"):
            for line in run([brew, "list", kind]).splitlines():
                if line and " " not in line:
                    installed.add_name(line)

    if progress_cb:
        progress_cb("Checking running processes and startup items...")
    for line in run(["ps", "-axo", "comm="]).splitlines():
        installed.add_name(os.path.basename(line.strip()))

    for folder in (
        HOME / "Library/LaunchAgents",
        Path("/Library/LaunchAgents"),
        Path("/Library/LaunchDaemons"),
    ):
        try:
            plists = list(folder.glob("*.plist"))
        except OSError:
            continue
        for plist in plists:
            if not is_broken_agent(plist):
                installed.add_id(plist.stem)

    return installed


def is_protected(file_name):
    """Return True if the item belongs to macOS, system services, or dev tools."""
    name = clean_name(file_name)
    return (
        file_name.startswith(".")
        or bool(UUID.match(name))
        or file_name.lower().startswith(PROTECTED_PREFIXES)
        or name.startswith(PROTECTED_PREFIXES)
        or simple(name) in PROTECTED_NAMES
    )


def is_in_use_by_installed(file_name, installed):
    """Return True if the item matches any installed app, vendor, or team ID."""
    name = clean_name(file_name)
    team = file_name.lower().split(".")[0]
    if team in installed.teams or file_name.lower() in installed.ids or name in installed.ids:
        return True
    if REVERSE_DNS.match(name):
        parts = name.split(".")
        if ".".join(parts[:2]) in installed.vendors:
            return True
        if any(
            name == i or name.startswith(i + ".") or i.startswith(name + ".")
            for i in installed.ids
        ):
            return True
        return any(simple(p) in installed.names for p in parts[1:])
    short = simple(name)
    if len(short) < 4:
        return True
    return any(short in n or (len(n) >= 4 and n in short) for n in installed.names)


def size_and_time(path):
    """Fast O(N) calculation of total size in bytes and newest mtime inside path."""
    info = os.lstat(path)
    if not os.path.isdir(path) or os.path.islink(path):
        return info.st_size, info.st_mtime

    total_size = 0
    newest = info.st_mtime
    stack = [str(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        stat = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.st_mtime > newest:
                        newest = stat.st_mtime
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(entry.path)
                    else:
                        total_size += stat.st_size
        except OSError:
            continue
    return total_size, newest


def open_files():
    """Return paths currently held open by running processes."""
    return [
        line[1:]
        for line in run(["lsof", "-n", "-P", "-F", "n"]).splitlines()
        if line.startswith("n/")
    ]


def is_open(path, opened):
    path_str = str(path)
    prefix = path_str + "/"
    return any(o == path_str or o.startswith(prefix) for o in opened)


def list_folder(folder):
    """List directory entries safely, noting permission issues without crashing."""
    try:
        return sorted(folder.iterdir()), None
    except FileNotFoundError:
        return [], None
    except PermissionError:
        return [], "Permission denied (grant Terminal Full Disk Access if needed)"
    except OSError as err:
        return [], str(err)


def scan(installed, library, min_age_days=14, keep=(), folder_cb=None):
    """Inspect ~/Library directories and return detected orphan items."""
    results = []
    opened = open_files()
    oldest_allowed = time.time() - min_age_days * 86400
    keep_lower = [k.lower() for k in keep]

    def should_keep(name):
        lower = name.lower()
        return any(fnmatch(lower, pattern) for pattern in keep_lower)

    for folder, rebuildable in SCAN_FOLDERS.items():
        entries, err = list_folder(library / folder)
        folder_items = []
        for path in entries:
            if (
                path.is_symlink()
                or is_protected(path.name)
                or is_in_use_by_installed(path.name, installed)
                or is_open(path, opened)
                or should_keep(path.name)
            ):
                continue
            try:
                size, newest = size_and_time(path)
            except OSError:
                continue
            if newest > oldest_allowed:
                continue
            known_id = bool(REVERSE_DNS.match(clean_name(path.name)))
            tier = "safe" if rebuildable and known_id else "review"
            item = {
                "path": str(path),
                "name": path.name,
                "folder": folder,
                "tier": tier,
                "size": size,
                "time": newest,
                "reason": FOLDER_NOTES.get(folder, ""),
            }
            folder_items.append(item)
            results.append(item)
        if folder_cb:
            folder_cb(folder, len(entries), folder_items, err)

    la_entries, la_err = list_folder(library / "LaunchAgents")
    la_items = []
    for path in la_entries:
        if (
            path.suffix == ".plist"
            and not path.is_symlink()
            and not is_protected(path.name)
            and not should_keep(path.name)
            and is_broken_agent(path)
        ):
            try:
                size, newest = size_and_time(path)
            except OSError:
                continue
            item = {
                "path": str(path),
                "name": path.name,
                "folder": "LaunchAgents",
                "tier": "safe",
                "size": size,
                "time": newest,
                "reason": FOLDER_NOTES["LaunchAgents"],
            }
            la_items.append(item)
            results.append(item)
    if folder_cb:
        folder_cb("LaunchAgents", len(la_entries), la_items, la_err)

    return sorted(results, key=lambda r: (r["tier"] != "safe", -r["size"]))


def _parse_brew_size(text):
    """Parse Homebrew size strings like '(12.3MB)' or '(0B)' into bytes."""
    match = BREW_SIZE_RE.search(text)
    if not match:
        return 0
    num = float(match.group(1))
    unit = match.group(2).upper()
    multipliers = {
        "B": 1,
        "K": 1024,
        "KB": 1024,
        "M": 1024 ** 2,
        "MB": 1024 ** 2,
        "G": 1024 ** 3,
        "GB": 1024 ** 3,
    }
    return int(num * multipliers.get(unit, 1))


def inspect_homebrew():
    """Inspect Homebrew for unused formula dependencies and stale caches (dry-run)."""
    brew = find_brew()
    if not brew:
        return {"available": False, "autoremove": [], "cleanup_items": [], "cleanup_bytes": 0}

    unused = []
    rc, out, _ = run_split([brew, "autoremove", "--dry-run"], timeout=30)
    if rc == 0:
        for line in out.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("==>") or " " in stripped:
                continue
            unused.append(stripped)

    cleanup_items = []
    cleanup_bytes = 0
    rc2, out2, _ = run_split([brew, "cleanup", "--dry-run", "-s"], timeout=30)
    if rc2 == 0:
        for line in out2.splitlines():
            stripped = line.strip()
            if stripped.startswith("Would remove:"):
                raw = stripped[len("Would remove:"):].strip()
                item_bytes = _parse_brew_size(raw)
                path_part = BREW_SIZE_RE.sub("", raw).strip()
                if item_bytes == 0 and os.path.lexists(path_part):
                    try:
                        item_bytes, _ = size_and_time(path_part)
                    except OSError:
                        item_bytes = 0
                cleanup_items.append({"path": path_part, "size": item_bytes})
                cleanup_bytes += item_bytes

    return {
        "available": True,
        "brew": brew,
        "autoremove": unused,
        "cleanup_items": cleanup_items,
        "cleanup_bytes": cleanup_bytes,
    }


def clean_homebrew(info, remove_deps=True, clean_cache=True):
    """Run safe Homebrew cleanup commands requested by the user."""
    brew = info.get("brew") or find_brew()
    if not brew:
        return False
    ok = True
    if remove_deps and info.get("autoremove"):
        rc, out, err = run_split([brew, "autoremove"], timeout=120)
        if rc == 0:
            print(green("  Removed unused Homebrew dependencies."))
        else:
            print(yellow(f"  Homebrew autoremove warning: {err or out}"))
            ok = False
    if clean_cache and info.get("cleanup_items"):
        rc, out, err = run_split([brew, "cleanup", "-s"], timeout=120)
        if rc == 0:
            print(green(f"  Cleaned Homebrew cache (freed ~{pretty(info['cleanup_bytes'])})."))
        else:
            print(yellow(f"  Homebrew cleanup warning: {err or out}"))
            ok = False
    return ok


def pretty(size):
    """Format byte count into human-readable units."""
    val = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            return f"{val:.0f} {unit}" if unit in ("B", "KB") else f"{val:.1f} {unit}"
        val /= 1024
    return f"{val:.1f} TB"


def read_whitelist(root):
    """Load user-protected patterns from ~/.orphan-cleaner/whitelist."""
    try:
        lines = (root / "whitelist").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [line.strip().lower() for line in lines if line.strip() and not line.startswith("#")]


def write_whitelist(root, patterns):
    root.mkdir(parents=True, exist_ok=True)
    header = "# Protected app or folder names (one per line, * wildcards allowed)\n"
    body = "\n".join(patterns) + ("\n" if patterns else "")
    (root / "whitelist").write_text(header + body, encoding="utf-8")


def _move_to_quarantine(source, target):
    """Move source to target atomically, falling back across filesystems if needed."""
    try:
        os.rename(source, target)
    except OSError as err:
        if err.errno != 18:
            raise
        if os.path.isdir(source) and not os.path.islink(source):
            shutil.copytree(source, target, symlinks=True)
            shutil.rmtree(source)
        else:
            shutil.copy2(source, target, follow_symlinks=False)
            os.unlink(source)


def quarantine(items, root):
    """Move selected items into a new timestamped quarantine session."""
    session = root / time.strftime("%Y%m%d-%H%M%S")
    (session / "files").mkdir(parents=True, exist_ok=True)
    log = []
    opened = open_files()
    moved = 0
    moved_bytes = 0
    touched_prefs = False

    for item in items:
        source = Path(item["path"])
        if not os.path.lexists(source) or is_open(source, opened):
            print(f"  {yellow('Skipped')} (missing or currently in use): {source}")
            continue
        target = session / "files" / f"{len(log):04d}_{source.name}"
        if item["folder"] == "LaunchAgents":
            run(["launchctl", "bootout", f"gui/{os.getuid()}", str(source)])
        try:
            _move_to_quarantine(source, target)
        except OSError as error:
            print(f"  {red('Could not move')} {source}: {error.strerror or error}")
            continue

        log.append({
            "from": str(source),
            "to": str(target),
            "folder": item.get("folder", ""),
            "size": item.get("size", 0),
        })
        (session / "manifest.json").write_text(json.dumps(log, indent=2), encoding="utf-8")
        moved += 1
        moved_bytes += item.get("size", 0)
        if item.get("folder") == "Preferences":
            touched_prefs = True

    if moved == 0:
        shutil.rmtree(session, ignore_errors=True)
        return None, 0, 0

    if touched_prefs:
        run(["killall", "cfprefsd"])
    return session, moved, moved_bytes


def list_sessions(root):
    """Return valid quarantine sessions sorted newest first."""
    if not root.is_dir():
        return []
    sessions = []
    for path in sorted(root.iterdir(), reverse=True):
        if path.is_dir() and SESSION_ID.match(path.name):
            size, _ = size_and_time(path)
            manifest_path = path / "manifest.json"
            count = 0
            if manifest_path.is_file():
                try:
                    count = len(json.loads(manifest_path.read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    pass
            sessions.append({"id": path.name, "path": path, "size": size, "count": count})
    return sessions


def session_path(session_id, root):
    if not SESSION_ID.match(session_id) or not (root / session_id).is_dir():
        sys.exit(f"No such session: {session_id}")
    return root / session_id


def restore(session):
    """Restore quarantined items back to their original paths."""
    try:
        log = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sys.exit("Manifest is missing or damaged; files are still in quarantine.")

    restored = 0
    touched_prefs = False
    for record in log:
        source, target = Path(record["to"]), Path(record["from"])
        if not os.path.lexists(source):
            continue
        if os.path.lexists(target):
            print(f"  {yellow('Kept in quarantine')} (a newer file exists): {target}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            _move_to_quarantine(source, target)
            print(f"  {green('Restored')}: {target}")
            restored += 1
            if record.get("folder") == "Preferences":
                touched_prefs = True
        except OSError as err:
            print(f"  {red('Failed to restore')} {target}: {err}")

    if touched_prefs:
        run(["killall", "cfprefsd"])
    files_dir = session / "files"
    if files_dir.is_dir() and not any(files_dir.iterdir()):
        shutil.rmtree(session, ignore_errors=True)
    return restored


def remove_zshrc_block(zshrc_path=None):
    """Remove only the marker-wrapped Mac Orphan Cleaner block from ~/.zshrc."""
    zshrc = zshrc_path or (HOME / ".zshrc")
    if not zshrc.is_file():
        return False
    lines = zshrc.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    new_lines = []
    inside = False
    removed = False
    for line in lines:
        stripped = line.strip()
        if stripped == ZSHRC_MARKER_START:
            inside = True
            removed = True
            continue
        if inside:
            if stripped == ZSHRC_MARKER_END:
                inside = False
            continue
        new_lines.append(line)
    if removed:
        zshrc.write_text("".join(new_lines), encoding="utf-8")
    return removed


def self_uninstall(root):
    """Cleanly remove installed binary, state folder, and zshrc PATH block without touching source repo."""
    draw_box("Uninstall Mac Orphan Cleaner", "Removes installed files only; keeps your dev repo untouched")
    print("\n  This will check and remove:")
    print(f"    - Command binary : {INSTALL_BIN}")
    print(f"    - App data/state : {root}")
    print(f"    - PATH entry     : {HOME / '.zshrc'} (only if added by install.sh)\n")

    sessions = list_sessions(root)
    if sessions:
        total_q = sum(s["size"] for s in sessions)
        print(yellow(f"  Note: You have {len(sessions)} quarantine session(s) ({pretty(total_q)})."))
        print("  [1] Restore all quarantined files first, then uninstall")
        print("  [2] Delete quarantined files permanently and uninstall")
        print("  [3] Cancel")
        mode = input("\n  Choose [1/2/3]: ").strip()
        if mode == "1":
            for s in sessions:
                restore(s["path"])
        elif mode != "2":
            print(dim("\n  Uninstall cancelled.\n"))
            return
    else:
        if input("  Proceed with full uninstall? [y/N] ").strip().lower() != "y":
            print(dim("\n  Uninstall cancelled.\n"))
            return

    if INSTALL_BIN.exists() or INSTALL_BIN.is_symlink():
        INSTALL_BIN.unlink()
        print(green(f"  Removed: {INSTALL_BIN}"))
    if root.exists():
        shutil.rmtree(root)
        print(green(f"  Removed: {root}"))
    if remove_zshrc_block():
        print(green(f"  Cleaned PATH entry from {HOME / '.zshrc'}"))
    print(green("\n  Mac Orphan Cleaner has been cleanly uninstalled."))
    print(dim("  Your source code repository was NOT modified.\n"))


# --- Interactive Terminal UI (Mole-inspired, zero external deps) ---

@contextmanager
def _cbreak_terminal():
    """Keep terminal in cbreak mode across menu redraws so arrow keys never stall."""
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        yield fd
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _read_key(fd=None):
    """Read a single keypress via unbuffered os.read (fixes TextIOWrapper + select bug)."""
    if fd is None:
        with _cbreak_terminal() as active_fd:
            return _read_key(active_fd)
    b = os.read(fd, 1)
    if not b:
        return "ESC"
    if b == b"\x1b":
        ready, _, _ = select.select([fd], [], [], 0.05)
        if not ready:
            return "ESC"
        seq = os.read(fd, 1)
        if seq in (b"[", b"O"):
            buf = b""
            while select.select([fd], [], [], 0.05)[0]:
                nxt = os.read(fd, 1)
                buf += nxt
                if nxt.isalpha() or nxt == b"~":
                    break
            if buf.endswith(b"A"):
                return "UP"
            if buf.endswith(b"B"):
                return "DOWN"
            if buf.endswith(b"C"):
                return "RIGHT"
            if buf.endswith(b"D"):
                return "LEFT"
        return "OTHER"
    if b in (b"\r", b"\n"):
        return "ENTER"
    if b == b"\x03":
        raise KeyboardInterrupt
    return b.decode("utf-8", "replace")


def pick_option(title, options, subtitle=None):
    """Simple 1-2-3 menu with arrow keys OR number keys."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print(f"\n{bold(title)}")
        for idx, (label, desc) in enumerate(options, 1):
            print(f"  {idx}. {label} - {desc}")
        raw = input("Choose number: ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return int(raw) - 1
        return len(options) - 1

    cursor = 0
    with _cbreak_terminal() as fd:
        while True:
            clear_screen()
            draw_box(title, subtitle)
            print()

            for idx, (label, desc) in enumerate(options):
                num = f"{idx + 1}."
                if idx == cursor:
                    print(f"  {green('➜')} {bold(green(f'{num} {label}'))}")
                    print(f"      {dim(desc)}")
                else:
                    print(f"    {dim(num)} {label}")
                    print(f"      {dim(desc)}")

            print(dim("\n  ↑/↓ (or j/k) move  •  1-9 quick jump  •  Enter select  •  q quit"))
            key = _read_key(fd)
            if key in ("UP", "k", "K"):
                cursor = (cursor - 1) % len(options)
            elif key in ("DOWN", "j", "J"):
                cursor = (cursor + 1) % len(options)
            elif key == "ENTER":
                return cursor
            elif key in ("q", "Q", "ESC"):
                return len(options) - 1
            elif key.isdigit() and 1 <= int(key) <= len(options):
                return int(key) - 1


def pick_items_interactive(results):
    """Interactive checklist to select which orphan items to quarantine."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return [r for r in results if r["tier"] == "safe"]

    picked = {i for i, r in enumerate(results) if r["tier"] == "safe"}
    cursor = 0
    page_size = max(shutil.get_terminal_size((80, 24)).lines - 13, 8)
    max_label = max(term_width() - 28, 24)

    with _cbreak_terminal() as fd:
        while True:
            clear_screen()
            selected_size = sum(results[i]["size"] for i in picked)
            draw_box(
                "Select Leftovers to Quarantine",
                f"Selected {len(picked)}/{len(results)} items  |  Reclaimable: {pretty(selected_size)}",
            )
            print()

            start = max(0, cursor - page_size + 1)
            end = min(len(results), start + page_size)
            for i in range(start, end):
                r = results[i]
                mark = green("[✓]") if i in picked else dim("[ ]")
                tier_tag = green("SAFE  ") if r["tier"] == "safe" else yellow("REVIEW")
                size_str = f"{pretty(r['size']):>8}"
                label = f"{r['folder']}/{r['name']}"
                if len(label) > max_label:
                    label = label[: max_label - 3] + "..."
                line = f" {mark} {tier_tag} {size_str}  {label}"
                if i == cursor:
                    print(" " + bold(cyan("➜")) + line)
                else:
                    print("  " + line)

            if len(results) > page_size:
                print(dim(f"\n  Showing {start + 1}-{end} of {len(results)}"))
            print(dim("\n  " + "─" * (term_width() - 6)))
            print(dim("  ↑/↓ (or j/k) move  •  Space toggle  •  a all safe  •  n none  •  Enter confirm  •  q cancel"))

            key = _read_key(fd)
            if key in ("UP", "k", "K"):
                cursor = (cursor - 1) % len(results)
            elif key in ("DOWN", "j", "J"):
                cursor = (cursor + 1) % len(results)
            elif key == " ":
                picked ^= {cursor}
            elif key in ("a", "A"):
                picked |= {i for i, r in enumerate(results) if r["tier"] == "safe"}
            elif key in ("n", "N"):
                picked.clear()
            elif key == "ENTER":
                return [results[i] for i in sorted(picked)]
            elif key in ("q", "Q", "ESC"):
                return []


def print_scan_report(results, brew_info=None):
    """Display a Mole-style summary of detected orphans, Homebrew items, and space."""
    line_w = term_width() - 6
    if not results:
        print(green("\n  ✓ Your ~/Library looks clean! No leftover app files found."))
    else:
        safe_items = [r for r in results if r["tier"] == "safe"]
        review_items = [r for r in results if r["tier"] == "review"]
        safe_size = sum(r["size"] for r in safe_items)
        review_size = sum(r["size"] for r in review_items)
        total_size = safe_size + review_size

        print("\n  " + bold("App Leftovers Summary"))
        print("  " + dim("─" * line_w))
        print(f"  {green('[SAFE]  ')} {len(safe_items):>3} items  •  {bold(green(pretty(safe_size)))}")
        print(f"           {dim('Rebuildable caches, logs, saved states, or broken startup items')}")
        print(f"  {yellow('[REVIEW]')} {len(review_items):>3} items  •  {bold(yellow(pretty(review_size)))}")
        print(f"           {dim('App settings or data folders; verify you no longer need them')}")
        print("  " + dim("─" * line_w))
        print(f"  {bold('Total Reclaimable (Library)')}: {len(results)} items  •  {bold(cyan(pretty(total_size)))}\n")

        print(f"  {'#':>3}  {'TIER':<7} {'SIZE':>9}  {'LOCATION'}")
        print("  " + dim("─" * line_w))
        for idx, item in enumerate(results, 1):
            tier_str = green("safe  ") if item["tier"] == "safe" else yellow("review")
            print(f"  {idx:>3}  {tier_str}  {pretty(item['size']):>9}  {item['folder']}/{item['name']}")

    if brew_info and brew_info.get("available"):
        unused = brew_info.get("autoremove", [])
        c_items = brew_info.get("cleanup_items", [])
        c_bytes = brew_info.get("cleanup_bytes", 0)
        print("\n  " + bold("Homebrew Health Check"))
        print("  " + dim("─" * line_w))
        if not unused and not c_items:
            print(f"  {green('✓')} Homebrew has no unused dependencies or stale caches.")
        else:
            if unused:
                print(f"  {cyan('[BREW]')} {len(unused)} unused formula dependency(ies): {', '.join(unused)}")
            if c_items:
                print(f"  {cyan('[BREW]')} {len(c_items)} stale cache/download file(s) ({bold(cyan(pretty(c_bytes)))})")
    print()


def run_deep_scan(min_age, root, include_brew=True):
    """Perform a transparent, directory-by-directory scan of ~/Library & Homebrew."""
    draw_box("Deep System Inspection", f"Scanning ~/Library (ignoring files touched in last {min_age} days)")
    print(bold(cyan("\n  Step 1/3  Discovering installed apps & tools...\n")))

    def on_progress(msg):
        print(f"    {dim('•')} {dim(msg)}")

    installed = collect_installed(progress_cb=on_progress)
    if installed.app_count < 5:
        sys.exit("Could not read installed apps reliably. Stopping for safety.")

    print(f"    {green('✓')} Indexed {bold(str(installed.app_count))} installed apps & helpers.\n")
    print(bold(cyan("  Step 2/3  Inspecting ~/Library directories...\n")))

    def on_folder(folder, checked_count, items, err):
        if err:
            print(f"    {yellow('!')} {folder:<24} {yellow(err)}")
            return
        if not items:
            print(f"    {dim('✓')} {folder:<24} {dim(f'{checked_count} checked — clean')}")
        else:
            fsize = sum(i["size"] for i in items)
            safe_n = sum(1 for i in items if i["tier"] == "safe")
            rev_n = len(items) - safe_n
            parts = []
            if safe_n:
                parts.append(green(f"{safe_n} safe"))
            if rev_n:
                parts.append(yellow(f"{rev_n} review"))
            detail = ", ".join(parts)
            print(f"    {cyan('➜')} {folder:<24} {checked_count} checked → {detail} ({bold(pretty(fsize))})")

    results = scan(installed, HOME / "Library", min_age, read_whitelist(root), folder_cb=on_folder)

    brew_info = None
    if include_brew:
        print(bold(cyan("\n  Step 3/3  Checking Homebrew for unused dependencies & caches...\n")))
        brew_info = inspect_homebrew()
        if not brew_info.get("available"):
            print(f"    {dim('-')} Homebrew not found, skipped.")
        elif not brew_info["autoremove"] and not brew_info["cleanup_items"]:
            print(f"    {green('✓')} Homebrew looks clean.")
        else:
            print(
                f"    {cyan('➜')} Found {len(brew_info['autoremove'])} unused dep(s), "
                f"{len(brew_info['cleanup_items'])} stale cache(s) ({pretty(brew_info['cleanup_bytes'])})"
            )

    return results, brew_info


def manage_quarantine_interactive(root):
    """Interactive quarantine session manager: view, restore, or purge."""
    while True:
        sessions = list_sessions(root)
        if not sessions:
            print(yellow("\n  No quarantine sessions found.\n"))
            input("  Press Enter to go back...")
            return

        opts = [
            (f"{s['id']} ({s['count']} items, {pretty(s['size'])})", "Select to restore or permanently delete")
            for s in sessions
        ]
        opts.append(("Back to Main Menu", "Return"))
        choice = pick_option("Quarantine Sessions", opts, "Restore files or purge to free disk space")
        if choice == len(opts) - 1:
            return

        selected = sessions[choice]
        action = pick_option(
            f"Session {selected['id']}",
            [
                ("Restore (Undo)", f"Put {selected['count']} items back to their original folders"),
                ("Purge Forever", f"Permanently delete and free {pretty(selected['size'])}"),
                ("Back", "Return to session list"),
            ],
        )
        if action == 0:
            print()
            restored = restore(selected["path"])
            print(green(f"\n  Restored {restored} item(s).\n"))
            input("  Press Enter to continue...")
        elif action == 1:
            confirm = input(f"\n  Permanently delete {pretty(selected['size'])}? Type DELETE to confirm: ").strip()
            if confirm == "DELETE":
                shutil.rmtree(selected["path"])
                print(green(f"  Deleted. Freed {pretty(selected['size'])}!\n"))
            else:
                print(dim("  Cancelled.\n"))
            input("  Press Enter to continue...")


def manage_whitelist_interactive(root):
    """Interactive whitelist viewer/editor."""
    while True:
        clear_screen()
        draw_box("Protected Whitelist", "Matching names are always skipped during scans")
        patterns = read_whitelist(root)
        print()
        if not patterns:
            print(dim("  (empty) No custom patterns added yet."))
        else:
            for idx, p in enumerate(patterns, 1):
                print(f"  {idx}. {p}")
        print("\n  [1] Add pattern (e.g. com.example.*)")
        print("  [2] Remove pattern")
        print("  [3] Back to Main Menu")
        choice = input("\n  Choose: ").strip()
        if choice == "1":
            pat = input("  Pattern to protect: ").strip().lower()
            if pat and pat not in patterns:
                patterns.append(pat)
                write_whitelist(root, patterns)
                print(green(f"  Added '{pat}' to whitelist."))
        elif choice == "2" and patterns:
            num = input("  Number to remove: ").strip()
            if num.isdigit() and 1 <= int(num) <= len(patterns):
                removed = patterns.pop(int(num) - 1)
                write_whitelist(root, patterns)
                print(yellow(f"  Removed '{removed}'."))
        elif choice == "3" or choice == "":
            return


def handle_homebrew_interactive():
    """Dedicated interactive Homebrew cleanup flow."""
    clear_screen()
    draw_box("Homebrew Cleanup", "Check unused dependencies & stale caches safely")
    print(dim("\n  Inspecting Homebrew (dry-run)..."))
    info = inspect_homebrew()
    if not info.get("available"):
        print(yellow("\n  Homebrew is not installed on this Mac.\n"))
        input("  Press Enter to go back...")
        return

    unused = info["autoremove"]
    c_items = info["cleanup_items"]
    c_bytes = info["cleanup_bytes"]

    if not unused and not c_items:
        print(green("\n  ✓ Homebrew is completely clean! No unused dependencies or stale caches.\n"))
        input("  Press Enter to go back...")
        return

    print()
    if unused:
        print(f"  {cyan('Unused dependencies')} ({len(unused)}): {', '.join(unused)}")
    if c_items:
        print(f"  {cyan('Stale downloads/caches')} ({len(c_items)}): ~{bold(green(pretty(c_bytes)))}")

    if input("\n  Clean these Homebrew items now? [y/N] ").strip().lower() == "y":
        print()
        clean_homebrew(info, remove_deps=bool(unused), clean_cache=bool(c_items))
    else:
        print(dim("\n  Cancelled."))
    input("\n  Press Enter to return to menu...")


def interactive_flow(root, min_age):
    """Main Mole-style interactive 1-2-3 workflow."""
    while True:
        choice = pick_option(
            f"Mac Orphan Cleaner v{VERSION}",
            [
                ("Scan & Clean", "Inspect ~/Library & Homebrew, review items, and clean safely"),
                ("Quick Scan (Dry Run)", "Preview reclaimable space without changing anything"),
                ("Homebrew Cleanup", "Find & clean unused Homebrew dependencies and stale caches"),
                ("Quarantine & Restore", "Undo a previous clean or purge forever to free space"),
                ("Whitelist", "Protect specific apps or folder names from future scans"),
                ("Exit", "Quit Mac Orphan Cleaner"),
            ],
            "Safe macOS leftover cleaner with undoable quarantine",
        )

        if choice == 5:
            print(dim("\n  Goodbye!\n"))
            return
        if choice == 2:
            handle_homebrew_interactive()
            continue
        if choice == 3:
            manage_quarantine_interactive(root)
            continue
        if choice == 4:
            manage_whitelist_interactive(root)
            continue

        clear_screen()
        results, brew_info = run_deep_scan(min_age, root, include_brew=True)
        print_scan_report(results, brew_info)

        has_brew_work = bool(
            brew_info
            and brew_info.get("available")
            and (brew_info.get("autoremove") or brew_info.get("cleanup_items"))
        )

        if choice == 1 or (not results and not has_brew_work):
            input("  Press Enter to return to menu...")
            continue

        if results:
            safe_items = [r for r in results if r["tier"] == "safe"]
            safe_size = sum(r["size"] for r in safe_items)

            action = pick_option(
                "What would you like to clean?",
                [
                    (
                        f"Quarantine all SAFE items ({len(safe_items)} items, {pretty(safe_size)})",
                        "Recommended: only rebuildable caches, logs, and broken startup items",
                    ),
                    ("Select items manually", "Choose specific safe or review items with Space"),
                    ("Back to Main Menu", "Cancel without changing anything"),
                ],
            )

            if action != 2:
                chosen = safe_items if action == 0 else pick_items_interactive(results)
                if chosen:
                    total_chosen_size = sum(i["size"] for i in chosen)
                    print(bold(f"\n  Ready to move {len(chosen)} item(s) ({pretty(total_chosen_size)}) to quarantine:"))
                    for item in chosen[:15]:
                        print(f"    - {item['folder']}/{item['name']} ({pretty(item['size'])})")
                    if len(chosen) > 15:
                        print(dim(f"    ... and {len(chosen) - 15} more"))

                    if input("\n  Proceed to quarantine? [y/N] ").strip().lower() == "y":
                        session, moved, moved_bytes = quarantine(chosen, root)
                        if session:
                            print(green(f"\n  ✓ Quarantined {moved} item(s) ({pretty(moved_bytes)})."))
                            print(dim(f"  Session ID: {session.name}"))
                            print("\n  [1] Keep in quarantine for now (undoable anytime)")
                            print(f"  [2] Purge permanently now (frees {pretty(moved_bytes)} immediately)")
                            post = input("\n  Choose [1/2] (default 1): ").strip()
                            if post == "2":
                                if input("  Type DELETE to permanently remove: ").strip() == "DELETE":
                                    shutil.rmtree(session)
                                    print(green(f"  ✓ Purged! Freed {pretty(moved_bytes)}."))
                                else:
                                    print(dim("  Kept in quarantine."))
                else:
                    print(dim("\n  Nothing selected."))

        if has_brew_work:
            if input("\n  Also clean detected Homebrew items? [y/N] ").strip().lower() == "y":
                clean_homebrew(
                    brew_info,
                    remove_deps=bool(brew_info.get("autoremove")),
                    clean_cache=bool(brew_info.get("cleanup_items")),
                )

        input("\n  Press Enter to return to menu...")


def main():
    parser = argparse.ArgumentParser(description="Safe macOS leftover & Homebrew cleaner")
    parser.add_argument(
        "command",
        nargs="?",
        choices=["scan", "clean", "brew", "sessions", "restore", "purge", "uninstall"],
        help="Run a direct command (omit for interactive menu)",
    )
    parser.add_argument("session", nargs="?", help="Session ID for restore / purge")
    parser.add_argument(
        "--min-age",
        type=int,
        default=14,
        help="Ignore items modified in the last N days (default: 14)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output scan results as JSON (for 'scan' command)",
    )
    args = parser.parse_args()

    if sys.platform != "darwin":
        sys.exit("This tool only works on macOS.")
    if os.geteuid() == 0:
        sys.exit("Do not run this with sudo.")

    root = HOME / ".orphan-cleaner"

    if args.command is None:
        interactive_flow(root, args.min_age)
        return

    if args.command == "uninstall":
        self_uninstall(root)
        return

    if args.command == "brew":
        handle_homebrew_interactive()
        return

    if args.command == "sessions":
        sessions = list_sessions(root)
        if not sessions:
            print("No quarantine sessions.")
            return
        for s in sessions:
            print(f"{s['id']}  {s['count']} items  {pretty(s['size'])}")
        return

    if args.command in ("restore", "purge"):
        session_id = args.session
        if not session_id:
            sessions = list_sessions(root)
            if not sessions:
                sys.exit("No quarantine sessions found.")
            for s in sessions:
                print(f"  {s['id']}  ({s['count']} items, {pretty(s['size'])})")
            session_id = input("Session ID: ").strip()
        session = session_path(session_id, root)
        if args.command == "restore":
            restore(session)
        elif input("Delete forever? Type DELETE: ").strip() == "DELETE":
            shutil.rmtree(session)
            print("Deleted.")
        return

    if args.json and args.command == "scan":
        installed = collect_installed()
        if installed.app_count < 5:
            sys.exit("Could not read installed apps reliably. Stopping for safety.")
        results = scan(installed, HOME / "Library", args.min_age, read_whitelist(root))
        brew_info = inspect_homebrew()
        print(json.dumps({"library": results, "homebrew": brew_info}, indent=2))
        return

    results, brew_info = run_deep_scan(args.min_age, root, include_brew=True)
    print_scan_report(results, brew_info)

    if args.command == "clean" and results:
        chosen = pick_items_interactive(results)
        if not chosen:
            print("Nothing changed.")
            return
        for item in chosen:
            print(f"  {item['path']}")
        if input("Move these to quarantine? [y/N] ").strip().lower() != "y":
            return
        session, moved, moved_bytes = quarantine(chosen, root)
        if session:
            print(f"\nMoved {moved} item(s) ({pretty(moved_bytes)}). Space is freed only after purge.")
            print(f"Undo:   {sys.argv[0]} restore {session.name}")
            print(f"Delete: {sys.argv[0]} purge {session.name}")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")
