/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 David Hamner */
/* scripts/adderc_host_sys.c -- the system calls adderc (adder/adderc/adderc_main.ad)
 * names, for the PC build of it (scripts/adderc_host.sh): the same program as
 * the device's, its files through the C library.  Adder convention on
 * x86-64: every argument a 64-bit integer. */
#include <fcntl.h>
#include <stdlib.h>
#include <unistd.h>
long sys_open(const char *p) { return open(p, O_RDONLY); }
long sys_open_write(const char *p) { return open(p, O_WRONLY | O_CREAT | O_TRUNC, 0755); }
long sys_read(long fd, void *b, unsigned long n) { return read((int)fd, b, n); }
long sys_write(long fd, const void *b, unsigned long n) { return write((int)fd, b, n); }
long sys_close(long fd) { return close((int)fd); }
void sys_exit(long code) { exit((int)code); }

/* The block the compiler's tables live in (adderc_main.ad, adc_heap; Hamnix
 * Micro's hmicro_seg).  ADDERC_HEAP_MAX (bytes) makes it as small as a
 * device's, to try what fits there; ADDERC_HEAP_MOVE=1 moves it every time
 * it grows (the old place is made unreadable), as the kernel may. */
#include <string.h>
#include <sys/mman.h>
long hmicro_seg(unsigned long bytes, unsigned long reach) {
    static char *base;
    static unsigned long have, max = 1UL << 30;
    static int move = -1;
    (void)reach;
    if (move < 0) {
        const char *e = getenv("ADDERC_HEAP_MAX");
        if (e) max = strtoul(e, 0, 0);
        move = getenv("ADDERC_HEAP_MOVE") != 0;
    }
    if (bytes > max) return -12;
    if (bytes <= have) return (long)base;
    bytes = (bytes + 4095) & ~4095UL;
    if (!base || move) {
        unsigned long size = move ? bytes : 1UL << 30;
        char *nb = mmap(0, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
        if (nb == MAP_FAILED) return -12;
        if (base) { memcpy(nb, base, have); mprotect(base, have, PROT_NONE); }
        base = nb;
    }
    have = bytes;
    return (long)base;
}
