#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 OpenAula contributors
# Runs the AULA F75 Wine app with HID feature-report logging.
# Log goes to ./hidlog.txt next to this script.
here="$(cd "$(dirname "$0")" && pwd)"
export HIDLOG="$here/hidlog.txt"
wineserver -k 2>/dev/null; sleep 1
LD_PRELOAD="$here/hidlog.so" wine "$HOME/.wine/drive_c/Program Files (x86)/AULA/F75/OemDrv.exe"
