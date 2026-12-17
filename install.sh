#!/bin/sh
# Installs the "orphan" command for the current user. No sudo needed.
set -e
target="$HOME/.local/bin"
mkdir -p "$target"
cp "$(dirname "$0")/orphan_cleaner.py" "$target/orphan"
chmod +x "$target/orphan"
echo "Installed: $target/orphan"
case ":$PATH:" in
  *":$target:"*) ;;
  *) echo "Run once, then open a new terminal:"
     echo "  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ~/.zshrc" ;;
esac
