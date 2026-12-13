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
