#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 David Hamner
# scripts/test_llvm_exec.sh -- execution regressions: every tests/llvm_exec/*.ad
# is compiled and RUN, and its output compared with the .expected file next
# to it, on each lane named in the program's `# lanes:` line (arguments, if
# given, name the fixtures to run instead of all of them):
#
#   seed   the Python seed, x86_64-linux
#   llvm   host_ac --backend=llvm, clang -O2, x86_64 (host)
#   thumb  host_ac --backend=llvm --target=thumbv7em-none-eabihf, clang -O2,
#          tests/fuzz/difftest/rt_thumb.c, run under qemu-arm -cpu cortex-m7
#          (skipped with a note when qemu-arm or ld.lld is missing)
#   thumbz the same at -Oz (host_ac -Oz: every function `minsize optsize`,
#          clang -Oz); run wherever the thumb lane runs
#   adderc adderc, the compiler that runs on a Hamnix Micro device (its Thumb-2
#          back end ssa_thumb.ad, which writes the program itself), built for
#          the PC by scripts/adderc_host.sh; --linux programs under qemu-arm.
#          Wherever the thumb lane runs.
#   adderc32  the same with --fp32: every float64 operation in software (the
#          prelude's SoftFloat port), as on a Cortex-M4F
#   ad     the self-hosted native backend (codegen.ad), through the host dump
#          harness tests/fuzz/ad_codegen_host.py; `adopt` the same with --opt
#
# The Python seed and the hand-written x86 backend are frozen (David,
# 2026-12-07; README "Three compilers, one language"): they keep the integer
# rules before that day and do not get the later ones (arithmetic in a
# 32-bit type wrapping at 32 bits, C's integer promotion, whatever follows).
# A fixture whose answers depend on a rule they do not have says
#   # rules: current
# in place of a `# lanes:` line and runs on the LLVM lanes only (llvm, thumb,
# thumbz).  Today: c32_wrap, int_promotion, augdiv_call_target, literal_fit*, literal_store*,
# literal_arg*, literal_return*, global_const_expr*,
# signedness_ops, call_fn_var_unsigned, call_not_fn*, undefined_name (thumb),
# import_missing, redecl_*, str_to_int_*.
#
# The fixtures are the reduced cases of bugs found by the differential
# fuzzer (tests/fuzz/difftest).  Exit 0 = all pass, 1 = a failure.
set -uo pipefail
PROJ_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJ_ROOT"
TAG="[llvm-exec]"
CLANG="${BENCH_CLANG:-}"
if [ -z "$CLANG" ]; then
    if command -v clang-19 >/dev/null 2>&1; then CLANG=clang-19; else CLANG=clang; fi
fi
HOST_AC="${ADDER_HOST_AC:-build/cutover/host_ac.elf}"
if [ ! -x "$HOST_AC" ]; then
    # shellcheck disable=SC1091
    source scripts/_adder_cc.sh && adder_cc_bootstrap >/dev/null || { echo "$TAG FAIL: bootstrap"; exit 1; }
fi
W="${LLVM_EXEC_DIR:-build/llvm_exec}"
rm -rf "$W"; mkdir -p "$W"
TF="--target=thumbv7em-none-eabihf -mcpu=cortex-m7 -mfpu=fpv5-d16 -mfloat-abi=hard -ffreestanding -fno-builtin -w"
have_thumb=1
if ! command -v qemu-arm >/dev/null 2>&1 || ! command -v ld.lld >/dev/null 2>&1 \
        || ! $CLANG $TF -O2 -c tests/fuzz/difftest/rt_thumb.c -o "$W/rt_thumb.o" 2>/dev/null; then
    have_thumb=0
    echo "$TAG note: no qemu-arm / ld.lld / ARM clang: thumb lane skipped"
fi
ADDERC=""
if [ "$have_thumb" = 1 ]; then
    if bash scripts/adderc_host.sh "$W/adderc" > "$W/adderc-build.log" 2>&1; then
        ADDERC="$W/adderc/adderc"
    else
        echo "$TAG FAIL: adderc does not build ($W/adderc-build.log)"; tail -5 "$W/adderc-build.log"; exit 1
    fi
fi

fails=0
run_lane() {   # <lane> <src> <base>
    local lane="$1" src="$2" b="$3" out="$3.$1.out"
    case "$lane" in
        seed)
            timeout 120 python3 -m compiler.adder compile --target=x86_64-linux "$src" -o "$b.seed" >"$b.seed.log" 2>&1 \
                || { echo "compile failed: $(grep -m1 -i 'error' "$b.seed.log")"; return 1; }
            timeout 20 "$b.seed" >"$out" 2>&1 ;;
        llvm)
            timeout 120 "$HOST_AC" --backend=llvm "$src" "$b.ll" >"$b.llvm.log" 2>&1 \
                || { echo "emit failed: $(head -c 300 "$b.llvm.log")"; return 1; }
            if grep -q '^; BAILED' "$b.ll"; then echo "bailed: $(grep -m1 '^; BAILED' "$b.ll")"; return 1; fi
            $CLANG -O2 -w "$b.ll" scripts/adder_llvm_runtime.c -o "$b.llvm" >>"$b.llvm.log" 2>&1 \
                || { echo "clang failed: $(grep -m1 error "$b.llvm.log")"; return 1; }
            timeout 20 "$b.llvm" >"$out" 2>&1 ;;
        adderc|adderc32)
            local f32=""; [ "$lane" = adderc32 ] && f32=--fp32
            timeout 120 "$ADDERC" $f32 --linux "$src" -o "$b.$lane" >"$b.$lane.log" 2>&1 \
                || { echo "adderc failed: $(head -c 300 "$b.$lane.log")"; return 1; }
            timeout 20 qemu-arm -cpu cortex-m7 "$b.$lane" >"$out" 2>&1 ;;
        ad|adopt)
            timeout 300 python3 - "$src" "$lane" "$b" >"$out" 2>"$b.$lane.log" <<'PY' || { echo "native lane: $(tail -c 300 "$b.$lane.log")"; return 1; }
import sys
from pathlib import Path
sys.path.insert(0, "tests/fuzz")
import ad_codegen_host as h
src, lane, base = sys.argv[1], sys.argv[2], sys.argv[3]
h.build_driver()
r = h.run_through_codegen_ad(0, Path(src).read_text(), Path(base + "." + lane + ".d"), opt=(lane == "adopt"))
if r.kind != "ok":
    sys.stderr.write(f"{r.kind}: {r.detail}\n")
    sys.exit(1)
sys.stdout.write((r.stdout + "\n" if r.stdout else "") + f"exit {r.exit}\n")
PY
            return 0 ;;
        thumb|thumbz)
            local ol=-O2; [ "$lane" = thumbz ] && ol=-Oz
            local tb="$b.$lane"
            timeout 120 "$HOST_AC" --backend=llvm --target=thumbv7em-none-eabihf $ol "$src" "$tb.tl" >"$tb.log" 2>&1 \
                || { echo "emit failed: $(head -c 300 "$tb.log")"; return 1; }
            $CLANG $TF $ol -x ir -c "$tb.tl" -o "$tb.to" >>"$tb.log" 2>&1 \
                || { echo "clang failed: $(grep -m1 error "$tb.log")"; return 1; }
            ld.lld -static -e _start "$tb.to" "$W/rt_thumb.o" -o "$tb.arm" >>"$tb.log" 2>&1 \
                || { echo "link failed: $(head -c 300 "$tb.log")"; return 1; }
            timeout 20 qemu-arm -cpu cortex-m7 "$tb.arm" >"$out" 2>&1 ;;
    esac
    local rc=$?
    echo "exit $rc" >>"$out"
    return 0
}

# Arguments, if any, name the fixtures to run (default: all of them).
if [ $# -gt 0 ]; then srcs=("$@"); else srcs=(tests/llvm_exec/*.ad); fi
for src in "${srcs[@]}"; do
    name="$(basename "$src" .ad)"
    exp="${src%.ad}.expected"
    lanes="$(sed -n 's/^# lanes: *//p' "$src" | head -1)"
    [ -n "$lanes" ] || lanes="seed llvm thumb"
    if grep -q '^# rules: current' "$src"; then lanes="llvm thumb"; fi
    lanes="$(echo " $lanes " | sed 's/ thumb / thumb thumbz adderc adderc32 /')"
    # `# expect-error: RE`: every lane must refuse the program with a message
    # matching RE (a construct that used to be miscompiled silently).
    experr="$(sed -n 's/^# expect-error: *//p' "$src" | head -1)"
    for lane in $lanes; do
        if [ "${lane#thumb}" != "$lane" ] && [ "$have_thumb" = 0 ]; then continue; fi
        if [ "${lane#adderc}" != "$lane" ] && [ "$have_thumb" = 0 ]; then continue; fi
        b="$W/$name"
        if [ -n "$experr" ]; then
            if why="$(run_lane "$lane" "$src" "$b")"; then
                echo "$TAG   FAIL: $name [$lane]: compiled, but must be refused"; fails=$((fails+1))
            elif echo "$why" | grep -Eq -- "$experr"; then
                echo "$TAG   ok: $name [$lane] refused"
            else
                echo "$TAG   FAIL: $name [$lane]: refused, but not with /$experr/: $why"; fails=$((fails+1))
            fi
            continue
        fi
        if ! why="$(run_lane "$lane" "$src" "$b")"; then
            echo "$TAG   FAIL: $name [$lane]: $why"; fails=$((fails+1)); continue
        fi
        if cmp -s "$b.$lane.out" "$exp"; then
            echo "$TAG   ok: $name [$lane]"
        else
            echo "$TAG   FAIL: $name [$lane]: output differs from $exp:"
            diff "$exp" "$b.$lane.out" | head -10 | sed 's/^/        /'
            fails=$((fails+1))
        fi
    done
done
if [ "$fails" -eq 0 ]; then echo "$TAG PASS"; exit 0; fi
echo "$TAG $fails failure(s)"; exit 1
