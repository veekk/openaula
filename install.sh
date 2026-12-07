#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 OpenAula contributors
# Installs OpenAula for the current user:
#   ~/.local/bin/openaula (CLI), ~/.local/bin/openaula-gui, app-menu entry.
#   --autostart  also start the tray icon on login.
#   --udev       install the udev rule so the keyboard works without root (run with sudo).
set -e
here="$(cd "$(dirname "$0")" && pwd)"

if [ "$1" = "--udev" ]; then
    if [ "$(id -u)" != 0 ]; then
        echo "--udev writes to /etc/udev/rules.d, run: sudo $0 --udev" >&2
        exit 1
    fi
    install -m 644 "$here/60-openaula.rules" /etc/udev/rules.d/60-openaula.rules
    udevadm control --reload
    udevadm trigger --subsystem-match=hidraw --action=change
    echo "udev rule installed: /etc/udev/rules.d/60-openaula.rules"
    for old in /etc/udev/rules.d/99-bytech-keyboard.rules; do
        [ -e "$old" ] && echo "note: $old also grants access (world-writable 0666); you can remove it now"
    done
    exit 0
fi
# remove launchers from the pre-rename "aula-f75" install
rm -f ~/.local/bin/aula-f75 ~/.local/bin/aula-f75-gui ~/.local/share/applications/aula-f75.desktop
had_old_autostart=0
[ -e ~/.config/autostart/aula-f75.desktop ] && had_old_autostart=1 && rm -f ~/.config/autostart/aula-f75.desktop

mkdir -p ~/.local/bin ~/.local/share/applications
ln -sf "$here/openaula" ~/.local/bin/openaula
ln -sf "$here/openaula_gui.py" ~/.local/bin/openaula-gui
# absolute Exec=: the desktop portal and some launchers do not have ~/.local/bin in PATH,
# and then reject the entry ("App info not found for openaula")
gui="$HOME/.local/bin/openaula-gui"
sed "s|^Exec=.*|Exec=$gui|" "$here/openaula.desktop" > ~/.local/share/applications/openaula.desktop
echo "installed: ~/.local/bin/openaula, ~/.local/bin/openaula-gui, app menu entry"
if [ "$1" = "--autostart" ] || [ "$had_old_autostart" = 1 ]; then
    mkdir -p ~/.config/autostart
    sed "s|^Exec=.*|Exec=$gui --tray|" "$here/openaula.desktop" > ~/.config/autostart/openaula.desktop
    echo "autostart: tray icon will start on login"
fi
