/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 David Hamner */
/* tests/fuzz/difftest/rt_thumb.c -- the run-time a differential-test program
 * needs when it is built for thumbv7em-none-eabihf and run under qemu-arm
 * (Linux user mode, -cpu cortex-m7).
 *
 * The program is the LLVM lane's output for the bare-metal triple, so there
 * is no libc: this file supplies _start, the two externs the generated
 * programs use (sys_write, sys_exit) with the ADDER calling convention
 * (every integer argument a 64-bit slot), and the EABI helpers LLVM calls
 * for 64-bit division and 64-bit integer <-> float conversion.  Built with
 * -ffreestanding -fno-builtin; nothing in here may itself need a helper, so
 * 64-bit division is written as shift-and-subtract. */
#include <stdint.h>

/* n=r0, a=r1, b=r2, c=r3 -> Linux EABI syscall (number in r7). */
__attribute__((naked)) static long sc3(long n, long a, long b, long c)
{
    __asm__ volatile(
        "push {r7, lr}\n"
        "mov  r7, r0\n"
        "mov  r0, r1\n"
        "mov  r1, r2\n"
        "mov  r2, r3\n"
        "svc  #0\n"
        "pop  {r7, pc}\n");
}

/* Adder convention: (fd: int32, buf: Ptr[uint8], count: uint64) -> int64,
 * each argument a 64-bit slot (r0:r1, r2:r3, stack). */
int64_t sys_write(int64_t fd, uint64_t buf, uint64_t count)
{
    return sc3(4 /* write */, (long)fd, (long)(uint32_t)buf, (long)count);
}

void sys_exit(int64_t code)
{
    sc3(248 /* exit_group */, (long)code, 0, 0);
    for (;;) { }
}

/* Any Linux system call with up to four word arguments (the fixtures'
 * signal handlers: tests/llvm_exec/adderc_aapcs_signal). */
__attribute__((naked)) int64_t linux_syscall(int64_t nr, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3)
{
    /* nr r0:r1, a0 r2:r3, a1..a3 at [sp], [sp+8], [sp+16] (64-bit each) */
    __asm__ volatile(
        "push {r7, lr}\n"
        "mov  r7, r0\n"
        "mov  r0, r2\n"
        "ldr  r1, [sp, #8]\n"
        "ldr  r2, [sp, #16]\n"
        "ldr  r3, [sp, #24]\n"
        "svc  #0\n"
        "asrs r1, r0, #31\n"
        "pop  {r7, pc}\n");
}

extern int64_t main(void);

void _start(void) __attribute__((naked, noreturn));
void _start(void)
{
    __asm__ volatile(
        "bl   main\n"
        "movs r7, #248\n"   /* exit_group(r0) */
        "svc  #0\n"
        "b    .\n");
}

/* ---- 64-bit division ---------------------------------------------- */
static uint64_t udivmod(uint64_t n, uint64_t d, uint64_t *rem)
{
    uint64_t q = 0, r = 0;
    if (d == 0) { *rem = n; return ~(uint64_t)0; }  /* never reached by valid programs */
    for (int i = 63; i >= 0; i--) {
        r = (r << 1) | ((n >> i) & 1);
        if (r >= d) { r -= d; q |= (uint64_t)1 << i; }
    }
    *rem = r;
    return q;
}

uint64_t rt_udivmod(uint64_t n, uint64_t d, uint64_t *rem) { return udivmod(n, d, rem); }

int64_t rt_sdivmod(int64_t n, int64_t d, int64_t *rem)
{
    uint64_t un = n < 0 ? -(uint64_t)n : (uint64_t)n;
    uint64_t ud = d < 0 ? -(uint64_t)d : (uint64_t)d;
    uint64_t ur;
    uint64_t uq = udivmod(un, ud, &ur);
    int64_t q = ((n < 0) != (d < 0)) ? -(int64_t)uq : (int64_t)uq;
    *rem = n < 0 ? -(int64_t)ur : (int64_t)ur;
    return q;
}

/* {q=r0:r1, r=r2:r3} = __aeabi_[u]ldivmod(n=r0:r1, d=r2:r3) */
__attribute__((naked)) void __aeabi_uldivmod(void)
{
    __asm__ volatile(
        "push {r4, lr}\n"
        "sub  sp, #16\n"
        "add  r4, sp, #8\n"
        "str  r4, [sp]\n"
        "bl   rt_udivmod\n"
        "ldr  r2, [sp, #8]\n"
        "ldr  r3, [sp, #12]\n"
        "add  sp, #16\n"
        "pop  {r4, pc}\n");
}

__attribute__((naked)) void __aeabi_ldivmod(void)
{
    __asm__ volatile(
        "push {r4, lr}\n"
        "sub  sp, #16\n"
        "add  r4, sp, #8\n"
        "str  r4, [sp]\n"
        "bl   rt_sdivmod\n"
        "ldr  r2, [sp, #8]\n"
        "ldr  r3, [sp, #12]\n"
        "add  sp, #16\n"
        "pop  {r4, pc}\n");
}

/* ---- 64-bit integer <-> float (base PCS: values in core registers) ---
 * Exact: hi * 2^32 and lo are both exact doubles, so their sum is rounded
 * once, as a correctly rounded conversion must be. */
/* 64-bit shifts: LLVM calls these for a `minsize` function (-Oz) instead of
 * expanding the shift inline.  This file is compiled -O2, where the shift
 * below is expanded, so they do not call themselves. */
uint64_t __aeabi_llsl(uint64_t v, int n) { return v << n; }
uint64_t __aeabi_llsr(uint64_t v, int n) { return v >> n; }
int64_t __aeabi_lasr(int64_t v, int n) { return v >> n; }

__attribute__((pcs("aapcs"))) double __aeabi_ul2d(uint64_t v)
{
    return (double)(uint32_t)(v >> 32) * 4294967296.0 + (double)(uint32_t)v;
}

__attribute__((pcs("aapcs"))) double __aeabi_l2d(int64_t v)
{
    return (double)(int32_t)(v >> 32) * 4294967296.0 + (double)(uint32_t)v;
}

static uint64_t d2u_abs(double a)   /* a >= 0, a < 2^64, truncating */
{
    uint32_t hi = (uint32_t)(a / 4294967296.0);
    double lo = a - (double)hi * 4294967296.0;
    return ((uint64_t)hi << 32) | (uint32_t)lo;
}

__attribute__((pcs("aapcs"))) uint64_t __aeabi_d2ulz(double d)
{
    return d <= 0.0 ? 0 : d2u_abs(d);
}

__attribute__((pcs("aapcs"))) int64_t __aeabi_d2lz(double d)
{
    return d < 0.0 ? -(int64_t)d2u_abs(-d) : (int64_t)d2u_abs(d);
}

/* float32 forms.  A 64-bit value is first narrowed to at most 53
 * significant bits with a sticky bit, so the double is exact and the one
 * rounding to float is correct. */
static float u2f_abs(uint64_t v)
{
    int sh = 0;
    while ((v >> sh) >= ((uint64_t)1 << 53)) sh++;
    uint64_t m = v >> sh;
    if (sh && (v & (((uint64_t)1 << sh) - 1))) m |= 1;
    double d = (double)(uint32_t)(m >> 32) * 4294967296.0 + (double)(uint32_t)m;
    while (sh--) d *= 2.0;
    return (float)d;
}

__attribute__((pcs("aapcs"))) float __aeabi_ul2f(uint64_t v) { return u2f_abs(v); }
__attribute__((pcs("aapcs"))) float __aeabi_l2f(int64_t v)
{
    return v < 0 ? -u2f_abs(-(uint64_t)v) : u2f_abs((uint64_t)v);
}
__attribute__((pcs("aapcs"))) uint64_t __aeabi_f2ulz(float f) { return __aeabi_d2ulz((double)f); }
__attribute__((pcs("aapcs"))) int64_t __aeabi_f2lz(float f) { return __aeabi_d2lz((double)f); }

/* LLVM may call these for block copies even with "no-builtins". */
void __aeabi_memcpy(void *d, const void *s, unsigned n)
{ char *dd = d; const char *ss = s; while (n--) *dd++ = *ss++; }
void __aeabi_memcpy4(void *d, const void *s, unsigned n) __attribute__((alias("__aeabi_memcpy")));
void __aeabi_memcpy8(void *d, const void *s, unsigned n) __attribute__((alias("__aeabi_memcpy")));
void __aeabi_memset(void *d, unsigned n, int c)
{ char *dd = d; while (n--) *dd++ = (char)c; }
void __aeabi_memclr(void *d, unsigned n) { char *dd = d; while (n--) *dd++ = 0; }
void __aeabi_memclr4(void *d, unsigned n) __attribute__((alias("__aeabi_memclr")));
void __aeabi_memclr8(void *d, unsigned n) __attribute__((alias("__aeabi_memclr")));
