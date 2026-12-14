#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 David Hamner
# scripts/adderc_bench.sh [OUTDIR] -- adderc's code against the LLVM lane's on
# tests/adderc_bench/bench.ad: the size of the code and the number of
# instructions a run takes (qemu-arm -cpu cortex-m7, one instruction per
# translation block, counted from its execution log).  Both must print the
# same lines.  ADDERC names an adderc already built for the PC (default: built
# here by scripts/adderc_host.sh).
set -uo pipefail
PROJ_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJ_ROOT"
W="${1:-build/adderc_bench}"
mkdir -p "$W"
CLANG="${BENCH_CLANG:-clang}"
HOST_AC="${ADDER_HOST_AC:-build/cutover/host_ac.elf}"
SRC=tests/adderc_bench/bench.ad
TF="--target=thumbv7em-none-eabihf -mcpu=cortex-m7 -mfpu=fpv5-d16 -mfloat-abi=hard -ffreestanding -fno-builtin -w"
if [ -z "${ADDERC:-}" ]; then
    bash scripts/adderc_host.sh "$W/adderc" > "$W/adderc-build.log" 2>&1 || { echo "adderc does not build ($W/adderc-build.log)"; exit 1; }
    ADDERC="$W/adderc/adderc"
fi
count() {   # instructions of a run of $1; its output to $2
    qemu-arm -cpu cortex-m7 -one-insn-per-tb -d exec,nochain -D "$W/trace.fifo" "$1" > "$2" &
    local pid=$!
    grep -c '^Trace' < "$W/trace.fifo"
    wait $pid
}
rm -f "$W/trace.fifo"; mkfifo "$W/trace.fifo"
codesize() { llvm-size "$1" 2>/dev/null | awk 'NR==2 {print $1}'; }
for ol in -O2 -Oz; do
    "$HOST_AC" --backend=llvm --target=thumbv7em-none-eabihf $ol "$SRC" "$W/bench$ol.ll" > "$W/llvm$ol.log" 2>&1 \
        && $CLANG $TF $ol -x ir -c "$W/bench$ol.ll" -o "$W/bench$ol.o" >> "$W/llvm$ol.log" 2>&1 \
        && $CLANG $TF -O2 -c tests/fuzz/difftest/rt_thumb.c -o "$W/rt_thumb.o" >> "$W/llvm$ol.log" 2>&1 \
        && ld.lld -static -e _start "$W/bench$ol.o" "$W/rt_thumb.o" -o "$W/bench$ol.arm" >> "$W/llvm$ol.log" 2>&1 \
        || { echo "the LLVM lane does not build ($W/llvm$ol.log)"; exit 1; }
    n=$(count "$W/bench$ol.arm" "$W/out$ol.txt")
    echo "llvm $ol: text $(codesize "$W/bench$ol.arm") bytes, $n instructions"
done
"$ADDERC" -v --linux "$SRC" -o "$W/bench.adderc" 2> "$W/adderc.log" || { echo "adderc: $(head -3 "$W/adderc.log")"; exit 1; }
n=$(count "$W/bench.adderc" "$W/out.adderc.txt")
echo "adderc:   code $(sed -n 's/.*; code \([0-9]*\),.*/\1/p' "$W/adderc.log") bytes, $n instructions"
rm -f "$W/trace.fifo"
cmp -s "$W/out-O2.txt" "$W/out.adderc.txt" && cmp -s "$W/out-O2.txt" "$W/out-Oz.txt" || { echo "FAIL: the outputs differ"; exit 1; }
echo "outputs identical ($(wc -l < "$W/out-O2.txt") lines)"
