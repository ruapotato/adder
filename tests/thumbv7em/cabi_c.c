/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Copyright (C) 2026 David Hamner */
/* C side of tests/thumbv7em/cabi.ad: ordinary C prototypes, no wrappers. */
#include <stdint.h>
#include <stdbool.h>

/* exported from Adder with `extern "C" def` */
uint32_t adder_cb(uint32_t x);
void adder_isr(void);
int16_t adder_narrow(int8_t a, uint16_t b, uint32_t *p);
double adder_mix(double d, int64_t n);

int16_t c_add8(uint8_t a, int8_t b) { return (int16_t)(a + b); }
uint32_t c_len(const uint8_t *s) { uint32_t n = 0; while (s[n]) n++; return n; }
double c_scale(double x, float k) { return adder_mix(x * k, 2); }
void c_log(int32_t code) { (void)code; adder_isr(); }
int64_t c_wide(uint64_t a, int32_t b) { return (int64_t)a + b; }
uint8_t *c_find(uint8_t *buf, uint32_t n, uint32_t (*cb)(uint32_t))
{
    uint32_t v;
    for (uint32_t i = 0; i < n; i++)
        if (cb(buf[i]) == 196) return buf + i;
    (void)adder_narrow(-5, 9, &v);
    return buf;
}
uint8_t c_flag(bool v) { return v ? 0xF0 : 0x0F; }
