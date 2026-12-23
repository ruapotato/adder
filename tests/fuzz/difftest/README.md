<!-- SPDX-License-Identifier: GPL-3.0-or-later -->
<!-- Copyright (C) 2026 David Hamner -->
# Differential fuzzer: every Adder lane against a C oracle

`gen.py` writes random, well-defined Adder programs together with the same
program in C. `run.py` builds each one every way Adder can be built, runs it,
and compares each output with the C version built by clang at -O0:

| lane | what | rules |
|--|--|--|
| `seed` | the Python seed, `x86_64-linux`, run on the host | frozen |
| `ad`, `adopt` | the self-hosted native backend (codegen.ad), `--opt` off / on, through `../ad_codegen_host.py` | frozen |
| `llvm`, `llvm0` | `host_ac --backend=llvm`, clang `-O2` / `-O0`, x86_64, run on the host | current |
| `thumb` | `host_ac --backend=llvm --target=thumbv7em-none-eabihf`, clang `-O2`, linked with `rt_thumb.c`, run under `qemu-arm -cpu cortex-m7` | current |
| `thumbz` | the same at `-Oz`: `host_ac -Oz` (every function `minsize optsize`), clang `-Oz` | current |
| `adderc`, `adderc32` | adderc built for the PC (`scripts/adderc_host.sh`; `$ADDERC`), writing a Linux ARM program itself (`--linux`), run under `qemu-arm -cpu cortex-m7`; `adderc32` with `--fp32` | current |

Adder has two sets of integer rules (LANGUAGE.md "Signedness of
operations" and "The frozen bootstrap"), so there are two C oracles for the
one Adder text: the `current` one (`p.c`: integer promotion, 32-bit
operations wrap at 32 bits, operands of a comparison or division converted
to the common type) and the `frozen` one (`p_frozen.c`: the rules of before
2026-12-07, every operation on the 64-bit words). Each lane is compared with
the oracle of its rule set, and only the oracles the chosen lanes need are
built. (Until 2026-12-14 there was only the frozen oracle, so the lanes that
follow LANGUAGE.md failed on correct output.)

A lane that refuses a program with a clean error counts as `reject`. A lane
that crashes, hangs, emits IR clang refuses, or prints something else is a
failure, and the case is kept in the output directory (`p.ad`, `p.c` and/or
`p_frozen.c`, one `out.<lane>.txt` per lane; the oracles' are `out.c.txt`
and `out.cfrozen.txt`). Every printed line carries the id of the print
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
python3 tests/fuzz/difftest/run.py --emit-c 1234               # print the C oracle (current rules)
python3 tests/fuzz/difftest/run.py --emit-c 1234 --rules frozen  # the frozen lanes' oracle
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
  `for`, no float32 globals or local float arrays). With it
  the LLVM and thumbv7em lanes compile every program.
* `seed` — empty now (it used to avoid a uint64 <-> float limit of the seed
  and the native backend, since fixed); kept for old command lines.
* `native` — closer to the native backend's subset (it still refuses most
  programs; its subset is narrow).

A good everyday run: `--profile llvm --lanes seed,llvm,thumb,ad,adopt`.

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
docs/cortex_m7.md): every integer is held in a 64-bit word, loads extend by
the declared type, stores and casts truncate, and a narrow result is cut to
the declared type at `return`. Divisors are never 0 or -1 under a minimum
(under either rule set), shift counts are 0..63, a float is clamped into
range before it becomes an integer, every loop has a constant bound, and
operands have no side effects (Adder evaluates a binary operator's right
operand first). The C side computes the same thing on `uint64_t` words.

What an operator does with those words depends on the rule set
(`gen.Program(seed, features, size, rules)`, `rules` = `"current"` or
`"frozen"`; `render_both()` gives the Adder text and both C texts). The
random draws do not depend on it, so the Adder text is the same.

* **frozen** (lanes `seed`, `ad`, `adopt`): arithmetic is 64-bit and wraps;
  `/ % >> < <= > >=` are signed or unsigned by the common type of the
  operands' declared types (`-x`, `~x` and `x >> n` have x's type, `a op b`
  and `a if c else b` the common type of a and b; `gen.common_type`).
* **current** (every other lane): LANGUAGE.md "Signedness of operations".
  The generator tracks the static type of every expression (`E.st`: the
  declared type of a load, call or cast; *untyped* for literals; the
  promoted or common type of an operator's operands) and the oracle holds
  each value extended from that type. `+ - * & | ^` are done in the common
  type of the promoted operands and a 32-bit result is cut to 32 bits and
  extended again; `/ // %` and the comparisons (`==` `!=` too, and each link
  of a chained one) first convert both operands to that type, which also
  says signed or unsigned; `-x`, `~x`, `x << n`, `x >> n` are done in the
  promoted type of x; `a if c else b` converts the chosen arm to the common
  type; `t /= v`, `t %= v` are `t = t op v` in the common type, cut to t; an
  integer becomes a float signed or unsigned by its type under these rules
  (a `uint8` operator result is an `int32`).

One thing the current oracle models that LANGUAGE.md does not say: a shift
of a 32-bit left operand by 32..63 (the generator's counts are 0..63 for
every type). The lanes all do the shift on the 64-bit word of the properly
extended left operand and cut the result to the type, so `u32 << 40` is 0,
`u32 >> 40` is 0 and `i32 >> 40` is 0 or -1; the oracle does the same. This
is "what the lanes do", not a rule of the language.

The generator's literals fit the type they take (LANGUAGE.md "A literal must
be representable in the type it takes"): a bare literal is 0 .. 2^31 - 1 and
inside the range of the type it stands for, so the LLVM lane's refusal
(reason 32) does not trigger.

The `mixsign` feature mixes two integer types in `/ % >> < <= > >=` and
`/= %=`; `arrinit` initialises local arrays from lists (the rest is
zero); `fnptr` has main call about a third of its calls through a
`Fn[...]` pointer (its own random draws: the program is otherwise the one
without it; off in the native profile); unary and conditional results and operator results are used
unwrapped, returns are mostly not cast, and float places get `op=` with
a value of either float width.

Locals are not initialised (LANGUAGE.md, as in C), so the program clears a
local array or class itself before it reads one.

## Files

* `gen.py` — the generator (Adder and C side by side).
* `run.py` — the lanes and the comparison.
* `reduce.py` — the shrinker.
* `rt_thumb.c` — `_start`, `sys_write` and the EABI helpers for a
  thumbv7em program under qemu-arm (also used by `scripts/test_llvm_exec.sh`).

Bugs this found are pinned by `scripts/test_llvm_exec.sh` (fixtures in
`tests/llvm_exec/`).
