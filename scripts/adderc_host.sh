#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 David Hamner
# scripts/adderc_host.sh [OUTDIR] [-- adderc_concat.py options] -- build `adderc` (the
# compiler that runs on a Hamnix Micro device: adder/adderc/adderc_main.ad,
# ssa_thumb.ad) as a program for this PC: scripts/adderc_concat.py, host_ac's
# LLVM lane for x86-64, clang, scripts/adderc_host_sys.c.  The result,
# OUTDIR/adderc (default build/adderc/adderc), writes the same files as the device's
# adderc; with --linux it writes static Linux ARM programs that qemu-arm runs
# (scripts/test_llvm_exec.sh, lane adderc).  Without --embed options the run-time
# is not carried: such an adderc builds --linux programs only, or Hamnix Micro
# programs with -I pointing at a firmware tree.
set -euo pipefail
PROJ_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-$PROJ_ROOT/build/adderc}"
[ $# -gt 0 ] && shift
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"            # relative to where it was called from
[ "${1:-}" = "--" ] && shift
python3 -I "$PROJ_ROOT/scripts/adderc_concat.py" -o "$OUT/adderc.ad" "$@"
cd "$PROJ_ROOT"
CLANG="${CLANG:-clang}"
HOST_AC="${ADDER_HOST_AC:-build/cutover/host_ac.elf}"
if [ ! -x "$HOST_AC" ]; then
    # shellcheck disable=SC1091
    source scripts/_adder_cc.sh && adder_cc_bootstrap >/dev/null
fi
HOST_AC="$(cd "$(dirname "$HOST_AC")" && pwd)/$(basename "$HOST_AC")"
( cd "$OUT" && "$HOST_AC" --backend=llvm adderc.ad adderc.ll )
"$CLANG" -O2 -w "$OUT/adderc.ll" scripts/adder_llvm_runtime.c scripts/adderc_host_sys.c -o "$OUT/adderc"
