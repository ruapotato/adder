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

Values are the IR's: every integer the 64-bit word (a register pair), an i1
the word 0 or 1, a float32 its bits in the low word, a float64 its 8 bytes.
Every value that needs one has an 8-byte stack slot; liveness over the CFG
and a linear scan let dead values' slots be reused. Each operation loads its
operands into r0:r1 and r2:r3 and stores its result. Constants and the
addresses of globals, functions and stack arrays are made again at each use.
Where a value is known to be a 32-bit one (a narrowing, a narrow load, a
comparison) the 32-bit instructions are used: `UDIV`/`SDIV` for division,
`VCVT` for conversions; otherwise the prelude's functions. Phis are copies on
the edges, through temporaries. No register allocation across operations
yet: correct before fast.

Calling convention: every argument an 8-byte slot at the caller's sp, the
result in r0:r1, {r4, lr} saved, sp fixed after the prologue. Only code
adderc wrote calls code adderc wrote; the Hamnix Micro routines that are not
Adder (`hmicro_syscall`, the heap bounds, the stack size, the atomics) and the
entry point are machine code in the back end (`th_emit_builtin`,
`th_emit_start`).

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

The heap is the program's own block, grown with `hmicro_heap`
(Hamnix Micro's `user/rt/rt.ad`; the PC build has a reservation in
`scripts/adderc_host_sys.c`, which `ADDERC_HEAP_MAX=BYTES` makes as small as
a device's). `adderc -v` says how much a compile took: 517 KB for a program
of a hundred lines with Hamnix Micro's run-time (7,200 tokens, 3,200 nodes),
2.1 MB for Hamnix Micro's `ls` (36,000 tokens, 18,500 nodes). What the heap
cannot hold is refused with "out of memory: the program is too large to
compile here". The tables that stay fixed (`SMALL` in the script: struct
fields, globals, functions, one function's names) are about 1 MB of .bss;
before 2026-12-14 everything was fixed, 3.36 MB, and 20,480 tokens was the
limit.

`--size large` keeps the on-disk sizes and nothing grows.
