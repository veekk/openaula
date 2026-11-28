# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 OpenAula contributors
# Prints raw input reports from both keyboard interfaces for N seconds.
import os, select, sys, time
fds = {os.open(p, os.O_RDONLY | os.O_NONBLOCK): p for p in ("/dev/hidraw18", "/dev/hidraw19")}
end = time.time() + float(sys.argv[1])
while time.time() < end:
    r, _, _ = select.select(list(fds), [], [], 0.5)
    for fd in r:
        d = os.read(fd, 64)
        print(f"{time.time():.3f} {fds[fd]} {d.hex(' ')}", flush=True)
