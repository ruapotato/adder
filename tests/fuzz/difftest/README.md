<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
<!-- Copyright (C) 2026 David Hamner -->
# Differential fuzzer: every Adder lane against a C oracle

`gen.py` writes random, well-defined Adder programs together with the same
program in C. `run.py` builds each one every way Adder can be built, runs it,
and compares each output with the C version built by clang at -O0:

| lane | what |
|--|--|
| `seed` | the Python seed, `x86_64-linux`, run on the host |
| `ad`, `adopt` | the self-hosted native backend (codegen.ad), `--opt` off / on, through `../ad_codegen_host.py` |
| `llvm`, `llvm0` | `host_ac --backend=llvm`, clang `-O2` / `-O0`, x86_64, run on the host |
| `thumb` | `host_ac --backend=llvm --target=thumbv7em-none-eabihf`, clang `-O2`, linked with `rt_thumb.c`, run under `qemu-arm -cpu cortex-m7` |

A lane that refuses a program with a clean error counts as `reject`. A lane
that crashes, hangs, emits IR clang refuses, or prints something else is a
failure, and the case is kept in the output directory (`p.ad`, `p.c`, one
`out.<lane>.txt` per lane). Every printed line carries the id of the print
statement that made it, so the first differing line names the source line.

## Running it

Needs python3, gcc (the seed's assembler driver), clang (with the ARM backend), ld.lld, qemu-arm and a
bootstrapped `build/cutover/host_ac.elf` (`source scripts/_adder_cc.sh &&
adder_cc_bootstrap`).

```sh
python3 tests/fuzz/difftest/run.py --quick                     # CI size: 30 programs
python3 tests/fuzz/difftest/run.py --seed 1 --count 500 -j 4   # a campaign
python3 tests/fuzz/difftest/run.py --one 1234                  # one seed, case kept
python3 tests/fuzz/difftest/run.py --emit 1234                 # print the Adder source
python3 tests/fuzz/difftest/run.py --emit-c 1234               # print the C oracle
python3 tests/fuzz/difftest/run.py --lanes llvm,thumb --no-float32 ...
```

Programs are deterministic in their seed. `--size` scales them, `-j` sets the
parallel jobs (default a third of the cores), `--out` the case directory
(default `build/difftest`), `--keep` keeps passing cases too.

### Profiles and features

Each construct the generator uses is a feature that `--no-FEATURE` switches
off (`run.py --help` lists them). `--profile` switches off a set, so that the
programs stay inside what a lane accepts or away from a known limit; profiles
combine with commas:

* `llvm` — inside the LLVM lane's subset (no conditional expression, no
  `for`, no float32 globals or local float arrays, no `Ptr[float]`). With it
  the LLVM and thumbv7em lanes compile every program.
* `seed` — away from the seed's (and the native backend's) uint64 <-> float
  conversion limit (below).
* `native` — closer to the native backend's subset (it still refuses most
  programs; its subset is narrow).

A good everyday run: `--profile llvm,seed --lanes seed,llvm,thumb,ad,adopt`.

### Shrinking a failure

```sh
python3 tests/fuzz/difftest/reduce.py build/difftest/s1084/p.ad seed llvm
python3 tests/fuzz/difftest/reduce.py p.ad seed llvm --crash "expected 'double'"
python3 tests/fuzz/difftest/reduce.py p.ad seed ad --crash timeout
```

The first lane is the reference (the one that agreed with the C oracle). It
deletes lines and blocks while the two lanes still disagree (or, with
`--crash RE`, while the second lane still fails with a matching message).

## What "well-defined" means here

The generator keeps to the Adder value model (LANGUAGE.md,
docs/cortex_m7.md): every integer is a 64-bit word, loads extend by the
declared type, stores and casts truncate, arithmetic is 64-bit and wraps,
`/ % >> < <= > >=` are signed only when both operands are signed. Divisors
are never 0 or -1 under a minimum, shift counts are 0..63, a float is
clamped into range before it becomes an integer, every loop has a constant
bound, and operands have no side effects (Adder evaluates a binary operator's
right operand first). The C side computes the same thing on `uint64_t` words.

It also steers around behaviour every lane shares but LANGUAGE.md does not
state (these are questions for the language owner, not fuzzer findings):

* local arrays and classes are not zero-initialised by any lane, though
  LANGUAGE.md says they are: the program clears them itself;
* the result of unary `-`/`~` and of a conditional expression has no
  signedness: `-a >> 1` shifts logically and `(-a) / (-b)` divides unsigned
  even for signed `a`, `b`; such results are wrapped in `cast[T]`;
* two operator results are compared signed even when unsigned
  (`(u1 - u2) < (u3 - u4)`); comparison operands are cast;
* a function does not narrow its result to the declared type
  (`-> uint16` returning 90000 gives 90000), and the seed re-extends a
  signed narrow call result where it is cast wider; returns are cast;
* the seed and the native backend convert every integer to float as signed
  (a uint64 of 2^63 or more becomes negative) and a float of 2^63 or more
  to uint64 as 2^63; feature `u64float`, off in profile `seed`.

## Files

* `gen.py` — the generator (Adder and C side by side).
* `run.py` — the lanes and the comparison.
* `reduce.py` — the shrinker.
* `rt_thumb.c` — `_start`, `sys_write` and the EABI helpers for a
  thumbv7em program under qemu-arm (also used by `scripts/test_llvm_exec.sh`).

Bugs this found are pinned by `scripts/test_llvm_exec.sh` (fixtures in
`tests/llvm_exec/`).
