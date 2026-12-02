#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 David Hamner
"""tests/fuzz/difftest/parsefuzz.py -- feed broken programs to the compilers.

Each case is a generated program (gen.py) mangled at the character, token or
line level: deletions, duplications, swapped lines, stray tokens, odd
indentation, truncation, long literals, deep nesting.  Every compiler must
answer with a diagnostic and a nonzero exit, or compile it -- never crash
(signal, Python traceback) and never hang.

  python3 tests/fuzz/difftest/parsefuzz.py --seed 1 --count 300 -j 4
  python3 tests/fuzz/difftest/parsefuzz.py --one 17     # keep the case
  python3 tests/fuzz/difftest/parsefuzz.py --corpus tests --count 300   # mangle real code

Compilers: host_ac native (`ad`), host_ac --backend=llvm for x86_64 and
thumbv7em (`llvm`, `thumb`), and the seed (`seed`).
"""

import argparse
import os
import random
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gen  # noqa: E402
import run  # noqa: E402

TOKENS = ["(", ")", "[", "]", ":", ",", "=", "==", "+", "-", "*", "/", "%", "<<", ">>",
          "def", "class", "if", "else", "elif", "while", "do", "for", "in", "return",
          "cast", "Ptr", "Array", "int32", "uint8", "float64", "not", "and", "or",
          "0x", "1e", "9P", "1.", ".5", "'", '"', "\\", "#", "\t", "    ", "\n",
          "pass", "break", "continue", "extern", "import", "from", "match", "case",
          "@", "$", "?", "!", "->", ":=", "lambda", "yield", "99999999999999999999999",
          "0b2", "0o9", "1_", "_1", "\x00", "\xff", "é"]


def mangle(src, r):
    lines = src.splitlines()
    for _ in range(r.randint(1, 4)):
        k = r.random()
        if not lines:
            break
        i = r.randrange(len(lines))
        if k < 0.15:
            del lines[i]
        elif k < 0.25:
            lines.insert(i, lines[r.randrange(len(lines))])
        elif k < 0.35:
            j = r.randrange(len(lines))
            lines[i], lines[j] = lines[j], lines[i]
        elif k < 0.55:
            ln = lines[i]
            p = r.randint(0, len(ln))
            lines[i] = ln[:p] + r.choice(TOKENS) + ln[p:]
        elif k < 0.65:
            ln = lines[i]
            if ln:
                p = r.randrange(len(ln))
                q = min(len(ln), p + r.randint(1, 6))
                lines[i] = ln[:p] + ln[q:]
        elif k < 0.72:
            lines[i] = " " * r.choice([1, 2, 3, 5, 8, 13]) + lines[i].lstrip()
        elif k < 0.78:
            lines = lines[:i]
            if lines and r.random() < 0.5:
                lines[-1] = lines[-1][:r.randint(0, len(lines[-1]))]
        elif k < 0.84:
            depth = r.randint(50, 3000)
            lines.insert(i, "    x: int64 = " + "(" * depth + "1" + ")" * depth)
        elif k < 0.9:
            lines.insert(i, "    s: Ptr[uint8] = \"" + "a" * r.randint(1, 70000) + "\"")
        else:
            lines.insert(i, "    v: int64 = " + "1" * r.randint(20, 400))
    out = "\n".join(lines)
    if r.random() < 0.1:
        out = out[:r.randint(0, len(out))]
    return out + ("\n" if r.random() < 0.9 else "")


def classify(rc, err, timeout_rc="timeout"):
    if rc == timeout_rc:
        return "hang"
    if isinstance(rc, int) and rc < 0:
        return f"signal {-rc}"
    if "Traceback (most recent call last)" in err:
        return "traceback: " + err.strip().splitlines()[-1][:160]
    return None


CORPUS = []


def check(seed, workroot, keep, corpus=None):
    r = random.Random(seed * 7919 + 1)
    if corpus:
        src = Path(corpus[seed % len(corpus)]).read_text(errors="replace")
    else:
        src, _ = gen.Program(seed, gen.ALL_FEATURES, 0.5).render()
    bad = mangle(src, r)
    d = workroot / f"m{seed}"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "p.ad"
    f.write_bytes(bad.encode("utf-8", "surrogateescape"))
    fails = []
    hac = str(run.HOST_AC)
    for name, cmd, cwd in (
            ("ad", [hac, str(f), str(d / "o.elf")], None),
            ("llvm", [hac, "--backend=llvm", str(f), str(d / "o.ll")], None),
            ("thumb", [hac, "--backend=llvm", "--target=thumbv7em-none-eabihf", str(f), str(d / "o.tl")], None),
            ("seed", [sys.executable, "-m", "compiler.adder", "compile", "--target=x86_64-linux",
                      str(f), "-o", str(d / "o.seed")], str(run.REPO))):
        rc, out, err = run.sh(cmd, 60, cwd=cwd)
        why = classify(rc, err)
        if why:
            fails.append((name, why))
            (d / f"err.{name}.txt").write_text(err[-4000:])
    if not fails and not keep:
        shutil.rmtree(d, ignore_errors=True)
    return seed, fails


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--count", type=int, default=100)
    ap.add_argument("--one", type=int)
    ap.add_argument("-j", "--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 3))
    ap.add_argument("--out", default=str(run.REPO / "build" / "parsefuzz"))
    ap.add_argument("--corpus", help="mangle the .ad files under this directory instead of generated programs")
    args = ap.parse_args()
    corpus = sorted(str(p) for p in Path(args.corpus).rglob("*.ad")) if args.corpus else None
    workroot = Path(args.out)
    workroot.mkdir(parents=True, exist_ok=True)
    seeds = [args.one] if args.one is not None else list(range(args.seed, args.seed + args.count))
    nfail = 0
    with ProcessPoolExecutor(max_workers=args.jobs) as ex:
        for seed, fails in ex.map(check, seeds, [workroot] * len(seeds), [args.one is not None] * len(seeds),
                                  [corpus] * len(seeds)):
            if fails:
                nfail += 1
                print(f"FAIL m{seed}: " + "; ".join(f"{n}: {w}" for n, w in fails), flush=True)
    print(f"{len(seeds)} mangled programs, {nfail} with a crash or hang (cases in {workroot})")
    return 1 if nfail else 0


if __name__ == "__main__":
    sys.exit(main())
