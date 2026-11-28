// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 OpenAula contributors
// LD_PRELOAD shim: logs hidraw feature reports / reads / writes made by Wine's winebus.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <time.h>
#include <sys/ioctl.h>
#include <linux/hidraw.h>

static FILE *logf;
static int (*real_ioctl)(int, unsigned long, ...);
static ssize_t (*real_write)(int, const void *, size_t);
static ssize_t (*real_read)(int, void *, size_t);

static int is_hidraw(int fd) {
    char p[64], t[256];
    snprintf(p, sizeof p, "/proc/self/fd/%d", fd);
    ssize_t n = readlink(p, t, sizeof t - 1);
    if (n <= 0) return 0;
    t[n] = 0;
    return strstr(t, "/dev/hidraw") != NULL ? 1 : 0;
}
static void dump(const char *tag, int fd, const unsigned char *b, size_t n) {
    if (!logf) {
        const char *path = getenv("HIDLOG");
        logf = fopen(path ? path : "/tmp/hidlog.txt", "a");
        if (!logf) return;
        setvbuf(logf, NULL, _IOLBF, 0);
    }
    char p[64], t[256] = "?";
    snprintf(p, sizeof p, "/proc/self/fd/%d", fd);
    ssize_t l = readlink(p, t, sizeof t - 1); if (l > 0) t[l] = 0;
    struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts);
    // trim trailing zeros for readability, keep length
    size_t last = n; while (last > 0 && b[last-1] == 0) last--;
    fprintf(logf, "%ld.%03ld %d %s %s len=%zu ", ts.tv_sec, ts.tv_nsec/1000000, getpid(), t, tag, n);
    for (size_t i = 0; i < last; i++) fprintf(logf, "%02x", b[i]);
    fputc('\n', logf);
}
int ioctl(int fd, unsigned long req, ...) {
    va_list ap; va_start(ap, req); void *arg = va_arg(ap, void *); va_end(ap);
    if (!real_ioctl) real_ioctl = dlsym(RTLD_NEXT, "ioctl");
    unsigned nr = _IOC_NR(req), ty = _IOC_TYPE(req), sz = _IOC_SIZE(req);
    int hid = (ty == 'H') && is_hidraw(fd);
    if (hid && nr == 0x06) dump("SETFEAT", fd, arg, sz);
    if (hid && nr == 0x0B) dump("SETOUTPUT", fd, arg, sz);
    int r = real_ioctl(fd, req, arg);
    if (hid && nr == 0x07 && r > 0) dump("GETFEAT", fd, arg, r);
    return r;
}
ssize_t write(int fd, const void *b, size_t n) {
    if (!real_write) real_write = dlsym(RTLD_NEXT, "write");
    if (is_hidraw(fd)) dump("WRITE", fd, b, n);
    return real_write(fd, b, n);
}

// Replies from the 2.4 GHz receiver arrive as input reports. Only the vendor
// config channel (report 0x13) is logged, so keyboard/mouse input never is.
ssize_t read(int fd, void *b, size_t n) {
    if (!real_read) real_read = dlsym(RTLD_NEXT, "read");
    ssize_t r = real_read(fd, b, n);
    if (r > 0 && ((unsigned char *)b)[0] == 0x13 && is_hidraw(fd)) dump("READ", fd, b, (size_t)r);
    return r;
}
