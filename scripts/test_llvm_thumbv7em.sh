#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 David Hamner
# scripts/test_llvm_thumbv7em.sh — regression test for the LLVM lane's
# thumbv7em-none-eabihf (ARM Cortex-M7, bare metal) target and for `volatile`.
#
# Needs: a bootstrapped build/cutover/host_ac.elf (bootstrapped here if
# missing) and a clang with the ARM backend.  No emulator, no linker: it
# inspects the emitted LLVM IR, the IR after clang -O2, and the disassembly.
# Running code is covered by the firmware's own `make test` under QEMU.
#
# Exit 0 = all assertions hold; 1 = a failure; 77 = skipped (no ARM clang).
set -uo pipefail
PROJ_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJ_ROOT"
TAG="[llvm-thumbv7em]"
CLANG="${BENCH_CLANG:-}"
if [ -z "$CLANG" ]; then
    if command -v clang-19 >/dev/null 2>&1; then CLANG=clang-19; else CLANG=clang; fi
fi
OBJDUMP="${OBJDUMP:-llvm-objdump}"
command -v "$OBJDUMP" >/dev/null 2>&1 || OBJDUMP=llvm-objdump-19
HOST_AC="${ADDER_HOST_AC:-build/cutover/host_ac.elf}"
if [ ! -x "$HOST_AC" ]; then
    # shellcheck disable=SC1091
    source scripts/_adder_cc.sh && adder_cc_bootstrap >/dev/null || { echo "$TAG FAIL: bootstrap"; exit 1; }
fi
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
TRIPLE=thumbv7em-none-eabihf
CF="--target=$TRIPLE -mcpu=cortex-m7 -mfpu=fpv5-d16 -mfloat-abi=hard -ffreestanding -Wno-override-module"
if ! echo 'void f(void){}' | "$CLANG" $CF -x c -c - -o "$T/probe.o" 2>/dev/null; then
    echo "$TAG SKIP: $CLANG cannot target $TRIPLE"; exit 77
fi

fails=0
ok()   { echo "$TAG   ok: $1"; }
bad()  { echo "$TAG   FAIL: $1"; fails=$((fails+1)); }
expect_eq() { if [ "$2" = "$3" ]; then ok "$1 ($2)"; else bad "$1: got '$2', want '$3'"; fi; }

# count <file.ll> <function> <regex>: lines matching regex inside @function.
count() {
    awk -v fn="$2" -v rx="$3" '
        /^define / { infn = (index($0, "@" fn "(") > 0) }
        infn && $0 ~ rx { n++ }
        /^}/ { infn = 0 }
        END { print n + 0 }' "$1"
}
# insns <file.dis> <function> <regex>: instructions matching regex in <function>.
insns() {
    awk -v fn="<$2>:" -v rx="$3" '
        /^[0-9a-f]+ <.*>:$/ { infn = ($2 == fn) }
        infn && $0 ~ rx { n++ }
        END { print n + 0 }' "$1"
}

echo "$TAG (1) target selection"
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/abi.ad "$T/abi.ll" 2>"$T/err" \
    || { bad "abi.ad does not compile for $TRIPLE: $(cat "$T/err")"; }
expect_eq "triple line" "$(grep -c '^target triple = "thumbv7em-none-eabihf"$' "$T/abi.ll")" 1
expect_eq "datalayout line" "$(grep -c '^target datalayout = "e-m:e-p:32:32-Fi8-i64:64-v128:64:128-a:0:32-n32-S64"$' "$T/abi.ll")" 1
"$HOST_AC" --backend=llvm --target=cortex-m7 tests/thumbv7em/abi.ad "$T/abi2.ll" 2>/dev/null
if cmp -s "$T/abi.ll" "$T/abi2.ll"; then ok "--target=cortex-m7 is an alias"; else bad "--target=cortex-m7 differs"; fi
for badt in riscv64 thumbv7em thumbv7em-none-eabihfx armv7 x86_64 ""; do
    rm -f "$T/bad.ll"
    "$HOST_AC" --backend=llvm "--target=$badt" tests/thumbv7em/abi.ad "$T/bad.ll" 2>"$T/err"; rc=$?
    if [ $rc -ne 0 ] && [ ! -e "$T/bad.ll" ] && grep -q "unknown target" "$T/err"; then
        ok "--target=$badt rejected (exit $rc, no output file)"
    else
        bad "--target=$badt was not rejected (exit $rc)"
    fi
done
rm -f "$T/bad.elf"
"$HOST_AC" --target=$TRIPLE tests/thumbv7em/abi.ad "$T/bad.elf" 2>"$T/err"; rc=$?
if [ $rc -ne 0 ] && [ ! -e "$T/bad.elf" ]; then ok "thumbv7em without --backend=llvm rejected"; else bad "thumbv7em on the native lane accepted"; fi
# The two existing LLVM targets keep their header exactly (no datalayout).
"$HOST_AC" --backend=llvm tests/thumbv7em/abi.ad "$T/x86.ll" 2>/dev/null
expect_eq "x86_64 header" "$(head -1 "$T/x86.ll")" 'target triple = "x86_64-pc-linux-gnu"'
"$HOST_AC" --backend=llvm --target=aarch64 tests/thumbv7em/abi.ad "$T/a64.ll" 2>/dev/null
expect_eq "aarch64 header" "$(head -1 "$T/a64.ll")" 'target triple = "aarch64-unknown-linux-gnu"'
expect_eq "x86_64/aarch64 emit no datalayout" "$(cat "$T/x86.ll" "$T/a64.ll" | grep -c datalayout)" 0
expect_eq "x86_64 globals stay align 1" "$(grep -c '^@g_.*align 1$' "$T/x86.ll")" 7

echo "$TAG (1b) --ropi: no absolute address of code or read-only data in data"
# A global Ptr initialised with a string literal is an R_ARM_ABS32 into
# .rodata, wrong in a program that runs in place from flash (ROPI/RWPI).
rm -f "$T/ropi.ll"
"$HOST_AC" --backend=llvm --target=$TRIPLE --ropi tests/thumbv7em/strglobal.ad "$T/ropi.ll" 2>"$T/err"; rc=$?
if [ $rc -ne 0 ] && grep -q -- "--ropi: a global Ptr cannot be initialised with a string literal" "$T/err"; then
    ok "strglobal.ad refused under --ropi"
else
    bad "strglobal.ad under --ropi: exit $rc, stderr: $(cat "$T/err")"
fi
"$HOST_AC" --backend=llvm --target=$TRIPLE --ropi tests/thumbv7em/abi.ad "$T/ropi_abi.ll" 2>"$T/err" \
    && ok "abi.ad still compiles under --ropi" || bad "abi.ad under --ropi: $(cat "$T/err")"

echo "$TAG (2) constructs that must be compile errors on bare metal"
for neg in "neg_syscall:__syscallN" "neg_percpu:Percpu" "neg_bail:outside the LLVM-lane subset"; do
    f="${neg%%:*}"; msg="${neg#*:}"
    rm -f "$T/neg.ll"
    "$HOST_AC" --backend=llvm --target=$TRIPLE "tests/thumbv7em/$f.ad" "$T/neg.ll" 2>"$T/err"; rc=$?
    if [ $rc -ne 0 ] && [ ! -e "$T/neg.ll" ] && grep -q -- "$msg" "$T/err"; then
        ok "$f: $(sed 's/^\[host_ac\] //' "$T/err")"
    else
        bad "$f: exit $rc, stderr: $(cat "$T/err")"
    fi
    "$HOST_AC" --backend=llvm "tests/thumbv7em/$f.ad" "$T/neg_x86.ll" 2>/dev/null \
        && ok "$f: still accepted for x86_64" || bad "$f: x86_64 lane now rejects it"
done

echo "$TAG (3) 32-bit correctness of the emitted module"
expect_eq "u8 global align"  "$(grep -c '^@g_u8 = .*\[1 x i8\].*align 1$' "$T/abi.ll")" 1
expect_eq "u16 global align" "$(grep -c '^@g_u16 = .*\[2 x i8\].*align 2$' "$T/abi.ll")" 1
expect_eq "u32 global align" "$(grep -c '^@g_u32 = .*\[4 x i8\].*align 4$' "$T/abi.ll")" 1
expect_eq "u64 global align" "$(grep -c '^@g_u64 = .*\[8 x i8\].*align 8$' "$T/abi.ll")" 1
expect_eq "f64 global align" "$(grep -c '^@g_f64 = .*\[8 x i8\].*align 8$' "$T/abi.ll")" 1
expect_eq "struct global is 24 bytes, align 8" "$(grep -c '^@g_pair = .*\[24 x i8\].*align 8$' "$T/abi.ll")" 1
expect_eq "every alloca is aligned" "$(grep -c 'alloca \[[0-9]* x i8\]$' "$T/abi.ll")" 0
expect_eq "every define is nounwind no-builtins" "$(grep '^define ' "$T/abi.ll" | grep -vc 'noredzone nounwind "no-builtins" {$')" 0
expect_eq "extern keeps i64 slots" "$(grep -c '^declare i64 @ext3(i64, i64, i64)$' "$T/abi.ll")" 1
expect_eq "inline asm clobber list" "$(grep -c 'asm sideeffect "cpsid i", "~{r0},~{r1},~{r2},~{r3},~{r12},~{lr},~{memory},~{cc}"()' "$T/abi.ll")" 1
expect_eq "u32 -> f64 converts from i32" "$(count "$T/abi.ll" u32_to_f64 'uitofp i32')" 1
expect_eq "i32 -> f64 converts from i32" "$(count "$T/abi.ll" i32_to_f64 'sitofp i32')" 1
expect_eq "u64 -> f64 stays i64 (unsigned)" "$(count "$T/abi.ll" u64_to_f64 'uitofp i64')" 1
expect_eq "float struct field loads as double" "$(count "$T/abi.ll" pair_weight 'load double')" 2
if "$CLANG" $CF -O2 -c "$T/abi.ll" -o "$T/abi.o" 2>"$T/err"; then ok "clang -O2 accepts the module"; else bad "clang rejects abi.ll: $(head -3 "$T/err")"; fi
"$OBJDUMP" -d --mcpu=cortex-m7 --no-show-raw-insn "$T/abi.o" > "$T/abi.dis"
"$OBJDUMP" -r "$T/abi.o" > "$T/abi.rel"
expect_eq "u32 -> f64 is one vcvt, no libcall" "$(insns "$T/abi.dis" u32_to_f64 'vcvt')/$(insns "$T/abi.dis" u32_to_f64 '\tbl?\t.*aeabi')" "1/0"
expect_eq "copy loop is not turned into memcpy" "$(grep -c 'memcpy' "$T/abi.rel")" 0
expect_eq "no unwind tables requested" "$(grep -c 'aeabi_unwind' "$T/abi.rel")" 0
for m in 'cpsid i' 'cpsie i' 'wfi' 'svc\t#0x7' 'bkpt\t#0x1' 'mrs\tr0, primask' 'msr\tbasepri, r0' 'mrs\tr1, control' 'isb'; do
    expect_eq "asm_forms contains $(printf '%b' "$m" | tr '\t' ' ')" "$(insns "$T/abi.dis" asm_forms "$m")" 1
done
# hard-float ABI: the double result of u32_to_f64 is produced in d0.
expect_eq "float result returned in d0 (hard-float)" "$(insns "$T/abi.dis" u32_to_f64 'd0')" 1

echo "$TAG (4) volatile: emitted IR"
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/volatile.ad "$T/vol.ll" 2>"$T/err" \
    || bad "volatile.ad does not compile: $(cat "$T/err")"
v() { echo "$(count "$T/$1" "$2" 'load volatile')/$(count "$T/$1" "$2" 'store volatile')"; }
expect_eq "vol_cast_rmw3 volatile loads/stores"   "$(v vol.ll vol_cast_rmw3)" "3/3"
expect_eq "plain_cast_rmw3 volatile loads/stores" "$(v vol.ll plain_cast_rmw3)" "0/0"
expect_eq "vol_local_ptr volatile loads/stores"   "$(v vol.ll vol_local_ptr)" "3/3"
expect_eq "vol_deref volatile loads/stores"       "$(v vol.ll vol_deref)" "2/2"
expect_eq "vol_global volatile loads/stores"      "$(v vol.ll vol_global)" "2/2"
expect_eq "vol_field volatile loads/stores"       "$(v vol.ll vol_field)" "4/2"
expect_eq "vol_gptr volatile loads/stores"        "$(v vol.ll vol_gptr)" "2/2"
expect_eq "volatile accesses keep the declared width" "$(grep -c 'volatile i64' "$T/vol.ll")" 0
expect_eq "sizeof(Regs)*100 + sizeof(volatile uint32)" "$(count "$T/vol.ll" sizes 'trunc i64 16 to i32')/$(count "$T/vol.ll" sizes 'trunc i64 4 to i32')" "1/1"

echo "$TAG (5) volatile: after clang -O2 (optimised IR and Thumb-2 disassembly)"
"$CLANG" $CF -O2 -S -emit-llvm "$T/vol.ll" -o "$T/vol.opt.ll" 2>"$T/err" || bad "clang -O2 -emit-llvm: $(head -3 "$T/err")"
"$CLANG" $CF -O2 -c "$T/vol.ll" -o "$T/vol.o" 2>"$T/err" || bad "clang -O2 -c: $(head -3 "$T/err")"
"$OBJDUMP" -d --mcpu=cortex-m7 --no-show-raw-insn "$T/vol.o" > "$T/vol.dis"
a() { echo "$(count "$T/vol.opt.ll" "$1" ' load ')/$(count "$T/vol.opt.ll" "$1" ' store ')"; }
expect_eq "-O2 vol_cast_rmw3 loads/stores (all kept)"  "$(a vol_cast_rmw3)" "3/3"
expect_eq "-O2 plain_cast_rmw3 loads/stores (merged)"   "$(a plain_cast_rmw3)" "1/1"
expect_eq "-O2 vol_local_ptr loads/stores (all kept)"   "$(a vol_local_ptr)" "3/3"
expect_eq "-O2 plain_local_ptr loads/stores (merged)"   "$(a plain_local_ptr)" "2/2"
expect_eq "-O2 vol_deref loads/stores"                  "$(a vol_deref)" "2/2"
expect_eq "-O2 vol_global loads/stores (all kept)"      "$(a vol_global)" "2/2"
expect_eq "-O2 plain_global loads/stores (merged)"      "$(a plain_global)" "1/1"
expect_eq "-O2 vol_gptr volatile loads/stores"          "$(count "$T/vol.opt.ll" vol_gptr 'load volatile')/$(count "$T/vol.opt.ll" vol_gptr 'store volatile')" "2/2"
expect_eq "-O2 vol_field volatile loads/stores"         "$(count "$T/vol.opt.ll" vol_field 'load volatile')/$(count "$T/vol.opt.ll" vol_field 'store volatile')" "4/2"
expect_eq "-O2 vol_field plain stores (merged)"         "$(count "$T/vol.opt.ll" vol_field 'store i32 2')/$(count "$T/vol.opt.ll" vol_field 'store i32 1')" "1/0"
# The machine code: 3 word loads and 3 word stores of the register survive,
# against 1 + 1 for the plain twin; and the poll loop re-reads inside the loop.
expect_eq "Thumb-2 vol_cast_rmw3 ldr/str"   "$(insns "$T/vol.dis" vol_cast_rmw3 '\tldr\t')/$(insns "$T/vol.dis" vol_cast_rmw3 '\tstr\t')" "3/3"
expect_eq "Thumb-2 plain_cast_rmw3 ldr/str" "$(insns "$T/vol.dis" plain_cast_rmw3 '\tldr\t')/$(insns "$T/vol.dis" plain_cast_rmw3 '\tstr\t')" "1/1"
poll_ok="$(awk '/^[0-9a-f]+ <vol_poll>:$/{f=1;next} /^[0-9a-f]+ <.*>:$/{f=0}
    f && /\tldr\t/ {split($1,a,":"); ld=strtonum("0x" a[1])}
    f && /\tb(ne|eq|mi|pl)?(\.n|\.w)?\t0x/ {split($1,a,":"); br=strtonum("0x" a[1]); match($0,/0x[0-9a-f]+/); tgt=strtonum(substr($0,RSTART,RLENGTH)); if (ld && tgt<=ld && ld<br) okk=1}
    END{print okk+0}' "$T/vol.dis")"
expect_eq "Thumb-2 vol_poll: the load sits inside the loop" "$poll_ok" 1

echo "$TAG (6) volatile also holds on the x86_64 LLVM lane"
"$HOST_AC" --backend=llvm tests/thumbv7em/volatile.ad "$T/vol_x86.ll" 2>/dev/null || bad "volatile.ad x86_64 emit"
expect_eq "x86_64 vol_cast_rmw3 volatile loads/stores" "$(v vol_x86.ll vol_cast_rmw3)" "3/3"

echo "$TAG (7) volatile forms that cannot be honoured are errors on every LLVM target"
for f in neg_vol_local neg_vol_param neg_vol_array; do
    for tg in "--target=$TRIPLE" "" "--target=aarch64"; do
        rm -f "$T/negv.ll"
        "$HOST_AC" --backend=llvm $tg "tests/thumbv7em/$f.ad" "$T/negv.ll" 2>"$T/err"; rc=$?
        if [ $rc -ne 0 ] && [ ! -e "$T/negv.ll" ] && grep -q "volatile" "$T/err"; then
            ok "$f ${tg:-x86_64}: rejected"
        else
            bad "$f ${tg:-x86_64}: exit $rc, stderr: $(cat "$T/err")"
        fi
    done
done

echo "$TAG (8) void results, read-only string literals, size attributes"
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/voidret.ad "$T/void.ll" 2>"$T/err" || bad "voidret.ad: $(cat "$T/err")"
expect_eq "bump is define void" "$(grep -c '^define void @bump(i64 %v[0-9]*) ' "$T/void.ll")" 1
expect_eq "bump_early is define void" "$(grep -c '^define void @bump_early(' "$T/void.ll")" 1
expect_eq "address-taken function keeps i64" "$(grep -c '^define i64 @addr_taken(' "$T/void.ll")" 1
expect_eq "typed function keeps i64" "$(grep -c '^define i64 @typed(' "$T/void.ll")" 1
expect_eq "ret void count in bump_early" "$(count "$T/void.ll" bump_early '^  ret void$')" 2
expect_eq "no ret i64 in bump_early" "$(count "$T/void.ll" bump_early '^  ret i64')" 0
expect_eq "main calls bump as void" "$(count "$T/void.ll" main '^  call void @bump[(]')" 1
expect_eq "main calls addr_taken as i64" "$(count "$T/void.ll" main '= call i64 @addr_taken[(]')" 1
expect_eq "string literals are internal constant" "$(grep -c '^@\.Lstr.* = internal constant \[' "$T/void.ll")" 2
expect_eq "no writable string literal" "$(grep -c '^@\.Lstr.* = internal global' "$T/void.ll")" 0
expect_eq "named global stays writable" "$(grep -c '^@counter = dso_local global' "$T/void.ll")" 1
if "$CLANG" $CF -O2 -ffunction-sections -fdata-sections -c "$T/void.ll" -o "$T/void.o" 2>"$T/err"; then
    ok "voidret.ll assembles"
    "$OBJDUMP" -h "$T/void.o" > "$T/void.sec"
    expect_eq "literals land in .rodata" "$(grep -c '\.rodata' "$T/void.sec")" 2
    "$OBJDUMP" -d --no-show-raw-insn "$T/void.o" > "$T/void.dis"
    # a void function does not materialise a 64-bit zero result
    expect_eq "bump: no result zeroing (movs r0/r1, #0)" "$(insns "$T/void.dis" bump 'movs\tr[01], #0')" 0
else
    bad "clang rejected voidret.ll: $(head -3 "$T/err")"
fi
"$HOST_AC" --backend=llvm tests/thumbv7em/voidret.ad "$T/void_x86.ll" 2>/dev/null
expect_eq "x86_64: no void defines" "$(grep -c '^define void' "$T/void_x86.ll")" 0
expect_eq "x86_64: literals stay internal global" "$(grep -c '^@\.Lstr.* = internal global' "$T/void_x86.ll")" 2
expect_eq "default: no optsize attribute" "$(grep -c 'optsize' "$T/void.ll")" 0
"$HOST_AC" --backend=llvm --target=$TRIPLE --llvm-optsize tests/thumbv7em/voidret.ad "$T/os.ll" 2>/dev/null
nfn="$(grep -c '^define ' "$T/os.ll")"
expect_eq "--llvm-optsize: every define has optsize" "$(grep -c '^define .* optsize {$' "$T/os.ll")" "$nfn"
expect_eq "--llvm-optsize: no minsize" "$(grep -c 'minsize' "$T/os.ll")" 0
"$HOST_AC" --backend=llvm --target=$TRIPLE --llvm-minsize tests/thumbv7em/voidret.ad "$T/oz.ll" 2>/dev/null
expect_eq "--llvm-minsize: every define has minsize optsize" "$(grep -c '^define .* minsize optsize {$' "$T/oz.ll")" "$nfn"
"$HOST_AC" --backend=llvm --llvm-optsize tests/thumbv7em/voidret.ad "$T/os_x86.ll" 2>/dev/null
expect_eq "--llvm-optsize on x86_64" "$(grep -c '^define .* noredzone optsize {$' "$T/os_x86.ll")" "$nfn"
if "$CLANG" $CF -O2 -c "$T/oz.ll" -o "$T/oz.o" 2>/dev/null && "$CLANG" $CF -O2 -c "$T/os.ll" -o "$T/os.o" 2>/dev/null; then
    ok "optsize/minsize modules assemble"
else
    bad "optsize/minsize modules rejected by clang"
fi

# -Os/-Oz, spelled as clang spells them: the attributes clang writes for C at
# that level (minsize optsize / optsize).  clang given a .ll takes them from
# the IR, so without them `clang -Oz` still unrolled loops (the nRF52 RNG wait
# loop four times over).  minsize_loop.ad: a counted loop and a wait loop.
ML=tests/thumbv7em/minsize_loop.ad
"$HOST_AC" --backend=llvm --target=$TRIPLE -Oz $ML "$T/ml_oz.ll" 2>/dev/null || bad "-Oz rejected"
"$HOST_AC" --backend=llvm --target=$TRIPLE -Os $ML "$T/ml_os.ll" 2>/dev/null || bad "-Os rejected"
"$HOST_AC" --backend=llvm --target=$TRIPLE -O2 $ML "$T/ml_o2.ll" 2>/dev/null || bad "-O2 rejected"
mfn="$(grep -c '^define ' "$T/ml_oz.ll")"
expect_eq "-Oz: every define has minsize optsize" "$(grep -c '^define .* minsize optsize {$' "$T/ml_oz.ll")" "$mfn"
expect_eq "-Os: every define has optsize" "$(grep -c '^define .* optsize {$' "$T/ml_os.ll")" "$mfn"
expect_eq "-Os: no minsize" "$(grep -c 'minsize' "$T/ml_os.ll")" 0
expect_eq "-O2: no size attribute" "$(grep -c 'optsize' "$T/ml_o2.ll")" 0
"$HOST_AC" --backend=llvm --target=$TRIPLE -Oz -O2 $ML "$T/ml_last.ll" 2>/dev/null
expect_eq "-Oz -O2: the last -O wins" "$(grep -c 'optsize' "$T/ml_last.ll")" 0
"$HOST_AC" --backend=llvm --target=$TRIPLE --llvm-minsize -O2 $ML "$T/ml_flag.ll" 2>/dev/null
expect_eq "--llvm-minsize -O2: the explicit flag stays" "$(grep -c '^define .* minsize optsize {$' "$T/ml_flag.ll")" "$mfn"
"$HOST_AC" --backend=llvm --target=$TRIPLE -Ox $ML "$T/ml_bad.ll" 2>"$T/err"; rc=$?
expect_eq "-Ox: an unknown level is an error" "$rc" 2
expect_eq "-Ox: named in the message" "$(grep -c "unknown optimisation level '-Ox'" "$T/err")" 1
"$HOST_AC" -Oz $ML "$T/ml_native.elf" 2>/dev/null; rc=$?
expect_eq "-Oz on the native lane is refused" "$rc" 2
# load volatile / load inside a function of clang's output IR
oloads() { awk -v fn="$2" '/^define / { infn = (index($0, "@" fn "(") > 0) } infn && /= load / { n++ } /^}/ { infn = 0 } END { print n + 0 }' "$1"; }
if "$CLANG" $CF -Oz -S -emit-llvm "$T/ml_oz.ll" -o "$T/ml_oz.opt.ll" 2>"$T/err" \
        && "$CLANG" $CF -Oz -S -emit-llvm "$T/ml_o2.ll" -o "$T/ml_o2oz.opt.ll" 2>>"$T/err" \
        && "$CLANG" $CF -Oz -c "$T/ml_oz.ll" -o "$T/ml_oz.o" 2>>"$T/err"; then
    expect_eq "-Oz: the counted loop is not unrolled (one load)" "$(oloads "$T/ml_oz.opt.ll" sum_words)" 1
    expect_eq "-Oz: the wait loop is not unrolled (one volatile load)" "$(oloads "$T/ml_oz.opt.ll" wait_ready)" 1
    expect_eq "-Oz: no llvm.loop unroll metadata" "$(grep -c 'llvm.loop.unroll' "$T/ml_oz.ll")" 0
    "$OBJDUMP" -d --no-show-raw-insn "$T/ml_oz.o" > "$T/ml_oz.dis"
    # (the address itself comes from the literal pool: ldr rN, [pc, ...])
    expect_eq "-Oz: wait_ready reads the register once per turn (one ldr rN, [rM])" "$(insns "$T/ml_oz.dis" wait_ready '\tldr\tr[0-9]+, \[r[0-9]+\]')" 1
    # the check can see an unrolled loop: the module without the attributes
    # through the same clang -Oz is unrolled
    if [ "$(oloads "$T/ml_o2oz.opt.ll" wait_ready)" -gt 1 ]; then
        ok "control: without the attributes clang -Oz unrolls the wait loop ($(oloads "$T/ml_o2oz.opt.ll" wait_ready) loads)"
    else
        bad "control: the module without attributes was not unrolled either (the check proves nothing)"
    fi
else
    bad "minsize_loop: $(head -3 "$T/err")"
fi

echo "$TAG (9) extern \"C\": natural C widths in both directions"
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/cabi.ad "$T/cabi.ll" 2>"$T/err" || bad "cabi.ad: $(cat "$T/err")"
has() { if grep -qF -- "$2" "$T/cabi.ll"; then ok "$1"; else bad "$1: missing '$2'"; fi; }
has "import: sub-word integers carry extension attributes" 'declare signext i16 @c_add8(i8 zeroext, i8 signext)'
has "import: pointer parameter, 32-bit result" 'declare i32 @c_len(ptr)'
has "import: double and float" 'declare double @c_scale(double, float)'
has "import: void result" 'declare void @c_log(i32)'
has "import: 64-bit values stay 64-bit" 'declare i64 @c_wide(i64, i32)'
has "import: function-pointer parameter, pointer result" 'declare ptr @c_find(ptr, i32, ptr)'
has "import: bool is a zero-extended i8" 'declare zeroext i8 @c_flag(i8 zeroext)'
has "export: i32 in, i32 out" 'define i32 @adder_cb(i32 %c0)'
has "export: void, no parameters" 'define void @adder_isr()'
has "export: sub-word parameters and result" 'define signext i16 @adder_narrow(i8 signext %c0, i16 zeroext %c1, ptr %c2)'
has "export: double and int64" 'define double @adder_mix(double %c0, i64 %c1)'
has "plain functions keep the i64 model" 'define i64 @plain(i64 %v'
expect_eq "markers: one ADDER_CABI_IMPORT per C function called" "$(grep -c '^; ADDER_CABI_IMPORT ' "$T/cabi.ll")" 7
expect_eq "markers: one ADDER_CABI_EXPORT per C-ABI definition" "$(grep -c '^; ADDER_CABI_EXPORT ' "$T/cabi.ll")" 4
expect_eq "call: arguments truncated, result sign-extended" "$(count "$T/cabi.ll" main '= call signext i16 @c_add8[(]i8 zeroext %t[0-9]+, i8 signext %t[0-9]+[)]')" 1
expect_eq "call: int16 result sign-extended" "$(grep -A1 -F '= call signext i16 @c_add8(' "$T/cabi.ll" | grep -cE '= sext i16 %t[0-9]+ to i64')" 1
expect_eq "call: uint32 result zero-extended" "$(grep -A1 -F '= call i32 @c_len(' "$T/cabi.ll" | grep -cE '= zext i32 %t[0-9]+ to i64')" 1
expect_eq "call: uint8 result zero-extended" "$(grep -A1 -F '= call zeroext i8 @c_flag(' "$T/cabi.ll" | grep -cE '= zext i8 %t[0-9]+ to i64')" 1
expect_eq "call: pointer argument through inttoptr" "$(count "$T/cabi.ll" main '= call i32 @c_len[(]ptr %t[0-9]+[)]')" 1
expect_eq "call: float64 literal narrowed for a float parameter" "$(count "$T/cabi.ll" main '= fptrunc double .* to float')" 1
expect_eq "call: pointer result through ptrtoint" "$(count "$T/cabi.ll" main '= ptrtoint ptr %t[0-9]+ to i64')" 1
expect_eq "call: Adder calls its own C-ABI function with the C signature" "$(count "$T/cabi.ll" main '= call i32 @adder_cb[(]i32 %t[0-9]+[)]')" 1
expect_eq "export: parameters widened once on entry" "$(count "$T/cabi.ll" adder_narrow '= (sext i8|zext i16|ptrtoint ptr) %c[0-9]')" 3
expect_eq "export: result narrowed on return" "$(count "$T/cabi.ll" adder_narrow '^  ret i16 %t')" 2
if "$CLANG" $CF -O2 -c "$T/cabi.ll" -o "$T/cabi.o" 2>"$T/err" && "$CLANG" $CF -O2 -c tests/thumbv7em/cabi_c.c -o "$T/cabi_c.o" 2>>"$T/err"; then
    ok "cabi.ll and cabi_c.c compile"
    "$OBJDUMP" -d --no-show-raw-insn "$T/cabi.o" > "$T/cabi.dis"
    expect_eq "Thumb-2 adder_cb: 3 instructions (32-bit in r0, 32-bit out r0)" "$(insns "$T/cabi.dis" adder_cb '^ +[0-9a-f]+:')" 3
    expect_eq "Thumb-2 adder_cb: does not touch r1 (no 64-bit pair)" "$(insns "$T/cabi.dis" adder_cb 'r1')" 0
    expect_eq "Thumb-2 adder_narrow: third argument used as a pointer in r2" "$(insns "$T/cabi.dis" adder_narrow 'str.r1, .r2.$')" 1
    LD="${LD_LLD:-ld.lld}"; command -v "$LD" >/dev/null 2>&1 || LD=ld.lld-19
    if "$LD" -r "$T/cabi.o" "$T/cabi_c.o" -o "$T/cabi_both.o" 2>"$T/err"; then
        und="$(llvm-nm -u "$T/cabi_both.o" 2>/dev/null | awk '{print $NF}' | tr '\n' ' ')"
        expect_eq "Adder and C objects resolve each other (only the int64->double helper is left)" "$und" "__aeabi_l2d "
    else
        bad "ld.lld -r failed: $(head -2 "$T/err")"
    fi
else
    bad "clang rejected the C-ABI fixture: $(head -3 "$T/err")"
fi
rm -f "$T/negc.ll"
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/neg_cabi_struct.ad "$T/negc.ll" 2>"$T/err"; rc=$?
if [ $rc -ne 0 ] && [ ! -e "$T/negc.ll" ] && grep -q "reason=21" "$T/err"; then ok "aggregate by value is rejected (reason 21)"; else bad "neg_cabi_struct: exit $rc: $(cat "$T/err")"; fi
for tg in "" "--target=aarch64"; do
    "$HOST_AC" --backend=llvm $tg tests/thumbv7em/cabi.ad "$T/cabi_o.ll" 2>/dev/null \
        && grep -qF 'declare signext i16 @c_add8(i8 zeroext, i8 signext)' "$T/cabi_o.ll" \
        && grep -qF 'define i32 @adder_cb(i32 %c0)' "$T/cabi_o.ll" \
        && ok "the same C signatures on ${tg:-x86_64}" || bad "C ABI on ${tg:-x86_64}"
done

echo "$TAG (10) plain extern def with float parameters / a float result"
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/extern_float.ad "$T/xf.ll" 2>"$T/err" || bad "extern_float.ad: $(cat "$T/err")"
hasx() { if grep -qxF -- "$2" "$T/xf.ll"; then ok "$1"; else bad "$1: missing '$2'"; fi; }
hasx "declare: float64 result and parameter are double" 'declare double @asm_sqrt(double)'
hasx "declare: float32 result and parameter are float" 'declare float @asm_sqrtf(float)'
hasx "declare: float parameter, integer result" 'declare i64 @asm_scale(double, i64)'
hasx "declare: mixed parameters" 'declare double @asm_mix(double, float, i64)'
hasx "declare: an all-integer extern is unchanged" 'declare i64 @asm_int(i64)'
expect_eq "call: float64 result is a double value" "$(count "$T/xf.ll" xf_twice '= call double @asm_sqrt[(]double %v[0-9]+[)]')" 1
expect_eq "call: the result feeds float arithmetic directly" "$(count "$T/xf.ll" xf_twice '= fmul double %v[0-9]+, ')" 1
expect_eq "call: float32 result is a float value" "$(count "$T/xf.ll" xf_single '= call float @asm_sqrtf[(]float %v[0-9]+[)]')" 1
expect_eq "call: a float result held in a local is returned as double" "$(count "$T/xf.ll" xf_tail '^  ret double %v')" 1
expect_eq "call: float result compared as a float" "$(count "$T/xf.ll" xf_cmp '= fcmp ogt double ')" 1
expect_eq "call: integer result of an extern stays i64" "$(count "$T/xf.ll" xf_arg '= call i64 @asm_scale[(]double %v[0-9]+, i64 3[)]')" 1
expect_eq "no call types a float extern's used result i64" "$(grep -cE '= call i64 @asm_(sqrt|sqrtf|mix)[(]' "$T/xf.ll")" 0
if "$CLANG" $CF -O2 -c "$T/xf.ll" -o "$T/xf.o" 2>"$T/err"; then
    ok "extern_float.ll assembles (clang -O2)"
    "$OBJDUMP" -d --no-show-raw-insn --mattr=+fp-armv8d16 "$T/xf.o" > "$T/xf.dis"
    expect_eq "Thumb-2 xf_twice: result taken from d0" "$(insns "$T/xf.dis" xf_twice 'vadd.f64.d0, d0, d0')" 1
    expect_eq "Thumb-2 xf_twice: r0:r1 not involved" "$(insns "$T/xf.dis" xf_twice '[^a-z0-9]r[01][^0-9]')" 0
    expect_eq "Thumb-2 xf_tail: a tail call, d0 in and d0 out" "$(insns "$T/xf.dis" xf_tail '^ +[0-9a-f]+:')" 1
    expect_eq "Thumb-2 xf_single: float32 result taken from s0" "$(insns "$T/xf.dis" xf_single 'vadd.f32.s0, s0, s16')" 1
    expect_eq "Thumb-2 xf_single: r0:r1 not involved" "$(insns "$T/xf.dis" xf_single '[^a-z0-9]r[01][^0-9]')" 0
    expect_eq "Thumb-2 xf_local: second call takes the first result still in d0" "$(insns "$T/xf.dis" xf_local 'vmov.f64.d8, d0')" 1
    expect_eq "Thumb-2 xf_cmp: compares d0" "$(insns "$T/xf.dis" xf_cmp 'vcmp.f64.d0, d1')" 1
    expect_eq "Thumb-2 xf_arg: float64 argument stays in d0 (not moved to r0:r1)" "$(insns "$T/xf.dis" xf_arg 'vmov')" 0
    expect_eq "Thumb-2 xf_arg: the integer argument is the first core pair" "$(insns "$T/xf.dis" xf_arg 'movs.r0, #0x3')" 1
    expect_eq "Thumb-2 xf_arg: r2:r3 not used" "$(insns "$T/xf.dis" xf_arg '[^a-z0-9]r[23][^0-9]')" 0
else
    bad "clang rejected extern_float.ll: $(head -3 "$T/err")"
fi
if "$CLANG" $CF -O0 -c "$T/xf.ll" -o "$T/xf0.o" 2>"$T/err"; then
    "$OBJDUMP" -d --no-show-raw-insn --mattr=+fp-armv8d16 "$T/xf0.o" > "$T/xf0.dis"
    expect_eq "Thumb-2 xf_arg at -O0: the same argument registers as at -O2" "$(insns "$T/xf0.dis" xf_arg 'vmov|[^a-z0-9]r[23][^0-9]')$(insns "$T/xf0.dis" xf_arg 'movs.r0, #0x3')" 01
else
    bad "clang -O0 rejected extern_float.ll: $(head -3 "$T/err")"
fi
for tg in "" "--target=aarch64" "--target=aarch64-bare-metal"; do
    "$HOST_AC" --backend=llvm $tg tests/thumbv7em/extern_float.ad "$T/xf_o.ll" 2>/dev/null \
        && grep -qxF 'declare double @asm_sqrt(double)' "$T/xf_o.ll" \
        && grep -qxF 'declare float @asm_sqrtf(float)' "$T/xf_o.ll" \
        && grep -qxF 'declare i64 @asm_scale(double, i64)' "$T/xf_o.ll" \
        && grep -qE '= call double @asm_sqrt[(]double %v[0-9]+[)]' "$T/xf_o.ll" \
        && ! grep -qE '= call i64 @asm_(sqrt|sqrtf|mix)[(]' "$T/xf_o.ll" \
        && ok "the same float declarations and calls on ${tg:-x86_64}" || bad "float extern on ${tg:-x86_64}"
done
"$HOST_AC" --backend=llvm tests/thumbv7em/extern_float.ad "$T/xf_x86.ll" 2>/dev/null
if "$CLANG" -Wno-override-module -O2 -c "$T/xf_x86.ll" -o "$T/xf_x86.o" 2>"$T/err"; then ok "x86_64 module assembles"; else bad "clang rejected the x86_64 module: $(head -3 "$T/err")"; fi

echo "$TAG named array lengths"
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/arrlen.ad "$T/al.ll" 2>"$T/err" || bad "arrlen.ad: $(cat "$T/err")"
expect_eq "Array[AL_N, uint32] is 20 bytes" "$(grep -c '^@al_a = .*\[20 x i8\]' "$T/al.ll")" 1
expect_eq "Array[AL_ROWS * AL_COLS, uint8] (imported constants) is 48 bytes" "$(grep -c '^@al_b = .*\[48 x i8\]' "$T/al.ll")" 1
expect_eq "Array[2 * AL_N, uint16] is 20 bytes" "$(grep -c '^@al_c = .*\[20 x i8\]' "$T/al.ll")" 1
expect_eq "Array[AL_ROWS, uint64] is 48 bytes" "$(grep -c '^@al_d = .*\[48 x i8\]' "$T/al.ll")" 1
expect_eq "a local Array[AL_COLS, uint8] is 8 bytes" "$(count "$T/al.ll" al_use 'alloca .8 x i8.,')" 1
expect_eq "Array[AL_N + 1, uint32] is 24 bytes" "$(grep -c '^@al_e = .*\[24 x i8\]' "$T/al.ll")" 1
expect_eq "Array[(AL_ROWS + 2) * AL_COLS - 4, uint8] is 60 bytes" "$(grep -c '^@al_f = .*\[60 x i8\]' "$T/al.ll")" 1
expect_eq "Array[AL_N * 2 + AL_ROWS - 3 + (1), uint8] is 14 bytes (precedence)" "$(grep -c '^@al_g = .*\[14 x i8\]' "$T/al.ll")" 1
rm -f "$T/nal2.ll"
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/neg_arrlen2.ad "$T/nal2.ll" 2>"$T/err"; rc=$?
if [ $rc -ne 0 ] && grep -q "parse error at line 3" "$T/err"; then ok "an array length below zero is a parse error"; else bad "neg_arrlen2.ad accepted (exit $rc)"; fi
rm -f "$T/nal.ll"
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/neg_arrlen.ad "$T/nal.ll" 2>"$T/err"; rc=$?
if [ $rc -ne 0 ] && grep -q "parse error at line 2" "$T/err"; then ok "an unknown name as an array length is a parse error"; else bad "neg_arrlen.ad accepted (exit $rc)"; fi

echo "$TAG &a[i] on class elements; a global Ptr[uint8] = \"literal\""
# Thumb-2: the element step is the class's 24 bytes; the local Array[4, Op] is
# 96 bytes; the string global's initialiser is the literal's address.
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/classidx.ad "$T/ci.ll" 2>"$T/err" || bad "classidx.ad: $(cat "$T/err")"
expect_eq "&base[i] on a Ptr[Op] parameter steps 24" "$(count "$T/ci.ll" addr_param 'mul i64 %v[0-9]+, 24')" 1
expect_eq "&gop[i] on a global Ptr[Op] steps 24" "$(count "$T/ci.ll" addr_gptr 'mul i64 %v[0-9]+, 24')" 1
expect_eq "a local Array[4, Op] is 96 bytes" "$(count "$T/ci.ll" local_array 'alloca .96 x i8.,')" 1
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/strglobal.ad "$T/sg.ll" 2>"$T/err" || bad "strglobal.ad: $(cat "$T/err")"
expect_eq "SG_LONG holds the address of an 85-byte literal" "$(grep -cE '^@SG_LONG = dso_local global <[{] ptr, i32 [}]> <[{] ptr @[.]Lstr[0-9]+, i32 0 [}]>, align 8$' "$T/sg.ll")/$(grep -c '^@[.]Lstr[0-9]* = internal constant .85 x i8.' "$T/sg.ll")" 1/1
expect_eq "SG_ZERO stays a zero slot" "$(grep -c '^@SG_ZERO = dso_local global .8 x i8. zeroinitializer' "$T/sg.ll")" 1
if "$CLANG" $CF -O2 -c "$T/sg.ll" -o "$T/sg.o" 2>"$T/err" && "$CLANG" $CF -O2 -c "$T/ci.ll" -o "$T/ci.o" 2>>"$T/err"; then ok "clang -O2 accepts both modules"; else bad "clang: $(head -3 "$T/err")"; fi
rm -f "$T/sgn.o"
"$HOST_AC" --target=x86_64-adder-user tests/thumbv7em/strglobal.ad "$T/sgn.o" 2>"$T/err"; rc=$?
if [ $rc -ne 0 ] && grep -q "needs the LLVM lane" "$T/err"; then ok "the native lane refuses it (no silent null pointer)"; else bad "native lane: exit $rc: $(cat "$T/err")"; fi
# Run both on the host through the x86_64 LLVM lane (the same front end and
# SSA lowering): run_all() must return 0.
printf '#include <stdio.h>\n#include <stdint.h>\nextern int64_t run_all(void);\nint main(void){int64_t r=run_all();printf("%%lld\\n",(long long)r);return r!=0;}\n' > "$T/drv.c"
for f in classidx strglobal garray; do
    if "$HOST_AC" --backend=llvm tests/thumbv7em/$f.ad "$T/$f.x.ll" 2>"$T/err" \
            && "$CLANG" -Wno-override-module -O2 -c "$T/$f.x.ll" -o "$T/$f.x.o" 2>>"$T/err" \
            && "$CLANG" -no-pie "$T/$f.x.o" "$T/drv.c" -o "$T/$f.x" 2>>"$T/err"; then
        r=$("$T/$f.x"); expect_eq "$f.ad run on the host (x86_64 LLVM lane): run_all()" "$r" 0
    else
        bad "$f.ad does not build for the host: $(head -3 "$T/err")"
    fi
done

# A narrow result already in range is not cut at `return`, so `return f(x)`
# stays a tail call (a cut there cost the Feather shell its recursion depth);
# an arithmetic result is cut.
if "$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/narrow_tail.ad "$T/nt.ll" 2>"$T/err" \
        && "$CLANG" $CF -O2 -c "$T/nt.ll" -o "$T/nt.o" 2>>"$T/err"; then
    # (the int32 parameter's own trunc on entry, and x + 1's: an int32
    # operation wraps at 32 bits, as in C, since 2026-12-07)
    expect_eq "return leaf(x + 1) is not cut again (two truncs: the parameter's, x + 1's)" "$(awk '/^define .*@tail\(/,/^}/' "$T/nt.ll" | grep -c trunc)" 2
    expect_eq "return x * 3 is cut to int32 (two truncs)" "$(awk '/^define .*@arith\(/,/^}/' "$T/nt.ll" | grep -c 'trunc i64 .* to i32')" 2
    expect_eq "tail() makes no call of its own (a tail branch)" "$("$OBJDUMP" -d --no-show-raw-insn "$T/nt.o" 2>/dev/null | awk '/<tail>:/,/^$/' | grep -cE '\sbl\s')" 0
else
    bad "narrow_tail.ad: $(head -3 "$T/err")"
fi

echo "$TAG a global array initialised with a list"
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/garray.ad "$T/ga.ll" 2>"$T/err" || bad "garray.ad: $(cat "$T/err")"
expect_eq "GA_U8 holds 7 8 9 0 in .data" "$(grep -c '^@GA_U8 = dso_local global .4 x i8. .i8 7, i8 8, i8 9, i8 0., align' "$T/ga.ll")" 1
expect_eq "GA_F64 is not zero-initialised" "$(grep -c '^@GA_F64 = .*zeroinitializer' "$T/ga.ll")" 0
for n in neg_garray neg_garray2; do
    rm -f "$T/$n.ll"
    "$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/$n.ad "$T/$n.ll" 2>"$T/err"; rc=$?
    if [ $rc -ne 0 ] && grep -q "initializer must be a list of constants" "$T/err"; then ok "$n.ad refused"; else bad "$n.ad accepted (exit $rc)"; fi
done

echo "$TAG @noinline"
# C's __attribute__((noinline)): the define carries `noinline`, clang -O2
# keeps the call; the same function without it is inlined.  On a class it is
# refused.
if "$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/noinline.ad "$T/ni.ll" 2>"$T/err" \
        && "$CLANG" $CF -O2 -c "$T/ni.ll" -o "$T/ni.o" 2>>"$T/err"; then
    expect_eq "@noinline: its define has the attribute" "$(grep -c '^define .*@bump_kept(.* noinline {$' "$T/ni.ll")" 1
    expect_eq "@noinline: no other define has it" "$(grep -c 'noinline' "$T/ni.ll")" 1
    # (an object file: the call's target is its relocation)
    "$OBJDUMP" -dr --no-show-raw-insn "$T/ni.o" > "$T/ni.dis"
    expect_eq "@noinline: main still calls bump_kept" "$(awk '/<main>:/,/^$/' "$T/ni.dis" | grep -cE 'R_ARM_THM_CALL\s+bump_kept')" 1
    expect_eq "control: the plain function is inlined (no call)" "$(awk '/<main>:/,/^$/' "$T/ni.dis" | grep -cE 'R_ARM_THM_CALL\s+bump_plain')" 0
else
    bad "noinline.ad: $(head -3 "$T/err")"
fi
"$HOST_AC" --backend=llvm --target=$TRIPLE -Oz tests/thumbv7em/noinline.ad "$T/ni_oz.ll" 2>/dev/null
expect_eq "@noinline with -Oz: minsize optsize noinline" "$(grep -c '^define .*@bump_kept(.* minsize optsize noinline {$' "$T/ni_oz.ll")" 1
"$HOST_AC" --backend=llvm --target=$TRIPLE tests/thumbv7em/neg_noinline_class.ad "$T/nic.ll" 2>"$T/err"; rc=$?
if [ $rc -ne 0 ] && grep -q "unsupported decorator" "$T/err"; then ok "@noinline on a class is refused"; else bad "@noinline on a class: exit $rc: $(head -2 "$T/err")"; fi

if [ $fails -eq 0 ]; then echo "$TAG PASS"; exit 0; fi
echo "$TAG FAIL ($fails assertion(s))"; exit 1
