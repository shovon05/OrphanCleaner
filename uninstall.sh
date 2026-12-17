#!/usr/bin/env bash
# Completely removes installed Mac Orphan Cleaner files without touching this source repository.
set -euo pipefail

TARGET_BIN="${HOME}/.local/bin/orphan"
STATE_DIR="${HOME}/.orphan-cleaner"
ZSHRC_FILE="${HOME}/.zshrc"
MARKER_START="# >>> Mac Orphan Cleaner >>>"
MARKER_END="# <<< Mac Orphan Cleaner <<<"

echo "Mac Orphan Cleaner - Clean Uninstaller"
echo "--------------------------------------"
echo "This removes installed files on your system ONLY."
echo "Your development folder ($(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)) will NOT be touched."
echo ""

# Check if quarantine sessions still hold files
if [[ -d "${STATE_DIR}" ]]; then
  session_count=$(find "${STATE_DIR}" -mindepth 1 -maxdepth 1 -type d | wc -l | tr -d ' ')
  if [[ "${session_count}" -gt 0 ]]; then
    echo "Warning: ${STATE_DIR} contains ${session_count} quarantine session(s)."
    echo "  [1] Restore all quarantined files first, then uninstall"
    echo "  [2] Permanently delete ${STATE_DIR} and uninstall"
    echo "  [3] Cancel"
    printf "Choose [1/2/3]: "
    read -r choice
    case "${choice}" in
      1)
        if [[ -x "${TARGET_BIN}" ]]; then
          for dir in "${STATE_DIR}"/*/; do
            [[ -d "${dir}" ]] || continue
            sid="$(basename "${dir}")"
            "${TARGET_BIN}" restore "${sid}" || true
          done
        else
          SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
          for dir in "${STATE_DIR}"/*/; do
            [[ -d "${dir}" ]] || continue
            sid="$(basename "${dir}")"
            python3 "${SCRIPT_DIR}/orphan_cleaner.py" restore "${sid}" || true
          done
        fi
        ;;
      2)
        ;;
      *)
        echo "Uninstall cancelled."
        exit 0
        ;;
    esac
  fi
fi

if [[ -e "${TARGET_BIN}" || -L "${TARGET_BIN}" ]]; then
  rm -f "${TARGET_BIN}"
  echo "Removed binary: ${TARGET_BIN}"
else
  echo "Binary not found (already removed): ${TARGET_BIN}"
fi

if [[ -d "${STATE_DIR}" ]]; then
  rm -rf "${STATE_DIR}"
  echo "Removed state directory: ${STATE_DIR}"
else
  echo "State directory not found (already removed): ${STATE_DIR}"
fi

if [[ -f "${ZSHRC_FILE}" ]] && grep -qF "${MARKER_START}" "${ZSHRC_FILE}"; then
  python3 - "${ZSHRC_FILE}" "${MARKER_START}" "${MARKER_END}" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
start, end = sys.argv[2], sys.argv[3]
lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
out = []
inside = False
for line in lines:
    s = line.strip()
    if s == start:
        inside = True
        continue
    if inside:
        if s == end:
            inside = False
        continue
    out.append(line)
path.write_text("".join(out), encoding="utf-8")
PY
  echo "Removed PATH block from ${ZSHRC_FILE}"
fi

echo ""
echo "Clean uninstall complete. Zero traces left outside your source repo."
