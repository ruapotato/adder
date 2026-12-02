#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 David Hamner
"""tests/fuzz/difftest/reduce.py -- shrink a program on which two lanes
disagree, by deleting lines and indented blocks while they still disagree.

  python3 tests/fuzz/difftest/reduce.py build/difftest/s1084/p.ad seed llvm
  python3 tests/fuzz/difftest/reduce.py p.ad seed thumb -o small.ad
  python3 tests/fuzz/difftest/reduce.py p.ad seed llvm --crash "expected 'double'"

"Interesting" = both lanes compile and run the program and their output
differs.  The first lane is taken as the reference; pick
the one the C oracle agreed with.  Lanes are those of run.py (seed, ad,
adopt, llvm, llvm0, thumb).  A deletion that breaks compilation in either
lane is undone, so the result stays a valid program.
"""

import argparse
import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run  # noqa: E402


CRASH_RE = None


def outcome(src, lane, work):
    d = Path(tempfile.mkdtemp(dir=work))
    try:
        (d / "p.ad").write_text(src)
        r = run.LANE_FN[lane](d)
        if r.kind in ("crash", "runfail"):
            return r.kind, r.detail
        return r.kind, r.out
    finally:
        shutil.rmtree(d, ignore_errors=True)


def interesting(src, a, b, work):
    if CRASH_RE is not None:
        # `--crash RE`: lane b crashes with a message matching RE, lane a
        # (the reference) still compiles and runs the program
        kb, ob = outcome(src, b, work)
        if kb not in ("crash", "runfail") or not re.search(CRASH_RE, ob):
            return False
        return outcome(src, a, work)[0] == "ok"
    ka, oa = outcome(src, a, work)
    if ka != "ok":
        return False
    kb, ob = outcome(src, b, work)
    return kb == "ok" and oa != ob


# The generator clears every local aggregate right after its declaration (no
# lane zeroes them); deleting a clearing line would make the program read
# garbage, so such lines are kept.
ZEROING = re.compile(r"^\s+[A-Za-z_]\w*(\[\d+\])*(\.\w+(\[\d+\])*)* = "
                     r"(cast\[\w+\]\(0(\.0)?\)|0\.0)$")


def block_end(lines, i):
    """Index past the indented block that line i heads (or i + 1)."""
    ind = len(lines[i]) - len(lines[i].lstrip())
    j = i + 1
    if not lines[i].rstrip().endswith(":") and lines[i].strip() != "do:":
        return j
    while j < len(lines) and (not lines[j].strip() or
                              len(lines[j]) - len(lines[j].lstrip()) > ind):
        j += 1
    # `do:` ... `while c` belongs together
    if lines[i].strip() == "do:" and j < len(lines) and lines[j].strip().startswith("while "):
        j += 1
    return j


def reduce(src, a, b, work):
    lines = src.splitlines()
    changed = True
    while changed:
        changed = False
        i = len(lines) - 1
        while i >= 0:
            if not lines[i].strip() or lines[i].startswith("    return ") or ZEROING.match(lines[i]):
                # keep blank lines and each function's final return (a
                # function that falls off its end returns garbage)
                i -= 1
                continue
            j = block_end(lines, i)
            cand = lines[:i] + lines[j:]
            if interesting("\n".join(cand) + "\n", a, b, work):
                lines = cand
                changed = True
                print(f"  {len(lines)} lines", file=sys.stderr, flush=True)
            i -= 1
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src")
    ap.add_argument("ref_lane")
    ap.add_argument("lane")
    ap.add_argument("-o", "--out")
    ap.add_argument("--crash", metavar="RE",
                    help="reduce a crash (or a run failure: signal, timeout) of LANE whose message matches RE")
    args = ap.parse_args()
    global CRASH_RE
    CRASH_RE = args.crash
    work = run.REPO / "build" / "difftest_reduce"
    work.mkdir(parents=True, exist_ok=True)
    src = Path(args.src).read_text()
    if not interesting(src, args.ref_lane, args.lane, work):
        print("not interesting: the lanes agree (or one does not run it)", file=sys.stderr)
        return 1
    small = reduce(src, args.ref_lane, args.lane, work)
    out = Path(args.out) if args.out else Path(args.src).with_suffix(".min.ad")
    out.write_text(small)
    print(f"wrote {out} ({len(small.splitlines())} lines)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
