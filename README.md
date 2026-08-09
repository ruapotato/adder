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

Adder is self-hosted, which means there are three ways to compile a program and
they must all agree byte-for-byte.

| | What it is | When it runs |
|--|--|--|
| **Seed** | `compiler/*.py` — the frozen Python bootstrap compiler | The trust root and differential oracle. Compiles the compiler; not used for normal builds. |
| **Native** | `compiler/*.ad` — the self-hosted compiler, written in Adder | **The default.** Bootstrapped once by the seed into `build/cutover/host_ac.elf`, then ~300× faster per compile (126 ms → 0.4 ms). |
| **LLVM** | `compiler/ssa_llvm.ad` — emits textual LLVM IR | Optional, opt-in (`--backend=llvm`). For release builds and non-x86 targets. |

Select with `ADDER_CC=adder` (default) or `ADDER_CC=python` (seed) via
`scripts/_adder_cc.sh`. The seed is the authority: when the native compiler and
the seed disagree, the native compiler is wrong.

> **The self-hosting is not total, and it is worth knowing why.** The native
> compiler has exactly two ELF emitters
> (`elf_emit_image_target` in `compiler/elf_emit.ad`): the bare-metal kernel
> image, and the self-contained Hamnix *user* ELF. It cannot emit a runnable
> **host-Linux** binary — `host_ac --target=x86_64-linux foo.ad` produces a
> Hamnix user ELF, which segfaults if you exec it on Linux. Host-Linux binaries
> come from the Python seed (see `scripts/_adder_bin.sh`). That is why the seed
> is still required to bootstrap `host_ac.elf` itself, and why the native
> compiler cannot yet reproduce its own host toolchain.

### Backends

- **Hand-written x86_64** (`compiler/codegen.ad`, `compiler/regalloc.ad`,
  `compiler/ssa_opt.ad`) — the default and the bootstrap path. No LLVM anywhere.
  Emits ELF directly (`compiler/elf_emit.ad`); it does not shell out to `as` or
  `ld` for the self-contained targets.
- **LLVM** (`compiler/ssa_llvm.ad`) — emits `.ll` text which `clang` then
  optimises and links. Strictly optional; the native backend stays the default
  and the bootstrap path. See
  [`scripts/adder_cc_llvm.sh`](scripts/adder_cc_llvm.sh).

### Targets

| Target | What it is |
|--|--|
| `x86_64-linux` | a static host Linux ELF — how tests and examples run |
| `x86_64-adder-user` | a Hamnix userland ELF |
| `x86_64-bare-metal` | the Hamnix kernel image (safety checks structurally refused) |

## Build and run

Requirements: Python 3.10+, `gcc` and `binutils` (to assemble the link
runtimes), and — for the optional LLVM lane only — `clang` (19 is what CI uses).

```sh
# Compile and run something, via the frozen Python seed:
python3 -m compiler.adder compile prog.ad --target=x86_64-linux -o prog
./prog

# Same thing through the self-hosted native compiler (bootstraps once):
source scripts/_adder_cc.sh
adder_cc_compile compile --target=x86_64-linux prog.ad -o prog

# Same thing through the optional LLVM backend:
bash scripts/adder_cc_llvm.sh prog.ad prog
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
