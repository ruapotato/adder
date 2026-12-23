# adderc: the compiler that runs on a microcontroller

`adderc` compiles an Adder program on a Hamnix Micro device (ARMv7-M: the
Teensy 4.1, QEMU's mps2 boards) and writes the finished executable itself:
no LLVM, no assembler, no linker. It is the self-hosted compiler's front end,
unchanged, with a Thumb-2 back end that reads the same SSA IR as the LLVM
emitter. The firmware side (where it is in `/bin`, its tests, the memory it
takes on each board) is Hamnix Micro's `docs/onboard-compiler.md`.

| File | What |
|--|--|
| `adder/adderc/ssa_thumb.ad` | the back end: a Thumb-2 encoder, per-function code from the SSA IR, the executable (Hamnix Micro's PIE, or a static Linux ARM program) |
| `adder/adderc/adderc_main.ad` | the driver: options, the module search path, errors as `FILE:LINE: error: ...` |
| `adder/adderc/adderc_prelude.ad` | Adder functions the code calls for what Thumb-2 has no instruction for: 64-bit division and remainder, 64-bit integer <-> float64 |
| `adder/adderc/adderc_softfp.ad` | with `--fp32`, all of float64 in software (compiled with the program only then) |
| `scripts/adderc_concat.py` | the whole compiler as one Adder file, its large tables on a heap that grows (below) |
| `scripts/adderc_host.sh` | adderc built for the PC (LLVM lane for x86-64, `scripts/adderc_host_sys.c`) |

## The language

Exactly the LLVM lane's on `thumbv7em-none-eabihf`: the same front end
(`check_program_accepted`, `layout_globals`, `ptr_scale_program`,
`ssa_build_function` with `ssa_mem_model = 1`) runs first, so what the LLVM
lane refuses adderc refuses, and every rule the LLVM lane follows (the 32-bit
wrap, C's promotions, the literal rules) is already in the IR it reads. A
function the entry point does not reach is not compiled. Not available:
`extern "C"` functions (no C), `asm_volatile` beyond `nop dmb dsb isb wfi wfe
sev bkpt` (no assembler), `__syscallN`.

With `--fp32` (a single-precision FPU: the Cortex-M4F) every float64
operation is a call to the prelude: add, subtract, multiply, divide, compare,
the conversions to and from float32 and the integers, on the bit patterns,
round to nearest even (Berkeley SoftFloat 3's algorithms, BSD licence,
written again in Adder). Lane `adderc32` of the fixtures and of the fuzzer
checks it against the hardware's answers.

## The code

Per function, a few passes over the SSA values before any code is written
(`th_analyse`):

* **constants and copies.** An operation on constants is folded; a branch on
  a constant goes one way and the blocks nothing reaches are left out; a
  phi whose incoming values are all one value, and a narrowing that changes
  nothing, share that value's place.
* **what is known of each value** (`thv_f`): z, it is below 2^z, and s, it
  is the sign extension of its low s bits, carried through the operations
  to a fixed point (a phi starts as nothing and takes what flows in, in
  steps of 8, 16 and 32 bits). With z <= 32 the high word of the 64-bit
  word is 0, with s <= 32 it is the sign of the low word.
* **which values need two words**: one whose high word is 0 or the sign, or
  is never read by anything, is kept as **one 32-bit word**, and its
  operations are the 32-bit ones (`ADD`, `UDIV`, `LSR`...). The 32-bit wrap
  of the language leaves almost every value of a program that way; a
  `uint64` or `float64` is two words.
* **what is dead**, and **what is computed inside its user**: a compare in
  the branch that uses it (`CMP` + `Bcc`, or `CBZ`/`CBNZ`), a sum that is
  only an address in the load or store (`[rn, #imm]`, `[rn, rm, LSL #k]`,
  `[sp, #imm]` for a stack array), a constant as an immediate.
* **a stack slot written once** at the entry and otherwise only read whole
  (8 bytes: what the front end makes of a pointer parameter that is indexed,
  `p[i]`) is not used: its loads are the value stored (`th_promote`).
* a phi whose incoming values are all one value, to a fixed point (a value
  the same around nested loops has a phi in each header).
* **the result of a call** of an Adder function of a narrow integer type
  (`uint8` to `int32`, `bool`) is known to be that type's value: the front
  end cuts it at each return. Such a function writes only r0 unless its
  address is taken (a call through a pointer reads r0:r1).

Then a **linear scan** over the live intervals gives each value a register,
r4 to r11 (two for a two-word value), while there is one, else a stack
slot; when none is free the value that lives longest goes to a slot. A
value read for the last time gives its register to the result, and the value
a loop computes for its phi is computed in the phi's register (`i = i + 1`
is one `ADDS`), also when the phi is read further on in the layout but not
after that value in its block (an `if`/`else` that ends in a join); a phi
of two words takes the registers of its first incoming value, and a
two-word result those of a two-word operand read for the last time. A phi
where an `if`/`else` joins inside a loop, that flows into the loop's phi
alone, lives in the loop phi's registers when nothing reads the old value
on the way to the loop's test (`th_share_ok`: no value of the join block,
no other phi of it or of the loop's header on that edge, nothing after the
arm's value in its block), so each arm computes its value there and the
branch back has no moves (Collatz's `n = n / 2` / `n = 3 * n + 1`); a
conditional branch whose edge has no copies left goes straight to its
target. r0 to r3 and r12 are scratch. A function that names globals three times or more
keeps the address of .data in r7 and reaches them with `[r7, #offset]` (the
small globals are laid out first); else an address is `MOVW`/`MOVT`/`ADD
pc`. A global named in a loop gets a register of its own for its address,
set in the prologue, when the allocator left one of r4..r11 unused in the
whole function (up to four), and so does a constant named in a loop that
would cost `MOVW` and `MOVT` at each use (CRC-32's `0xEDB88320`, a word of a
64-bit one): the operations take that register, a copy of it is one `MOV`
(`th_kreg`; up to four). Phis are copies on the edges, done as one
parallel move. A block that only branches on a phi (what `a and b` leaves
behind) is branched past by the predecessors that know the answer, and the
last compare of such a condition is done in its own block's branch; a
branch to a block with no code and no phis goes on to where that block
goes, and a block no branch goes to any more is not emitted. **The branch
back to a loop's test takes the test along** (the test block holds only
phis and the compare, and its targets have no phis): after the copies on
the edge the latch compares and branches to the body itself, so a turn of
the loop takes one branch, not two.

**Two-word values** (`uint64`, `int64`, and an address that is not known
to fit in 32 bits) are computed in their own registers: add, subtract and
the logical operations with an immediate for each word when both have one,
or with a one-word operand whose high word is made inside the operation
(`ADC dh, ah, #0`, `ADC dh, ah, bl, ASR #31`); a multiplication is `UMULL`
and one `MLA` for each high word that is not known to be 0 (a constant
below 2^32, a one-word value); a shift by a constant, and an unsigned
division by a power of two, are two or three instructions on the words; a
compare with a constant is `CMP` + `CMPEQ` or `CMP` + `SBCS` with
immediates (`a > c` as `a >= c + 1`). Shifts by a variable, the
multiplication of two values whose registers overlap the result's, and the
operations without an immediate go through r0..r3 as before.

The 16-bit encodings are used wherever they exist, and each function is
emitted twice: once with every branch long, then with the branches that
turned out near in their 16-bit form (they only come nearer).

Calling conventions. A function whose address is taken may be called by
code adderc did not write (Hamnix Micro's kernel calls a note handler with
(ureg, msg) in r0-r3 and a thread's function with its argument in r0:r1;
a pointer may come from anywhere), so it follows the AAPCS as the LLVM
lane's code does: hard-float, with the LLVM lane's types (an integer or a
pointer an i64): words in r0:r1, r2:r3, then on the stack at 8-byte
boundaries; a float32 in the lowest free of s0-s15, a float64 in the lowest
free pair d0-d7 (a float32 may fill the half a float64 skipped), and once
one finds no register it and every later one on the stack (4 bytes for a
float32); the result in r0:r1, s0 or d0 (`th_fn_ap`, `th_ap_next`). Every
call to it, by its name or through a pointer, passes its arguments so
(`th_emit_call_ap`): those on the stack first, then the VFP ones through
r0 and r1, then r0-r3, each made touching no other of r0-r3; it takes the
parameters that come in registers to their places after its prologue, the
core ones first (`th_ap_param_in`). Taking the address of a machine-code
routine or of the prelude's is an error (code calls them with slots); an
entry point whose address is taken is called the AAPCS way (2026-12-23;
before, such a function read its arguments from slots: tests/llvm_exec/
adderc_aapcs_signal, where qemu-arm's Linux calls signal handlers, and
adderc_aapcs_ptr).

Every other function is called only by code adderc wrote, so it has its
own convention: the result in r0:r1. A function only ever called by
its name (its address not taken; not `main` or `hmicro_crt_start`, which
the entry point calls, nor the prelude's `adc_rt_*`, which the code calls
for an operation) takes each of its parameters 0 to 3 whose high word it
does not read in r0 to r3 (`th_rmask_of`); every other argument is an
8-byte slot at the caller's sp, whose high word the caller writes only when the function called reads
it (`th_fn_phi`). Which high words a function reads: until it is compiled,
any parameter an operation reads but a narrowing to 32 bits (pass A); when
it is compiled before any caller needed that (callees come first in most
sources), the parameters its own analysis keeps as two words, so a pointer
used only as an address goes in a register too (`th_fn_mask`). The
outgoing area is as large as the last argument in a slot. A function saves
the registers of r4..r11 it uses and lr, and keeps sp fixed after its
prologue. The Hamnix Micro routines that are not
Adder (`hmicro_syscall`, the heap bounds, the stack size, the atomics) and the
entry point are machine code in the back end (`th_emit_builtin`,
`th_emit_start`). 64-bit division and the 64-bit integer <-> float64
conversions are the prelude's functions; floats are computed in the VFP
registers but kept in core registers between operations.

Measured with `scripts/adderc_bench.sh` (`tests/adderc_bench/bench.ad`: a
sieve, a sort, CRC-32, recursion, a string search, 64-bit arithmetic,
Collatz steps, a matrix product, a struct array; qemu-arm, instructions
counted):

| | code | instructions |
|--|--|--|
| adderc, a stack slot per value (before 2026-12-14) | 19,980 bytes | 45,752,035 |
| adderc, registers (2026-12-14) | 2,492 bytes | 5,866,795 |
| adderc, 2026-12-22 | 2,232 bytes | 3,682,902 |
| adderc, 2026-12-23 (the above) | 2,128 bytes | 3,319,122 |
| LLVM lane, clang -O2 (with its run-time) | 11,488 bytes of text | 2,457,869 |
| LLVM lane, clang -Oz | 5,376 bytes of text | 3,161,210 |

Per part (each part's instructions; 2026-12-14 -> 2026-12-22, and clang
-O2's): sieve 316,751 -> 211,483 (265,459); sort 611,352 -> 368,810
(263,264); CRC-32 443,099 -> 369,269 (246,040); recursion 478,563 ->
443,075 (372,078); string search 604,210 -> 383,627 (168,764); 64-bit LCG
694,897 -> 449,442 (197,776); Collatz 2,536,820 -> 1,311,492 (882,736);
matrix 77,132 -> 63,405 (21,481); structs 103,958 -> 82,287 (40,265).
2026-12-23, each step after the one before: join phis in the loop phi's
registers 3,682,902 -> 3,422,880 (Collatz 1,311,492 -> 1,120,170, sieve
211,483 -> 188,969, CRC-32 369,269 -> 336,501, structs 82,287 -> 72,721);
arguments in r0-r3 -> 3,351,932 (recursion 443,075 -> 372,232, clang's
372,078); constants in registers -> 3,319,122 (CRC-32 336,497 -> 303,687).

The executable (`th_link`): ELF32, everything PC-relative, globals laid out
again at their natural alignment, `R_ARM_RELATIVE` for data words that hold
an address (a global pointer set to a string literal). `TH_FMT_HMX` is what
Hamnix Micro's `user/rt/prog.ld` makes (ET_DYN, one load segment, the HMicro
note with the board's name, `PT_GNU_STACK`, the heap after .bss);
`TH_FMT_LINUX` (`--linux`) a static ET_EXEC for qemu-arm.

## Tests

* `scripts/test_llvm_exec.sh`, lane `adderc`: wherever the thumb lane runs,
  adderc for the PC compiles each fixture with `--linux` and qemu-arm runs it.
* `tests/fuzz/difftest/run.py --lanes thumb,adderc --profile llvm`: random
  programs; adderc's output must match the C oracle like every lane, and so
  the thumb lane's.
* Hamnix Micro's `tests/adderc/run.sh`: on the device, in its emulators.
* `scripts/adderc_bench.sh`: size and instruction count against the LLVM
  lane (above); the outputs must be the same.

## Memory on the device

`scripts/adderc_concat.py --size small` (the default) builds the compiler
for a device. Its large tables are not arrays of a fixed size there: each
group of parallel arrays with one capacity (`GROUPS` in the script: the file
being read, the merged text, the names, the tokens, the syntax nodes, the
call graph and the fixups, one function's SSA values, operands and blocks,
the output image) becomes pointers into one heap, one group after another,
and takes the size the program needs. Where the compiler used to refuse a
program because a table was full (`if tok_count >= MAX_TOKENS:` and the
like: `HOOKS` in the script, each checked to be there exactly once), the
group grows first (`adc_grow` in `adderc_main.ad`): a quarter larger (the
tokens and the nodes a sixteenth), the arrays above it moved up, the new
part zeroed. A group's own arrays never move when it grows, so the order is
by lifetime: the text first (the lexer keeps a pointer into it), then names,
tokens, nodes, and the code generator's tables last. When the program is
parsed, the text and the tokens are given back and the nodes move down
(`adc_before_codegen`). Comments are not copied into the merged text (every
line keeps its number), and a token's type and a node's kind are bytes.

The heap is a second block of memory of the program's, `hmicro_seg`
(Hamnix Micro's `user/rt/rt.ad`: the kernel lets it grow, and may move it;
then every table's pointer is set again). The PC build has its own in
`scripts/adderc_host_sys.c`: `ADDERC_HEAP_MAX=BYTES` makes it as small as a
device's, `ADDERC_HEAP_MOVE=1` moves it at every growth. `adderc -v` says how much a compile took: 517 KB for a program
of a hundred lines with Hamnix Micro's run-time (7,200 tokens, 3,200 nodes),
2.1 MB for Hamnix Micro's `ls` (36,000 tokens, 18,500 nodes). What the heap
cannot hold is refused with "out of memory: the program is too large to
compile here". The tables that stay fixed (`SMALL` in the script: struct
fields, globals, functions, one function's names) are about 1 MB of .bss;
before 2026-12-14 everything was fixed, 3.36 MB, and 20,480 tokens was the
limit.

`--size large` keeps the on-disk sizes and nothing grows.
