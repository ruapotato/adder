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

Then a **linear scan** over the live intervals gives each value a register,
r4 to r11 (two for a two-word value), while there is one, else a stack
slot; when none is free the value that lives longest goes to a slot. A
value read for the last time gives its register to the result, and the value
a loop computes for its phi is computed in the phi's register (`i = i + 1`
is one `ADDS`). r0 to r3 and r12 are scratch. A function that names globals
three times or more keeps the address of .data in r7 and reaches them with
`[r7, #offset]` (the small globals are laid out first); else an address is
`MOVW`/`MOVT`/`ADD pc`. Phis are copies on the edges, done as one parallel
move. A block that only branches on a phi (what `a and b` leaves behind) is
branched past by the predecessors that know the answer, and the last
compare of such a condition is done in its own block's branch.

The 16-bit encodings are used wherever they exist, and each function is
emitted twice: once with every branch long, then with the branches that
turned out near in their 16-bit form (they only come nearer).

Calling convention: every argument an 8-byte slot at the caller's sp, the
result in r0:r1; the caller writes an argument's high word only when the
function called reads it (`th_fn_phi`: a parameter of a 32-bit type is cut
at the entry and its high word never read); a function saves the registers
of r4..r11 it uses and lr, and keeps sp fixed after its prologue. Only code
adderc wrote calls code adderc wrote; the Hamnix Micro routines that are not
Adder (`hmicro_syscall`, the heap bounds, the stack size, the atomics) and the
entry point are machine code in the back end (`th_emit_builtin`,
`th_emit_start`). 64-bit division and the 64-bit integer <-> float64
conversions are the prelude's functions; floats are computed in the VFP
registers but kept in core registers between operations.

Measured 2026-12-14 (`scripts/adderc_bench.sh`, `tests/adderc_bench/bench.ad`:
a sieve, a sort, CRC-32, recursion, a string search, 64-bit arithmetic, a
matrix product, a struct array; qemu-arm, instructions counted):

| | code | instructions |
|--|--|--|
| adderc before (a stack slot per value) | 19,980 bytes | 45,752,035 |
| adderc now | 2,492 bytes | 5,866,795 |
| LLVM lane, clang -O2 (with its run-time) | 11,488 bytes of text | 2,457,869 |
| LLVM lane, clang -Oz | 5,376 bytes of text | 3,161,210 |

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
