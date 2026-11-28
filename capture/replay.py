# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 OpenAula contributors
# Replays captured SETFEAT packets (by line number in a log) verbatim to the keyboard.
import fcntl, os, sys, time
dev, log, lines = sys.argv[1], sys.argv[2], [int(x) for x in sys.argv[3:]]
L = open(log).read().splitlines()
fd = os.open(dev, os.O_RDWR)
for n in lines:
    p = L[n - 1].split(); assert p[3] == "SETFEAT", L[n-1]
    b = bytes.fromhex(p[5]); b += bytes(520 - len(b))
    fcntl.ioctl(fd, (3 << 30) | (520 << 16) | (ord('H') << 8) | 6, b)
    print("sent", b[:8].hex(' ')); time.sleep(0.1)
