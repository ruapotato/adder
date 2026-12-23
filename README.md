# Adder

A systems **and** application language with Python-shaped syntax, a hand-written
x86_64 backend (no LLVM required), and a self-hosted compiler — the compiler is
written in Adder.

Adder is the language [Hamnix](https://github.com/HamnixOS/Hamnix) is written in:
the kernel, the drivers, the userland file servers, the desktop, and the compiler
itself. Hamnix 1.0 contains **zero lines of C** in the kernel. This repository is
the language and its toolchain, extracted with full history so it can be used and
developed independently of the OS.

```python
def add(a: int32, b: int32) -> int32:
    return a + b

def main() -> int32:
    return add(40, 2)
```

```sh
python3 -m compiler.adder compile prog.ad --target=x86_64-linux -o prog
./prog; echo $?      # 42
```

## The idea: opt-in, kernel-exempt safety

Adder wants the *usability* of memory safety — an out-of-bounds index in an app
faults cleanly instead of silently corrupting memory — **without taxing the
kernel**, where raw pointers and MMIO are the point and every cycle counts. Every
safety feature obeys three rules:

1. **Kernel opt-out is structural.** Runtime checks are *never* emitted for the
   `x86_64-bare-metal` target — not by convention; the compiler driver refuses.
2. **Byte-inert when unused.** A feature you don't use doesn't perturb a single
   emitted byte. New syntax is opt-in *by use*.
3. **Zero-cost compile-time analyses.** Move-checking and exhaustiveness happen
   at compile time and emit nothing at runtime.

Write kernel code as you would in C; write app code with rails you turn on with a
flag. Same language.

## Syntax at a glance

Python's surface, with mandatory types and no runtime.

| Feature | Example |
|--|--|
| Typed defs | `def f(a: int32) -> int64:` |
| Sized ints | `int8/16/32/64`, `uint8/16/32/64`, `char`, `bool` |
| Pointers | `Ptr[uint8]`, `&x`, `p[i]`, `cast[Ptr[char]](s)` |
| Fixed arrays | `buf: Array[4096, uint8]` |
| Sum types | `enum Color: Red; Green` + exhaustive `match` |
| Options/errors | `Option[T]`, `Result[T, E]`, `?` propagation |
| Null safety | `!` force-unwrap, checked |
| Bounded views | `Slice[T]` (bounds-checked) |
| Move-only handles | `Own[T]` (compile-time, zero runtime cost) |
| Byte strings | `String` view + methods |
| Classes | fields, methods, single inheritance |
| Modules | `from compiler.lexer import tokenize` |

Deliberately absent: garbage collection, exceptions, a runtime, implicit
allocation, and `print`/`len` builtins. A compiled Adder binary is a
self-contained static ELF with no libc.

The full reference — every example compiled and run — is
[`docs/adder_language_guide.md`](docs/adder_language_guide.md). Compiler internals
are in [`docs/subsystems/adder-compiler.md`](docs/subsystems/adder-compiler.md);
the language's shipping history is in
[`docs/adder_language_roadmap.md`](docs/adder_language_roadmap.md); the safety
design is in [`docs/adder_memory_safety.md`](docs/adder_memory_safety.md);
[`LANGUAGE.md`](LANGUAGE.md) is the exhaustive grammar-level spec.

## Three compilers, one language

Adder is self-hosted, which means there are three ways to compile a program.

| | What it is | When it runs |
|--|--|--|
| **Seed** | `compiler/*.py` — the Python bootstrap compiler. **Frozen.** | Compiles the compiler from source (`compiler/*.ad` → `host_ac`). Not used for normal builds, and no longer the reference for the language. |
| **Native** | `compiler/*.ad` — the self-hosted compiler, written in Adder, with its hand-written x86_64 backend. The backend is **frozen** with the seed. | Bootstrapped once by the seed into `build/cutover/host_ac.elf`, then ~300× faster per compile (126 ms → 0.4 ms). Its job is the **bootstrap** (and, against the seed, the differential check of the two frozen compilers). |
| **LLVM** | `compiler/ssa_llvm.ad` — emits textual LLVM IR, which clang optimises and links | **The primary backend** (`--backend=llvm`), and **the language**: what shipped binaries are built with, the only lane that retargets to AArch64 and Cortex-M, and the only one that follows [`LANGUAGE.md`](LANGUAGE.md) as it is now. |

Select with `ADDER_CC=adder` (default) or `ADDER_CC=python` (seed) via
`scripts/_adder_cc.sh`.

**What frozen means** (David Hamner, 2026-12-07: "We can freeze them"). The
seed and the x86 backend keep the language of before that day and get no new
rule: not the 32-bit wrap (arithmetic in a 32-bit type wrapping at 32 bits, as
in C), not C's integer promotion, nothing later. In them every integer result
is still the 64-bit word and an `int8`/`uint8`/`int16`/`uint16` operand keeps
its type. The two still agree with each other, and the seed still builds
`host_ac` from source; that is all they are for. The seed is no longer "the
authority": when a lane and `LANGUAGE.md` disagree, the LLVM lane is the one
that must follow the document, and for the integer rules above the frozen
lanes are known not to.

Three checks keep that arrangement sound:

- `scripts/test_compiler_frozen_subset.sh` — the compiler's own sources stay
  where the frozen and the current rules give the same result: `host_ac`'s
  `--wrap-audit` and `--promote-audit` list the places where the two can
  differ, and the test fails on any place they list in the compiler (with
  each of its `main`s). Such a place is written with an explicit cast.
- `scripts/test_selfhost_fixpoint_host.sh` — the bootstrap's fixed point, on
  the host: the compiler the seed builds, the one that builds of itself with
  the x86 backend, and the one built through the LLVM lane (current rules)
  all write the same image and the same LLVM IR for the compiler's source.
- `scripts/test_llvm_exec.sh` — a fixture whose answers depend on a rule the
  frozen lanes do not have says `# rules: current` and runs on the LLVM
  lanes only (today: `c32_wrap`, `int_promotion`, `augdiv_call_target`, `literal_fit*`, `signedness_ops`,
  `call_fn_var_unsigned`); every other fixture still runs on the seed and
  the x86 backend too.

> **Why the seed cannot be dropped.** The LLVM emitter is written *in Adder*
> and lives inside `host_ac`, so the LLVM lane cannot build itself from cold —
> something has to produce the first `host_ac`, and that is the seed. It is
> needed once per environment, not per build.
>
> A related trap, specific to the **native** lane: `elf_emit_image_target` in
> `compiler/elf_emit.ad` has exactly two emitters — the bare-metal kernel image
> and the self-contained Hamnix *user* ELF. Neither is a runnable host-Linux
> binary, so `host_ac --target=x86_64-linux foo.ad` yields something that
> segfaults if you exec it on Linux. This does **not** apply to the LLVM lane,
> where clang produces the binary.

### Backends

- **LLVM** (`compiler/ssa_llvm.ad`) — **primary.** `host_ac` emits `.ll` text;
  `clang` then optimises, generates code and links. Roughly gcc-`-O2` parity
  (~0.87×), it is what shipped binaries are built with, and it is the only lane
  that retargets to AArch64. Because clang does the linking, it is also the lane
  that can link against a C library and real system libraries. See
  [`scripts/adder_cc_llvm.sh`](scripts/adder_cc_llvm.sh).
- **Hand-written x86_64** (`compiler/codegen.ad`, `compiler/regalloc.ad`,
  `compiler/ssa_opt.ad`) — no LLVM anywhere; emits ELF directly
  (`compiler/elf_emit.ad`) without shelling out to `as` or `ld`. It is retained
  for two jobs and is not the shipping path: it **bootstraps** `host_ac` (the
  LLVM emitter is itself written in Adder, so it cannot build itself from cold),
  and it is the **differential oracle** — native-vs-seed byte identity is the
  correctness check. It is ~5.6× slower than gcc-`-O2` and is not being ground
  toward parity; LLVM carries release speed.

- **Thumb-2, on the device** (`adder/adderc/ssa_thumb.ad`) — `adderc`, the
  compiler that runs on a Hamnix Micro microcontroller: the same front end and
  SSA IR as the LLVM lane, and a back end that writes Thumb-2 machine code and
  the finished executable itself (no LLVM, assembler or linker). The LLVM
  lane's language, the same answers (its execution fixtures and the
  differential fuzzer, lane `adderc`). Values in registers (a linear
  scan), 32-bit operations where a value is one word, 16-bit encodings:
  smaller than clang -O2's code, about three quarters of its speed. See
  [`docs/adderc.md`](docs/adderc.md).

### Targets

| Target | What it is |
|--|--|
| `x86_64-linux` | a static host Linux ELF — how tests and examples run |
| `x86_64-adder-user` | a Hamnix userland ELF |
| `x86_64-bare-metal` | the Hamnix kernel image (safety checks structurally refused) |

### ARM Cortex-M7 (this branch)

Branch `cortex-m7` adds a third LLVM-lane target for bare-metal
microcontrollers, and makes `volatile` work on the LLVM lane:

| Target | What it is |
|--|--|
| `thumbv7em-none-eabihf` (alias `cortex-m7`) | Thumb-2, hard-float, no OS. `--backend=llvm` only; the compiler emits `.ll`, clang produces the object. |

```sh
build/cutover/host_ac.elf --backend=llvm --target=thumbv7em-none-eabihf prog.ad prog.ll
clang --target=thumbv7em-none-eabihf -mcpu=cortex-m7 -mfpu=fpv5-d16 -mfloat-abi=hard \
      -O2 -ffreestanding -c prog.ll -o prog.o
bash scripts/test_llvm_thumbv7em.sh      # needs a clang with the ARM backend
```

Status: the output has only been run in an emulator (QEMU `mps2-an500`), by
the HackOS firmware, which is the reference user and supplies the start-up
code and run-time helpers. Not on real hardware. Values and pointers are still
64 bits wide on this 32-bit target, which costs code size and memory; there is
no 32-bit pointer mode. An unknown `--target=` is now an error on every lane
instead of silently compiling for x86_64. Details, the calling convention
between Adder and assembly, and the limits: [`docs/cortex_m7.md`](docs/cortex_m7.md).

Also on this branch:

- `extern "C" def f(a: uint8, p: Ptr[T]) -> int32` calls a C function with the
  C calling convention and natural C widths; the same line with a body defines
  an Adder function that C code can call (a callback, a driver's platform
  layer). LLVM lane, all three targets. Structures go by pointer; no varargs.
- On `thumbv7em`: functions with no result are `void`, string literals are
  read-only data.
- `-Os` / `-Oz`, as clang spells them, emit the size-optimisation attributes
  (`optsize`; `minsize optsize`). Pass host_ac the same `-O` as clang: clang's
  own `-Oz` does nothing for a `.ll` file and still unrolls loops.
  `--llvm-optsize` / `--llvm-minsize` are the older spellings.
- `volatile` on a local, a parameter or an array element type is a compile
  error on the LLVM lane instead of being silently ignored.

## Build and run

Requirements: Python 3.10+, `gcc` and `binutils` (to assemble the link
runtimes), and — for the optional LLVM lane only — `clang` (19 is what CI uses).

```sh
# The primary path: LLVM. host_ac emits .ll, clang optimises and links.
# Bootstraps host_ac on first use.
source scripts/_adder_cc.sh && adder_cc_bootstrap   # once per checkout
bash scripts/adder_cc_llvm.sh prog.ad prog
./prog

# The frozen Python seed — bootstrap and differential oracle:
python3 -m compiler.adder compile prog.ad --target=x86_64-linux -o prog

# The hand-written native backend (bootstrap/oracle role; see the note above
# about its ELF emitters before expecting a runnable host binary):
adder_cc_compile compile --target=x86_64-linux prog.ad -o prog
```

## Test suite

```sh
bash scripts/run_compiler_tests.sh
```

These are pure compiler/codegen regressions: each compiles a fixture through the
real backend, links it against a C driver, and asserts runtime behaviour. No
emulator, no OS image. Each fixture is run through the seed at `-O0/-O1/-O2`,
through the native `.ad` backend with the optimiser off and on, and the results
are compared.

**Current status on this standalone tree: 12 of 13 pass.**

`scripts/test_compiler_adjacent_strings.sh` fails here and passes in the Hamnix
tree. This is expected and is *not* a compiler bug: its Part E is a whole-tree
sweep that lexes every `.ad` file under `kernel/`, `user/`, `lib/`, `drivers/`
and friends to assert a source-tree invariant, and those trees do not exist in
this repository. Parts A–D — the actual codegen assertions — pass. It has been
left failing rather than trimmed, so the discrepancy stays visible.

`scripts/test_host_ac_diag_lines.sh` checks that `host_ac`'s lex, parse and
code-generation failures name the file and its own line, `(FILE:LINE)`, after
the line of the merged import closure (`line=N`), which is all they gave
before.

`scripts/test_llvm_exec.sh` runs the execution regressions in `tests/llvm_exec/`
on the seed, the native backend, the LLVM lane for x86_64 and for thumbv7em
(under `qemu-arm`, at `-O2` and at `-Oz`), each against an `.expected` output.
`tests/fuzz/difftest/` is a differential fuzzer over all of those lanes with a
C oracle (`python3 tests/fuzz/difftest/run.py --quick`; see its README).

Deeper suites are also present and can be run individually:
`scripts/test_adder_*.sh` (language features), `scripts/test_opt_*.sh` (~50
optimiser regressions), `scripts/test_ssa_*.sh` (SSA optimiser), and
`scripts/fuzz_adder.sh` / `scripts/fuzz_adder_diff.sh` (differential fuzzing of
the native backend against the seed).

## What is *not* self-contained here

Two things in this tree still assume the Hamnix source tree and are documented
rather than papered over:

- **`scripts/ondevice/` and `tests/ondevice/`** (formerly `adder/scripts/`,
  `adder/tests/`) — an older compiler regression suite that builds the whole
  Hamnix userland and boots it under QEMU to check codegen. It cannot run here.
  It is kept for reference and for use from inside the Hamnix tree.
- **`scripts/test_compiler_adjacent_strings.sh` Part E**, described above.

Additionally, `lib/hamstr.ad` and `lib/hamalloc.ad` are carried in this repo
because the test suite exercises them. Adder has **no standard library** of its
own: programs declare the host interface with `extern def` and link a runtime
(`user/linux-runtime.S` for Linux, `user/runtime.S` for Hamnix). These two files
are the de-facto string and allocator library, and they live in the OS userland.

## Licence

GPL-3.0-or-later. See [`LICENSE`](LICENSE).

## Related

- [HamnixOS/Hamnix](https://github.com/HamnixOS/Hamnix) — Hamnix 1.0, the
  from-scratch x86_64 OS written in Adder.
- [HamnixOS/hamnix-linux](https://github.com/HamnixOS/hamnix-linux) — the
  Linux-kernel sibling: the same Adder userland on the Linux kernel.
