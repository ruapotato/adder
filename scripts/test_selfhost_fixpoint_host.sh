#!/usr/bin/env bash
# scripts/test_selfhost_fixpoint_host.sh -- the bootstrap's fixed point, on
# the host (no QEMU):
#
#   stage1 = build/cutover/host_ac.elf, the compiler built by the Python seed
#   n1     = stage1's native compile of the compiler (a Hamnix user ELF);
#            scripts/_host_ac_linux_elf.py makes it run on Linux: stage2
#   n2     = stage2's compile of the compiler; stage3 the same way; n3
#
# n1 == n2: the seed-built and the self-built compiler write the same bytes,
# so the seed and the native backend gave the compiler's own source the same
# meaning.  n2 == n3: the fixed point.  The LLVM IR the two write for the
# compiler is compared too (the lane every shipped binary is built with).
# --check-bounds: also build the compiler with the seed's bounds checks and
# have it compile itself on both lanes (an out-of-bounds table write traps).
set -uo pipefail
PROJ_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJ_ROOT"
TAG="[selfhost-fixpoint]"
# shellcheck disable=SC1091
source scripts/_adder_cc.sh && adder_cc_bootstrap >/dev/null 2>&1 || { echo "$TAG FAIL: bootstrap"; exit 1; }
W=build/selfhost_fixpoint; rm -rf "$W"; mkdir -p "$W"
S=build/cutover/host_compiler.ad
rc=0
stage() {   # <compiler> <out.elf> <next stage>
    "$1" "$S" "$2" 2>"$2.log" || { echo "$TAG FAIL: $1 cannot compile the compiler: $(head -c 200 "$2.log")"; exit 1; }
    python3 scripts/_host_ac_linux_elf.py "$2" "$3" && chmod +x "$3"
}
stage build/cutover/host_ac.elf "$W/n1.elf" "$W/stage2"
stage "$W/stage2" "$W/n2.elf" "$W/stage3"
stage "$W/stage3" "$W/n3.elf" "$W/stage4"
if cmp -s "$W/n1.elf" "$W/n2.elf"; then echo "$TAG   ok: seed-built and self-built compiler write the same image"
else echo "$TAG   FAIL: the seed-built and the self-built compiler differ"; rc=1; fi
if cmp -s "$W/n2.elf" "$W/n3.elf"; then echo "$TAG   ok: fixed point (stage2 == stage3)"
else echo "$TAG   FAIL: no fixed point"; rc=1; fi
if build/cutover/host_ac.elf --backend=llvm "$S" "$W/l1.ll" 2>/dev/null && "$W/stage2" --backend=llvm "$S" "$W/l2.ll" 2>/dev/null \
        && cmp -s "$W/l1.ll" "$W/l2.ll"; then echo "$TAG   ok: the same LLVM IR from both"
else echo "$TAG   FAIL: the LLVM IR of the seed-built and the self-built compiler differs"; rc=1; fi
if [ "${1:-}" = "--check-bounds" ]; then
    if python3 -m compiler.adder compile --target=x86_64-linux --check-bounds "$S" -o "$W/ac_bounds" >"$W/b.log" 2>&1 \
            && "$W/ac_bounds" "$S" "$W/b.elf" 2>>"$W/b.log" && "$W/ac_bounds" --backend=llvm "$S" "$W/b.ll" 2>>"$W/b.log" \
            && cmp -s "$W/b.ll" "$W/l1.ll"; then echo "$TAG   ok: no out-of-bounds table index compiling itself"
    else echo "$TAG   FAIL: bounds-checked compiler: $(grep -m1 bounds "$W/b.log")"; rc=1; fi
fi
if [ "$rc" -eq 0 ]; then echo "$TAG PASS"; else echo "$TAG FAIL"; fi
exit "$rc"
