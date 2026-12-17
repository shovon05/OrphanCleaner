#!/usr/bin/env python3
"""Find and safely remove files left behind by uninstalled macOS apps.

Nothing is deleted by "scan" or "clean". "clean" only MOVES items to a
quarantine folder, so "restore" can put them back. Only "purge" deletes.
"""
import argparse
import curses
from fnmatch import fnmatch
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()

# Folders inside ~/Library to check. True = the app can rebuild this data.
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

APP_FOLDERS = [
    "/Applications", "/System/Applications", "/System/Library/CoreServices",
    str(HOME / "Applications"),
    "/Library/PreferencePanes", "/Library/QuickLook", "/Library/Input Methods",
    "/Library/Screen Savers", "/Library/Audio/Plug-Ins",
    str(HOME / "Library/PreferencePanes"), str(HOME / "Library/QuickLook"),
    str(HOME / "Library/Input Methods"), str(HOME / "Library/Screen Savers"),
    str(HOME / "Library/Audio/Plug-Ins"),
]

BUNDLE_ENDINGS = (".app", ".appex", ".xpc", ".prefPane", ".qlgenerator",
                  ".saver", ".component", ".vst", ".vst3", ".plugin")

# Names that belong to macOS or developer tools. These are never touched.
PROTECTED_NAMES = set("""
apple icloud cloudkit cloudocs clouddocs addressbook accounts audio biome caches
callhistorydb colorsync containers coredata crashreporter diagnosticreports dock
fileprovider finder fonts geoservices homekit keychains knowledge launchservices
mail messages metadata mobilesync music notes passkit photos preferences safari
security siri spotlight syncservices tcc trial webkit byhost
android cargo cocoapods code cursor docker git go gradle homebrew jetbrains maven
node npm pip pnpm python rust ssh swift vscode xcode yarn zsh
""".split())

PROTECTED_PREFIXES = ("com.apple.", "group.com.apple.", "apple.", "org.apple.",
                      "systemgroup.com.apple.", "com.openssh.", "org.python.")

# Shared by unrelated developers, so it does not identify one company.
SHARED_VENDORS = {"com.github", "io.github", "org.apache", "org.gnu", "net.sourceforge"}
COMMON_WORDS = {"app", "helper", "agent", "daemon", "desktop", "client", "shared",
                "group", "data", "cache", "updater", "macos", "launcher", "service"}

REVERSE_DNS = re.compile(r"^[a-z0-9-]+\.[a-z0-9-]+(\.[a-z0-9_-]+)+$")
UUID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
SESSION_ID = re.compile(r"^\d{8}-\d{6}$")


def run(command):
    """Run a command and return its output. Return "" if it cannot run."""
    try:
        result = subprocess.run(command, capture_output=True, timeout=60)
        return (result.stdout + b"\n" + result.stderr).decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def simple(text):
    """'Visual Studio-Code' -> 'visualstudiocode'"""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def read_plist(path):
    try:
        with open(path, "rb") as file:
            data = plistlib.load(file)
        return data if isinstance(data, dict) else {}
    except Exception:  # a broken plist must not stop the scan
        return {}


class Installed:
    """Everything that is currently installed or running."""

    def __init__(self):
        self.ids, self.names, self.vendors, self.teams = set(), set(), set(), set()
        self.app_count = 0

    def add_id(self, bundle_id):
        bundle_id = bundle_id.strip().lower()
        parts = bundle_id.split(".")
        if len(parts) < 2:
            return
        self.ids.add(bundle_id)
        if ".".join(parts[:2]) not in SHARED_VENDORS:
            self.vendors.add(".".join(parts[:2]))
            self.add_name(parts[1])
        self.add_name(parts[-1])

    def add_name(self, name):
        name = simple(name)
        if len(name) >= 3 and name not in COMMON_WORDS:
            self.names.add(name)


def find_bundles(folders):
    """All apps and plug-ins, including the helpers nested inside them."""
    found = set()
    for folder in folders:
        for root, subfolders, _ in os.walk(folder):
            for name in subfolders:
                if name.endswith(BUNDLE_ENDINGS):
                    found.add(os.path.join(root, name))
    # Spotlight also finds apps kept in unusual places.
    query = "kMDItemContentType == 'com.apple.application-bundle'"
    for line in run(["mdfind", query]).splitlines():
        if line.startswith("/") and "/.Trash/" not in line and os.path.isdir(line):
            found.add(line)
    return found


def collect_installed(folders=APP_FOLDERS):
    installed = Installed()
    for bundle in find_bundles(folders):
        info = read_plist(os.path.join(bundle, "Contents", "Info.plist"))
        if bundle.endswith(".app"):
            installed.app_count += 1
        installed.add_id(str(info.get("CFBundleIdentifier", "")))
        installed.add_name(Path(bundle).stem)
        for key in ("CFBundleName", "CFBundleDisplayName", "CFBundleExecutable"):
            installed.add_name(str(info.get(key, "")))
        if bundle.endswith((".app", ".appex")):
            # Team ID and app groups tell us who owns "Group Containers".
            signing = run(["codesign", "-dv", "--entitlements", "-", "--xml", bundle])
            installed.teams.update(t.lower() for t in re.findall(r"TeamIdentifier=(\w{10})", signing))
            for group in re.findall(r"<string>([\w.-]+\.[\w.-]+)</string>", signing):
                installed.add_id(group)

    for kind in ("--formula", "--cask"):
        brew = shutil.which("brew") or "/opt/homebrew/bin/brew"
        for line in run([brew, "list", kind]).splitlines():
            if line and " " not in line:
                installed.add_name(line)
    for line in run(["ps", "-axo", "comm="]).splitlines():
        installed.add_name(os.path.basename(line.strip()))
    # A startup item whose program still exists counts as installed.
    for folder in (HOME / "Library/LaunchAgents", Path("/Library/LaunchAgents"),
                   Path("/Library/LaunchDaemons")):
        for plist in folder.glob("*.plist"):
            if not is_broken_agent(plist):
                installed.add_id(plist.stem)
    return installed


def clean_name(file_name):
    """'group.com.foo.App.plist' -> 'com.foo.app'"""
    name = file_name.lower()
    for ending in (".plist", ".savedstate", ".binarycookies", ".log"):
        if name.endswith(ending):
            name = name[: -len(ending)]
    name = re.sub(r"^[a-z0-9]{10}\.(?=.+\..+)", "", name)
    return name[6:] if name.startswith("group.") else name


def is_protected(file_name):
    name = clean_name(file_name)
    return (file_name.startswith(".") or bool(UUID.match(name))
            or file_name.lower().startswith(PROTECTED_PREFIXES)
            or name.startswith(PROTECTED_PREFIXES)
            or simple(name) in PROTECTED_NAMES)


def is_in_use_by_installed(file_name, installed):
    name = clean_name(file_name)
    team = file_name.lower().split(".")[0]
    if team in installed.teams or file_name.lower() in installed.ids:
        return True
    if REVERSE_DNS.match(name):
        parts = name.split(".")
        if ".".join(parts[:2]) in installed.vendors:
            return True
        if any(name == i or name.startswith(i + ".") or i.startswith(name + ".")
               for i in installed.ids):
            return True
        return any(simple(p) in installed.names for p in parts[1:])
    # Plain folder names: be generous, "Code" or "Adobe" may match loosely.
    short = simple(name)
    if len(short) < 4:
        return True
    return any(short in n or (len(n) >= 4 and n in short) for n in installed.names)


def size_and_time(path):
    """Total size in bytes and the newest modification time inside path."""
    info = os.lstat(path)
    size, newest = 0 if os.path.isdir(path) else info.st_size, info.st_mtime
    for root, folders, files in os.walk(path):
        for name in folders + files:
            try:
                item = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            newest = max(newest, item.st_mtime)
            if name in files:
                size += item.st_size
    return size, newest


def is_broken_agent(plist):
    data = read_plist(plist)
    arguments = data.get("ProgramArguments")
    program = data.get("Program") or (arguments[0] if isinstance(arguments, list) and arguments else "")
    return (isinstance(program, str) and program.startswith("/")
            and not program.startswith("/Volumes/")  # drive may be unplugged
            and not os.path.exists(program))


def open_files():
    return [line[1:] for line in run(["lsof", "-n", "-P", "-F", "n"]).splitlines()
            if line.startswith("n/")]


def is_open(path, opened):
    return any(o == str(path) or o.startswith(str(path) + "/") for o in opened)


def list_folder(folder):
    try:
        return sorted(folder.iterdir())
    except FileNotFoundError:
        return []
    except PermissionError:
        print(f"! Cannot read {folder} (give Terminal 'Full Disk Access')")
        return []


def scan(installed, library, min_age_days=14, keep=()):
    """Return leftovers. 'safe' can be rebuilt, 'review' may hold your data."""
    results, opened = [], open_files()
    oldest_allowed = time.time() - min_age_days * 86400

    def add(path, folder, tier):
        try:
            size, newest = size_and_time(path)
        except OSError:
            return
        results.append({"path": str(path), "folder": folder, "tier": tier,
                        "size": size, "time": newest})

    for folder, rebuildable in SCAN_FOLDERS.items():
        for path in list_folder(library / folder):
            if (path.is_symlink() or is_protected(path.name)
                    or is_in_use_by_installed(path.name, installed) or is_open(path, opened)):
                continue
            known_id = REVERSE_DNS.match(clean_name(path.name))
            add(path, folder, "safe" if rebuildable and known_id else "review")

    for path in list_folder(library / "LaunchAgents"):
        if path.suffix == ".plist" and not is_protected(path.name) and is_broken_agent(path):
            add(path, "LaunchAgents", "safe")

    # Broken startup items are reported whatever their age.
    results = [r for r in results
               if r["folder"] == "LaunchAgents" or r["time"] <= oldest_allowed]
    results = [r for r in results
               if not any(fnmatch(Path(r["path"]).name.lower(), k) for k in keep)]
    return sorted(results, key=lambda r: (r["tier"] != "safe", -r["size"]))


def pretty(size):
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def show(results):
    if not results:
        print("No leftovers found.")
        return
    print(f"\n{'#':>4}  {'TYPE':<7}{'SIZE':>9}  LOCATION")
    for number, item in enumerate(results, 1):
        print(f"{number:>4}  {item['tier']:<7}{pretty(item['size']):>9}  "
              f"{item['folder']}/{Path(item['path']).name}")
    print(f"\nTotal: {pretty(sum(r['size'] for r in results))}")
    print("safe = the app can rebuild it | review = may contain your data, check first")


def read_whitelist(root):
    """Names the user never wants listed, one per line. * is allowed."""
    try:
        lines = (root / "whitelist").read_text().splitlines()
    except OSError:
        return []
    return [l.strip().lower() for l in lines if l.strip() and not l.startswith("#")]


def press(key, cursor, picked, results):
    """Apply one key press. Return the new cursor position."""
    if key in (curses.KEY_UP, ord("k")):
        return (cursor - 1) % len(results)
    if key in (curses.KEY_DOWN, ord("j")):
        return (cursor + 1) % len(results)
    if key == ord(" "):
        picked ^= {cursor}
    if key == ord("a"):
        picked |= {n for n, r in enumerate(results) if r["tier"] == "safe"}
    if key == ord("n"):
        picked.clear()
    return cursor


def draw(screen, title, lines, cursor, footer):
    screen.erase()
    height, width = screen.getmaxyx()
    room = max(height - 4, 1)
    first = max(0, cursor - room + 1)

    def write(row, text, style=0):
        if row < height:
            screen.addnstr(row, 0, text, max(width - 1, 1), style)

    write(0, title, curses.A_BOLD)
    for row, line in enumerate(lines[first:first + room]):
        write(row + 2, line, curses.A_REVERSE if first + row == cursor else 0)
    write(height - 1, footer)


def checklist(screen, results):
    """Space selects, Enter continues, q cancels."""
    curses.curs_set(0)
    cursor, picked = 0, set()
    while True:
        lines = [f" [{'x' if n in picked else ' '}] {r['tier']:<7}{pretty(r['size']):>9}  "
                 f"{r['folder']}/{Path(r['path']).name}" for n, r in enumerate(results)]
        total = sum(results[n]["size"] for n in picked)
        draw(screen, f"Select leftovers: {len(picked)} selected, {pretty(total)}", lines,
             cursor, "arrows move | space select | a all safe | n none | enter ok | q cancel")
        key = screen.getch()
        if key == ord("q"):
            return []
        if key in (10, 13, curses.KEY_ENTER):
            return [results[n] for n in sorted(picked)]
        cursor = press(key, cursor, picked, results)


MENU = [("scan", "Show leftovers (changes nothing)"),
        ("clean", "Select leftovers and quarantine them"),
        ("sessions", "List quarantine sessions"),
        ("restore", "Undo a session"),
        ("purge", "Delete a session forever"),
        ("quit", "Exit")]


def menu(screen):
    curses.curs_set(0)
    cursor = 0
    while True:
        lines = [f"  {name:<10}{about}" for name, about in MENU]
        draw(screen, "Mac Orphan Cleaner", lines, cursor, "arrows move | enter select | q quit")
        key = screen.getch()
        if key == ord("q"):
            return "quit"
        if key in (10, 13, curses.KEY_ENTER):
            return MENU[cursor][0]
        cursor = press(key, cursor, set(), MENU) if key != ord("a") else cursor


def quarantine(items, root):
    """Move items into a new session folder. Every move is logged first."""
    session = root / time.strftime("%Y%m%d-%H%M%S")
    (session / "files").mkdir(parents=True)
    log, opened, moved = [], open_files(), 0
    for item in items:
        source = Path(item["path"])
        if not source.exists() or is_open(source, opened):
            print(f"  skipped (missing or in use): {source}")
            continue
        target = session / "files" / f"{len(log):04d}_{source.name}"
        log.append({"from": str(source), "to": str(target)})
        (session / "manifest.json").write_text(json.dumps(log, indent=2))
        if item["folder"] == "LaunchAgents":
            run(["launchctl", "bootout", f"gui/{os.getuid()}", str(source)])
        try:
            # rename is all-or-nothing; shutil.move could leave a half copy.
            os.rename(source, target)
            moved += 1
        except OSError as error:
            print(f"  could not move {source}: {error.strerror}")
    if moved and any(i["folder"] == "Preferences" for i in items):
        run(["killall", "cfprefsd"])  # make macOS forget cached settings
    return session, moved


def session_path(session_id, root):
    if not SESSION_ID.match(session_id) or not (root / session_id).is_dir():
        sys.exit(f"No such session: {session_id}")
    return root / session_id


def restore(session):
    try:
        log = json.loads((session / "manifest.json").read_text())
    except (OSError, ValueError):
        sys.exit("Manifest is missing or damaged; files are still in quarantine.")
    for record in log:
        source, target = Path(record["to"]), Path(record["from"])
        if not os.path.lexists(source):
            continue
        if os.path.lexists(target):
            print(f"  kept in quarantine, a newer file exists: {target}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(source, target)
        print(f"  restored: {target}")
    run(["killall", "cfprefsd"])
    if not any((session / "files").iterdir()):
        shutil.rmtree(session)


def main():
    parser = argparse.ArgumentParser(description="Safe macOS leftover cleaner")
    parser.add_argument("command", nargs="?",
                        choices=["scan", "clean", "sessions", "restore", "purge"])
    parser.add_argument("session", nargs="?", help="session ID (restore / purge)")
    parser.add_argument("--min-age", type=int, default=14,
                        help="ignore items changed in the last N days (default 14)")
    args = parser.parse_args()
    if sys.platform != "darwin":
        sys.exit("This tool only works on macOS.")
    if os.geteuid() == 0:
        sys.exit("Do not run this with sudo.")
    root = HOME / ".orphan-cleaner"
    command, session_id = args.command, args.session

    if command is None:
        command = curses.wrapper(menu)
        if command == "quit":
            return
        if command in ("restore", "purge"):
            for session in sorted(p for p in root.glob("*") if p.is_dir()):
                print(session.name)
            session_id = input("Session ID: ").strip()

    if command == "sessions":
        for session in sorted(p for p in root.glob("*") if p.is_dir()):
            size = size_and_time(session)[0]
            print(f"{session.name}  {pretty(size)}")
    elif command in ("restore", "purge"):
        session = session_path(session_id or "", root)
        if command == "restore":
            restore(session)
        elif input("Delete forever? Type DELETE: ") == "DELETE":
            shutil.rmtree(session)
            print("Deleted.")
    else:
        print("Scanning, this can take a minute...")
        installed = collect_installed()
        if installed.app_count < 5:
            sys.exit("Could not read the installed apps reliably. Stopping for safety.")
        print(f"Found {installed.app_count} installed apps and helpers.")
        results = scan(installed, HOME / "Library", args.min_age, read_whitelist(root))
        if command != "clean" or not results:
            show(results)
        else:
            chosen = curses.wrapper(checklist, results)
            if not chosen:
                print("Nothing changed.")
                return
            for item in chosen:
                print(f"  {item['path']}")
            if input("Move these to quarantine? [y/N] ").lower() != "y":
                return
            session, moved = quarantine(chosen, root)
            print(f"\nMoved {moved} item(s). Space is freed only after purge.")
            print(f"Undo:   {sys.argv[0]} restore {session.name}")
            print(f"Delete: {sys.argv[0]} purge {session.name}")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")
