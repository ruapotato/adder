<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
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
| Function with no declared result | `define i64`, returns 0 | `define void` (unless its address is taken) |
| String literals | `internal global` (writable data) | `internal constant` (`.rodata`) |
| Inline asm | x86 text, remapped for AArch64 | passed through verbatim |
| `__syscallN(...)` | `syscall` / `svc #0` | **compile error** (reason 16) |
| `Percpu[T]` access | `%gs` / `TPIDR_EL1` | **compile error** (reason 17) |
| Function outside the SSA subset | `; BAILED` comment, body comes from the native backend | **compile error** (reason 18): there is no other backend |
| `cast[float64](x)`, x at most 32 bits wide | `sitofp i64` (`uitofp` for an unsigned `x`) | `sitofp`/`uitofp i32` (one `vcvt` instead of a call to `__aeabi_l2d`) |

Why alignment: loads and stores are emitted without an explicit `align`, so
they carry the type's ABI alignment, and ARMv7-M faults on a misaligned `LDRD`,
`STRD`, `VLDR` or `VSTR`.

Unknown `--target=` values are a hard error on every lane (they used to compile
for x86_64 and exit 0).

### Results of functions that return nothing

A function that declares no result, never executes `return <value>` and whose
address is never taken in the module is emitted as `define void`, and direct
calls to it as `call void`. That removes the 64-bit zero every such function
used to materialise. A function whose address is taken keeps the `i64` result
(it returns 0): indirect call sites are typed `i64 (...)`, and a signature
mismatch through a function pointer is undefined behaviour in LLVM IR. So
thread entry points, callbacks and anything else reached through `Fn[...]`
are unchanged. An `extern def` (assembly) with an integer, pointer or no
declared result is still declared `i64`; a routine whose result is not used
need not set `r0:r1`. (One that declares a float result is declared `double` /
`float`, see the calling convention below.)

### String literals are read-only

Literals are emitted as `internal constant` and land in `.rodata`, so they cost
no RAM and no start-up copy. Not `unnamed_addr`: two literals keep distinct
addresses. **Writing through a literal's address is undefined on this target**
(LLVM may assume it never happens; on HackOS the MPU makes it a fault). Code
that needs a writable buffer must use an `Array[N, uint8]`.

A global `g: Ptr[uint8] = "text"` holds the literal's address (on every LLVM
target; the native lane refuses it).  That address is a link-time absolute
(`R_ARM_ABS32` into `.rodata`), so it is wrong in a program whose code runs
somewhere it was not linked for (`-fropi -frwpi`: Hamnix Micro's RWPI
programs run in place from flash).  Pass `--ropi` to host_ac for such
programs: the initialiser is then refused (reason 27); assign the pointer in
code instead. Before branch `fixes-2026-12` it was
silently a null pointer.

### Size optimisation

Give host_ac the same `-O` as clang: `-Oz` writes `minsize optsize` on every
function, `-Os` writes `optsize`, `-O0`..`-O3` and `-Og` write neither. That
is all clang's `-Os` / `-Oz` do for C (no loop metadata). clang compiling a
`.ll` or `.bc` takes the attributes from the IR, so **`clang -Oz` alone does
not optimise for size**: it still unrolls loops (a register wait loop came out
four times over) and inlines with the speed threshold. Measured on the Hamnix
Micro firmware for the Feather nRF52840 (2026-12-03): the kernel 47 KB smaller
(225,032 bytes of code to 177,680) and its programs 47 KB smaller (389,668 bytes
to 342,676).

```sh
build/cutover/host_ac.elf --backend=llvm --target=thumbv7em-none-eabihf -Oz prog.ad prog.ll
clang --target=thumbv7em-none-eabihf -mcpu=cortex-m4 ... -Oz -c prog.ll -o prog.o
```

The last `-O` wins, as in clang; an unknown level is an error, and so are
`-Os`/`-Oz` without `--backend=llvm` (the native backend has no size
optimisation). `scripts/adder_cc_llvm*.sh` pass their `ADDER_LLVM_CLANG_OPT`
to host_ac as well as to clang.

`--llvm-optsize` / `--llvm-minsize` are the older spellings of the same
attributes and stay in force whatever `-O` says. All three LLVM targets.

`@noinline` on a function is C's `__attribute__((noinline))`: its define
gets the `noinline` attribute, on every LLVM target, and clang keeps the
calls.  Hamnix Micro's kernel needs it where one small function changes
LLVM's inlining of everything around it: the message ring's `kmesg_put`
inlined into `kputc` made LLVM stop inlining `kputc` and inline `kputs` and
`kput_u64` at every caller instead, 20 KB more code on the Teensy at -O2;
with `@noinline` on `kmesg_put` it is 1 KB (2026-12-04).
`scripts/test_llvm_thumbv7em.sh` checks the attribute, the call clang keeps
and the inlined control, and that it is refused on a class.

At `-Oz` LLVM calls `__aeabi_llsl`, `__aeabi_llsr` and `__aeabi_lasr` for
64-bit shifts instead of expanding them inline; the run-time must supply them
(the firmware's `arch/armv7m/aeabi.S`, the tests' `rt_thumb.c`).

Tests: `scripts/test_llvm_thumbv7em.sh` (the attributes, and that
`tests/thumbv7em/minsize_loop.ad`'s counted loop and wait loop are not
unrolled, with a control showing that they are without the attributes); the
`thumbz` lane of `scripts/test_llvm_exec.sh` and of the differential fuzzer
runs every program at `-Oz` under qemu-arm.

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
* `cast[float64](x)` of a 64-bit `x` calls `__aeabi_l2d` (`__aeabi_ul2d`
  for a `uint64`, converted as unsigned since branch `harden-2026-12`); `cast[int64](f)` /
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
| a function declared with no result | returns nothing (`r0:r1` undefined), unless its address is taken, then 0 |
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
* **An integer or pointer extern result is read as 64 bits.** If the result is
  consumed, the routine must set `r1` (to 0 for a pointer or unsigned value).
* **Floats cross an `extern def` like they cross a call between two Adder
  functions.** `extern def asm_sqrt(x: float64) -> float64` is declared
  `declare double @asm_sqrt(double)`: the argument arrives in `d0` and the
  result is read from `d0` (`s0` for `float32`); float parameters use no core
  register, so in `extern def f(x: float64, n: uint32)` `n` is in `r0:r1`.
  The same holds on the x86_64 and aarch64 LLVM targets (`xmm0`, `d0`/`s0`).
  The value passed must already have the parameter's type: a `float32` value
  is not widened for a `float64` parameter (write the `cast`), as between two
  Adder functions; `extern "C"` does that conversion for you.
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
* must preserve `r4`-`r11`, `sp` and all FP registers.

`cpsid i`, `cpsie i`, `wfi`, `svc #n`, `bkpt #n`, `mrs`, `msr`, `isb`, `dsb`
are covered by the regression test.

### Getting a value in or out: the rules

Without operands, the only way a value can cross between Adder and an
`asm_volatile` body is a global addressed with
`movw rN, #:lower16:sym` / `movt rN, #:upper16:sym`:

```python
cpu_scratch: volatile uint32 = 0

def cpu_primask() -> uint32:
    asm_volatile("mrs r0, primask\n movw r1, #:lower16:cpu_scratch\n movt r1, #:upper16:cpu_scratch\n str r0, [r1]")
    return cpu_scratch
```

**That pattern is not re-entrant.** Between the `str` and the load in the
`return`, an interrupt handler or another thread that runs the same function
(or any function sharing the scratch global) overwrites the value. It is
correct only when

1. nothing that can preempt the code uses the same scratch global: one global
   per function, and the function is never called from an interrupt handler
   *and* from interruptible code; or
2. the code runs with interrupts masked for the whole sequence, and the
   masking itself does not go through such a function.

An operating system cannot keep rule 1 for register accessors (a context
switch is a preemption too), so **HackOS uses neither**: every routine that
produces or consumes a value is a leaf function in an assembly file, declared
with `extern def` (the HackOS tree's `arch/armv7m/cpu.S`: `cpu_irq_save`,
`cpu_irq_restore`, `cpu_ipsr`, `cpu_control`, `cpu_psp`, ...). A 32-bit
argument arrives zero-extended in `r0:r1`, the result goes back in `r0:r1`,
no memory is touched, and the call is safe from any context. `asm_volatile`
remains for instructions that exchange nothing (`cpsid i`, `wfi`, `udf`).
The context switch itself (PendSV) and the SVC entry are assembly as well, so
operands for inline assembly were not needed and were not added.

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
| a `volatile T` **local** or **parameter** | **compile error** (reason 19): it is an SSA value and cannot be volatile |
| `Array[N, volatile T]` (global, local or field) | **compile error** (reason 20): element accesses would not be volatile; index a `Ptr[volatile T]` instead |
| any access after the pointer has been cast to a non-volatile pointer type | no |

`sizeof(Type)` is also available on the LLVM lane (it was parsed as a call to a
function named `sizeof`).

The hand-written x86_64 backend and the Python seed are unchanged: there
`volatile T` is still an opaque 8-byte type and nothing is volatile. Do not use
the keyword in code that must also build on those lanes.

## Calling C, and being called from C: `extern "C"`

Vendor drivers and third-party stacks are C. An Adder function cannot be
called with a C prototype (every integer is a 64-bit slot), so there is a
second kind of function: one with the platform's C calling convention and
natural C widths.

```python
# a C function, called directly
extern "C" def sht4x_measure_high_precision(temperature: Ptr[int32], humidity: Ptr[int32]) -> int16
extern "C" def hal_delay(us: uint32)

# an Adder function C can call (note the body): a callback, an interrupt
# handler registered by a C driver, a platform-layer function a library wants
extern "C" def sensirion_i2c_hal_read(address: uint8, data: Ptr[uint8], count: uint8) -> int8:
    return cast[int8](i2c_read(cast[uint32](address), data, cast[uint32](count)))
```

The syntax is the existing `extern def` with the ABI string in front; with a
body it is a definition. Type mapping (the same on all three LLVM targets):

| Adder type | C type | LLVM |
|--|--|--|
| `int8` / `uint8` / `bool` / `char` | `int8_t` / `uint8_t` / `bool` / `char` | `i8 signext` / `i8 zeroext` |
| `int16` / `uint16` | `int16_t` / `uint16_t` | `i16 signext` / `i16 zeroext` |
| `int32` / `uint32` | `int32_t` / `uint32_t` | `i32` |
| `int64` / `uint64` | `int64_t` / `uint64_t` | `i64` |
| `Ptr[T]`, `Fn[...]` | any pointer, function pointer | `ptr` |
| `float32` / `float64` | `float` / `double` | `float` / `double` |
| no result | `void` | `void` |

The compiler converts at the boundary and nowhere else. A call truncates each
64-bit argument to the declared width (or makes a pointer of it) and widens the
result by its signedness. A C-ABI definition widens its incoming parameters
once on entry and narrows what it returns; its body is ordinary Adder. A
`float64` value passed for a `float32` parameter is narrowed. An Adder function
may call an `extern "C"` definition directly; the call uses the C signature.

What is **not** supported:

* aggregates by value (pass a pointer; an Adder `class` with only sized
  scalar, float and array fields has the C layout of the same `struct`, but
  **a `Ptr[...]` field is 8 bytes in Adder and 4 in C**: declare such a field
  `uint32` on the Adder side);
* varargs (`printf`-style functions);
* `int` and `str` in a C signature (compile error 21: give a width);
* calling a C function **pointer** from Adder: `Fn[...]` values are called with
  the Adder convention. Hand C a pointer to an `extern "C"` Adder function
  (works: C calls it), but to call back through a pointer C gave you, go
  through a one-line C helper;
* taking the address of an `extern "C"` function and calling it through an
  Adder `Fn[...]` value (same reason; the compiler does not detect it);
* pointers to results: C writes 4 bytes through an `int32_t *`. Give it the
  address of a 4-byte cell (`Array[1, int32]`, a struct field, a global), not
  of something whose other half you rely on.

The emitted module names every such function in a comment
(`; ADDER_CABI_IMPORT name`, `; ADDER_CABI_EXPORT name`), so a build can check
that C and Adder code only meet through these declarations; HackOS does
(`tests/check_c_link.sh`). On the native x86_64 lane the ABI string is
accepted and ignored: there an `extern "C"` function behaves like a plain one.

**C library names.** Adder code may define functions called `memcpy` or
`memset` with the Adder convention (Hamnix sources do). A C object must never
reference or define those bare names in the same image: the linker would bind
the two conventions together. Rename them for C (`-Dmemcpy=prefix_memcpy` or a
forced include) and check the objects.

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
  stubs that need them stay in assembly. (Placing a particular global in a
  particular memory region is done in the linker script by its
  `-fdata-sections` section name.)
* No operands for inline assembly (see the rules above).
* A local `Array[N, float64]` is outside the lane's subset (compile error 18);
  use an integer array and a `Ptr[float64]` cast, or a global.
* `__syscallN` is refused. A system-call instruction for a Cortex-M kernel
  (`svc` with arguments in registers) needs its own builtin or an assembly stub.
* No 32-bit pointer mode; see the HackOS milestone report for measurements.
* Diagnostics give line numbers in the merged translation unit (pass a third
  positional argument to dump it), as on the other lanes.
