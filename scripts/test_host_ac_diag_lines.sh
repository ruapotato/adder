#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 David Hamner
# scripts/test_host_ac_diag_lines.sh -- host_ac names the FILE and its own
# LINE of a diagnostic, not only the line of the merged import closure.
#
# WHY THIS GATE EXISTS: host_ac merges a program's import closure into one
# stream (imported modules first) before it lexes, parses and generates
# code, and every diagnostic gave the line of that MERGED stream: a global
# initialised from another constant at line 62 of a firmware program was
# reported as "line=114" (the board module it imported is 53 lines long);
# finding it took a bisection of the program.  The driver now records
# where each file begins in the merged stream and which of its lines (the
# import lines) the merge dropped, and appends " (FILE:LINE)" to the lex,
# parse and code-generation failures; "line=N" stays as it was for tools
# that read it.
#
# Cases: an error after an import (the offset of a 50-line module), with no
# import, after an import in the middle of the file (a dropped line between
# the file's start and the error), a parse error, the native backend's
# report, the LLVM lane's.
set -uo pipefail
PROJ_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJ_ROOT"
TAG="[diag-lines]"
HOST_AC="${ADDER_HOST_AC:-build/cutover/host_ac.elf}"
if [ ! -x "$HOST_AC" ]; then
    # shellcheck disable=SC1091
    source scripts/_adder_cc.sh && adder_cc_bootstrap >/dev/null || { echo "$TAG FAIL: bootstrap"; exit 1; }
fi
HOST_AC="$(cd "$(dirname "$HOST_AC")" && pwd)/$(basename "$HOST_AC")"
W="$(mktemp -d)"
trap 'rm -rf "$W"' EXIT
mkdir -p "$W/m"
python3 - "$W" <<'PY'
import sys, os
w = sys.argv[1]
# (a global's initialiser that is no constant expression: a call.  Until
# 2026-12-08 a name was one such, `Y: uint32 = X`; now that is folded.)
KF = "\n\ndef kf() -> uint32:\n    return 4\n"
open(os.path.join(w, "m/consts.ad"), "w").write("".join("# line %d\n" % i for i in range(1, 50)) + "K: uint32 = 4\n")
open(os.path.join(w, "a.ad"), "w").write("from m.consts import K\n\n\nX: uint32 = kf()\n\n\ndef main() -> int32:\n    return cast[int32](X)\n" + KF)
open(os.path.join(w, "b.ad"), "w").write("\n\n\nX: uint32 = 4\nY: uint32 = kf()\n\n\ndef main() -> int32:\n    return cast[int32](Y)\n" + KF)
open(os.path.join(w, "c.ad"), "w").write("from m.consts import K\n\n\ndef f() -> int32:\n    return 1\n\nfrom m.consts import K\n\nX: uint32 = 4\nY: uint32 = kf()\n\n\ndef main() -> int32:\n    return cast[int32](Y)\n" + KF)
open(os.path.join(w, "d.ad"), "w").write("from m.consts import K\n\n\ndef main() -> int32:\n    x: int32 = (\n    return 0\n")
PY
fails=0
n=0
check() {   # check <file> <expected text> <host_ac args...>
    local f="$1" want="$2"; shift 2
    n=$((n+1))
    local out
    out="$(cd "$W" && "$HOST_AC" "$@" "$f" /dev/null 2>&1)"
    if echo "$out" | grep -qF -- "$want"; then
        echo "$TAG ok: $f: $want"
    else
        echo "$TAG FAIL: $f: want '$want', got: $out"
        fails=$((fails+1))
    fi
}
check a.ad "line=53 (a.ad:4)" --backend=llvm --target=thumbv7em-none-eabihf
check a.ad "line=53 (a.ad:4)"
check b.ad "line=5 (b.ad:5)" --backend=llvm
check c.ad "line=58 (c.ad:10)" --backend=llvm
check d.ad "parse error at line 55 (d.ad:6)"
check d.ad "parse error at line 55 (d.ad:6)" --backend=llvm
if [ $fails -eq 0 ]; then
    echo "$TAG PASS: $n diagnostics name their file and line"
    exit 0
fi
echo "$TAG FAIL: $fails of $n"
exit 1
