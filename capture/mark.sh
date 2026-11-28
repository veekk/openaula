#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 OpenAula contributors
# Adds a labelled marker to the capture log, e.g.:  ./mark.sh brightness
here="$(cd "$(dirname "$0")" && pwd)"
echo "$(date +%s.%3N) ===== MARK: $* =====" >> "$here/hidlog.txt"
echo "marked: $*"
