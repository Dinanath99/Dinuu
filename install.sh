#!/bin/sh
# Install for the current desktop user. Leave the default file manager alone.
set -eu
cd "$(dirname "$0")"
if [ "$(id -u)" = 0 ]; then
    echo 'Run this as your desktop user, without sudo.' >&2
    exit 1
fi
case "${1:-}" in
    '') update=no ;;
    --update) update=yes ;;
    *) echo 'Usage: sh install.sh [--update]' >&2; exit 2 ;;
esac
/usr/bin/python3 -I -c 'import gi, cairo, requests, PIL
gi.require_version("Gtk","4.0")
from gi.repository import Gtk, GdkPixbuf, Graphene'
base="$HOME/.local/share"
app="$base/dinuu"
bin="$HOME/.local/bin/dinuu"
icon="$base/icons/hicolor/scalable/apps/local.dinuu.Files.svg"
desktop="$base/applications/local.dinuu.Files.desktop"
modules="dinuu.py drive.py reader.py notebook.py reminders.py dinuu.svg"
for file in $modules launch-dinuu local.dinuu.Files.desktop; do
    test -f "$file" || { echo "Missing $file" >&2; exit 1; }
done
if [ -L "$app" ]; then echo 'Refusing a linked application directory.' >&2; exit 1; fi
for path in "$bin" "$icon" "$desktop"; do
    if [ -L "$path" ] || { [ -e "$path" ] && [ "$update" = no ]; }; then
        echo "Existing destination: $path. See README before updating." >&2; exit 1
    fi
done
for file in $modules; do
    if [ -L "$app/$file" ] || { [ -e "$app/$file" ] && [ "$update" = no ]; }; then
        echo "Existing file: $app/$file. See README before updating." >&2; exit 1
    fi
done
install -d "$app"
install -m 644 $modules "$app/"
install -Dm 755 launch-dinuu "$bin"
install -Dm 644 dinuu.svg "$icon"
install -d "$(dirname "$desktop")"
/usr/bin/python3 -I - "$bin" "$desktop" <<'PY'
from pathlib import Path
import sys
binary, desktop = sys.argv[1:]
text = Path('local.dinuu.Files.desktop').read_text()
if any(c in binary for c in ('"', chr(92), '$', chr(96), chr(10), chr(13))):
    raise SystemExit("Unsupported character in home directory")
Path(desktop).write_text(text.replace('Exec=dinuu', 'Exec="' + binary.replace('%', '%%') + '"'))
PY
if command -v update-desktop-database >/dev/null; then
    update-desktop-database "$base/applications" || echo 'Log in again to refresh the application menu.'
fi
echo "Installed Dinuu. Launch from Applications or run $bin"
