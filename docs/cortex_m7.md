<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
<!-- Copyright (C) 2026 David Hamner -->
# Adder on ARM Cortex-M7 (`thumbv7em-none-eabihf`)

The LLVM lane (`--backend=llvm`) has a third target next to x86_64 and AArch64:
bare-metal Thumb-2 with the hard-float ABI, for Cortex-M7 class
microcontrollers (ARMv7E-M, FPv5-D16, no MMU).

```sh
build/cutover/host_ac.elf --backend=llvm --target=thumbv7em-none-eabihf prog.ad prog.ll
clang --target=thumbv7em-none-eabihf -mcpu=cortex-m7 -mfpu=fpv5-d16 -mfloat-abi=hard \
      -O2 -ffreestanding -c prog.ll -o prog.o
```

`--target=cortex-m7` is an alias. The compiler emits the `.ll` only; the CPU and
FPU are chosen by the clang flags (the module carries no `target-cpu`
attribute). Linking, the start-up code and the run-time helpers are the
firmware's business; the HackOS tree is the reference user.

Regression test: `scripts/test_llvm_thumbv7em.sh` (needs a clang with the ARM
backend; no emulator).

## What the target changes

| Item | x86_64 / AArch64 | thumbv7em |
|--|--|--|
| Module header | triple only | `target datalayout` (clang's string for this triple, `p:32:32`) + triple |
| Global alignment | `align 1` | natural: 8 for objects of 8+ bytes, 4, 2, 1 below that |
| Stack slots (`alloca`) | default | `align 8` (4 below 8 bytes) |
| Function attributes | `noredzone` | `noredzone nounwind "no-builtins"` |
| Inline asm | x86 text, remapped for AArch64 | passed through verbatim |
| `__syscallN(...)` | `syscall` / `svc #0` | **compile error** (reason 16) |
| `Percpu[T]` access | `%gs` / `TPIDR_EL1` | **compile error** (reason 17) |
| Function outside the SSA subset | `; BAILED` comment, body comes from the native backend | **compile error** (reason 18): there is no other backend |
| `cast[float64](x)`, x at most 32 bits wide | `sitofp i64` | `sitofp`/`uitofp i32` (one `vcvt` instead of a call to `__aeabi_l2d`) |

Why alignment: loads and stores are emitted without an explicit `align`, so
they carry the type's ABI alignment, and ARMv7-M faults on a misaligned `LDRD`,
`STRD`, `VLDR` or `VSTR`.

Unknown `--target=` values are a hard error on every lane (they used to compile
for x86_64 and exit 0).

## The value model on a 32-bit target

Unchanged from the other targets: **every integer and pointer value is 64
bits**. A pointer is an `i64` that is converted with `inttoptr` at each access
(the upper 32 bits are discarded) and produced with `ptrtoint` (zero-extended).

Consequences:

* `Ptr[T]` occupies **8 bytes** in a struct, an array or a global, aligned to
  8. The low word holds the address, the high word is zero. A C or assembly
  view of an Adder struct must declare each pointer as `{uint32_t addr;
  uint32_t zero;}`, or as `uint64_t`.
* Struct layout is otherwise the C layout (natural alignment capped at 8, total
  size rounded up to 8).
* `uint32`/`int32` arithmetic is done in 64 bits and truncated when stored to a
  32-bit local, field or global. LLVM narrows almost all of it back to 32-bit
  instructions.
* 64-bit `/` and `%` call `__aeabi_uldivmod` / `__aeabi_ldivmod`; a division
  whose operands are both known to be 32 bits wide becomes a hardware
  `udiv`/`sdiv`.
* `cast[float64](x)` of a 64-bit `x` calls `__aeabi_l2d`; `cast[int64](f)` /
  `cast[uint64](f)` call `__aeabi_d2lz` / `__aeabi_d2ulz`. The float32 forms
  would call `__aeabi_l2f` / `__aeabi_f2lz` / `__aeabi_f2ulz`.
* There is no `usize`. Use `uint64` for addresses, as the rest of the Adder
  code base does.

## Calling between Adder and assembly (or C)

Adder functions follow AAPCS-VFP exactly; what is unusual is only that every
integer or pointer parameter is a 64-bit integer:

| | Where |
|--|--|
| 1st integer/pointer argument | `r0` (low word), `r1` (high word) |
| 2nd | `r2` (low), `r3` (high) |
| 3rd and later | stack, 8 bytes each, low word first, at `[sp]`, `[sp+8]`, ... |
| `float64` arguments | `d0`..`d7`, in order; they use no core register |
| `float32` arguments | `s0`..`s15` |
| integer/pointer result | `r0` (low), `r1` (high) |
| a function declared with no result | returns 0 in `r0:r1` |
| `float64` / `float32` result | `d0` / `s0` |
| callee-saved | `r4`-`r11`, `sp`, `d8`-`d15` |
| stack alignment at a call | 8 bytes |

Rules that follow:

* **Assembly calling Adder** must zero the high word of every pointer or
  32-bit value it passes, and place the third and later arguments on the stack
  as 64-bit slots.
* **Adder calling assembly** (`extern def f(...)`): the routine receives the
  same layout. A `uint32` parameter still arrives as a zero-extended 64-bit
  pair; a signed `int32` arrives sign-extended.
* **An extern result is read as 64 bits.** If the result is consumed, the
  routine must set `r1` (to 0 for a pointer or unsigned value).
* **An Adder function cannot be given the C prototype `f(void *, size_t)`** by a
  C caller: C would pass both in `r0`, `r1`. Declare the C side as
  `uint64_t f(uint64_t, uint64_t)`, or go through an assembly shim. This is why
  the EABI helpers (`memcpy`, `__aeabi_uldivmod`, ...) need shims.
* **A zero-argument Adder function is a valid Cortex-M exception handler** and
  can be named in the vector table directly: exception entry saves exactly the
  AAPCS caller-saved registers and exception return is an ordinary `bx lr`.
* **The address of an external symbol** (a linker-script symbol, an assembly
  label) is taken by declaring it `extern def name()` and writing
  `cast[uint64](&name)`.
* Varargs do not exist in Adder, so there is no variadic convention to honour.

## Inline assembly

`asm_volatile("...")` is emitted verbatim (several instructions are separated
by `\n`). It has no operands. The compiler declares the clobber set
`r0-r3, r12, lr, memory, flags`, so a body:

* may use `r0`-`r3`, `r12` and `lr` as scratch;
* must preserve `r4`-`r11`, `sp` and all FP registers;
* exchanges values with Adder through globals, addressed with
  `movw rN, #:lower16:sym` / `movt rN, #:upper16:sym`.

```python
cpu_scratch: volatile uint32 = 0

def cpu_primask() -> uint32:
    asm_volatile("mrs r0, primask\n movw r1, #:lower16:cpu_scratch\n movt r1, #:upper16:cpu_scratch\n str r0, [r1]")
    return cpu_scratch
```

`cpsid i`, `cpsie i`, `wfi`, `svc #n`, `bkpt #n`, `mrs`, `msr`, `isb`, `dsb`
are covered by the regression test.

## `volatile`

On the LLVM lane (all three targets) `volatile T` has the size, signedness and
layout of `T`, and accesses through it are emitted as `load volatile` /
`store volatile`: LLVM keeps each one, in order, at the declared width.

| Form | Volatile? |
|--|--|
| `cast[Ptr[volatile T]](addr)[i]` (read, write, `op=`) | yes |
| `p[i]`, `*p` where `p` is a local or parameter `Ptr[volatile T]` | yes |
| `g[i]` where `g` is a global `Ptr[volatile T]` | yes |
| `f()[i]` where `f` returns `Ptr[volatile T]` | yes |
| `g: volatile T` scalar global | yes |
| `s.f` / `p[0].f` where the field is `f: volatile T` | yes |
| `s.f[i]` where the field is `f: Ptr[volatile T]` | yes |
| a `volatile T` **local** | no (it is an SSA value; LLVM may do anything with it) |
| elements of `Array[N, volatile T]` | no |
| any access after the pointer has been cast to a non-volatile pointer type | no |

`sizeof(Type)` is also available on the LLVM lane (it was parsed as a call to a
function named `sizeof`).

The hand-written x86_64 backend and the Python seed are unchanged: there
`volatile T` is still an opaque 8-byte type and nothing is volatile. Do not use
the keyword in code that must also build on those lanes.

## Run-time symbols the firmware must provide

Nothing is linked in by the compiler. Depending on what the program does, the
generated code references:

`__aeabi_uldivmod`, `__aeabi_ldivmod` (64-bit divide/modulo), `__aeabi_l2d`,
`__aeabi_ul2d`, `__aeabi_d2lz`, `__aeabi_d2ulz` (64-bit integer <-> float64),
their float32 counterparts, and possibly `memcpy` / `memset` /
`__aeabi_memcpy*` / `__aeabi_memset*` / `__aeabi_memclr*`. The last group was
not observed in practice (functions are `"no-builtins"` and the lane has no
aggregate copies), but LLVM is entitled to emit them.

64-bit shifts and multiplies are expanded inline.

## Known limits

* No `naked`, `interrupt`, `section` or `weak` attributes; vector tables and
  stubs that need them stay in assembly.
* No operands for inline assembly.
* `__syscallN` is refused. A system-call instruction for a Cortex-M kernel
  (`svc` with arguments in registers) needs its own builtin or an assembly stub.
* No 32-bit pointer mode; see the HackOS milestone report for measurements.
* Diagnostics give line numbers in the merged translation unit (pass a third
  positional argument to dump it), as on the other lanes.
