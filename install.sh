#!/usr/bin/env bash
# Installs the "orphan" command for the current user. No sudo needed.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${HOME}/.local/bin"
TARGET_BIN="${TARGET_DIR}/orphan"
ZSHRC_FILE="${HOME}/.zshrc"
MARKER_START="# >>> Mac Orphan Cleaner >>>"
MARKER_END="# <<< Mac Orphan Cleaner <<<"

mkdir -p "${TARGET_DIR}"
cp "${SCRIPT_DIR}/orphan_cleaner.py" "${TARGET_BIN}"
chmod +x "${TARGET_BIN}"

echo "Installed: ${TARGET_BIN}"

case ":${PATH}:" in
  *":${TARGET_DIR}:"*)
    echo "Ready! Run 'orphan' anywhere in your terminal."
    ;;
  *)
    if [[ -f "${ZSHRC_FILE}" ]] && grep -qF "${MARKER_START}" "${ZSHRC_FILE}"; then
      echo "PATH entry already exists in ${ZSHRC_FILE}. Open a new terminal and run 'orphan'."
    else
      {
        echo ""
        echo "${MARKER_START}"
        echo 'export PATH="$HOME/.local/bin:$PATH"'
        echo "${MARKER_END}"
      } >> "${ZSHRC_FILE}"
      echo "Added ${TARGET_DIR} to ${ZSHRC_FILE}."
      echo "Run: source ~/.zshrc && orphan"
    fi
    ;;
esac
