#!/usr/bin/env bash
# scripts/test_compiler_frozen_subset.sh -- the compiler's own sources stay
# where the frozen rules and the current rules give the same result.
#
# The Python seed and the hand-written x86 backend are frozen (David,
# 2026-12-07; README "Three compilers, one language"): they keep the integer
# rules of before that day (every result the 64-bit word, a narrow type's
# signedness kept), and the seed is what builds host_ac from source.  The
# LLVM lane follows the language as it is now (arithmetic in a 32-bit type
# wraps at 32 bits, C's integer promotion).  So compiler/*.ad, and every
# program that is the compiler with another main, must not contain a place
# where the two differ: host_ac's two audits list those places,
#   --wrap-audit     a result cut to 32 bits that meets a 64-bit context, a
#                    `>>` `/` `%` of a 32-bit difference, an operand converted
#                    to the operation's 32-bit type
#   --promote-audit  a comparison, `/`, `%`, `>>` or float conversion whose
#                    signedness promotion changed, a value that may not fit
#                    an int32
# and this test fails on any line either prints.  Write the place so that
# both rule sets agree: an explicit cast (`cast[uint64](a) - cast[uint64](b)`,
# `cast[uint32](c - 48) < 10`).  (What the audits cannot see: a sum or product
# that passes 2^32 and is then compared, shifted or divided as 32 bits.)
set -uo pipefail
PROJ_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJ_ROOT"
TAG="[compiler_frozen_subset]"
# shellcheck disable=SC1091
source scripts/_adder_cc.sh && adder_cc_bootstrap >/dev/null 2>&1 || { echo "$TAG FAIL: bootstrap"; exit 1; }
W=build/frozen_subset; rm -rf "$W"; mkdir -p "$W"
# the compiler with each of its mains (the first is host_ac itself)
MAINS="fused_driver_host_main.ad fused_driver_main.ad adder_cc_driver.ad codegen_ac_driver.ad
       lex_selftest.ad parse_selftest.ad codegen_selftest.ad codegen_bss_selftest.ad codegen_elf_selftest.ad
       ../../tests/fuzz/ad_codegen_dump_driver.ad ../../tests/fuzz/ssa_llvm_dump_driver.ad"
rc=0
for m in $MAINS; do
    n="$(basename "$m" .ad)"
    python3 - "$m" "$W/$n.ad" >"$W/$n.concat.log" 2>&1 <<'PY' || { echo "$TAG FAIL: concat $m: $(tail -1 "$W/$n.concat.log")"; rc=1; continue; }
import sys, importlib.util
spec = importlib.util.spec_from_file_location("ccs", "scripts/concat_compiler_source.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
# (as the host driver: every module, the SSA and LLVM ones too)
m.DRIVER_MAIN = m.HOST_DRIVER_MAIN = sys.argv[1]
raise SystemExit(m.main(["concat", "-o", sys.argv[2], "--with-driver"]))
PY
    if ! build/cutover/host_ac.elf --backend=llvm --wrap-audit --promote-audit "$W/$n.ad" "$W/$n.ll" 2>"$W/$n.audit"; then
        echo "$TAG FAIL: $n does not compile: $(head -c 300 "$W/$n.audit")"; rc=1; continue
    fi
    sites="$(grep -c -E '^\[(wrap|promote)-audit\] .* line=' "$W/$n.audit")"
    if [ "$sites" -ne 0 ]; then
        echo "$TAG FAIL: $n: $sites place(s) where the frozen and the current rules differ:"
        grep -E '^\[(wrap|promote)-audit\] .* line=' "$W/$n.audit" | while read -r l; do
            ln="$(echo "$l" | sed -n 's/.* line=\([0-9]*\).*/\1/p')"
            echo "    $l"
            echo "        $(sed -n "${ln}p" "$W/$n.ad" | sed 's/^ *//')"
        done | head -60
        rc=1
    else
        echo "$TAG   ok: $n ($(grep -E '^\[wrap-audit\] [0-9]' "$W/$n.audit" | sed 's/^\[wrap-audit\] //'))"
    fi
done
if [ "$rc" -eq 0 ]; then echo "$TAG PASS"; else echo "$TAG FAIL"; fi
exit "$rc"
