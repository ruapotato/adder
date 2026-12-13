#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 David Hamner
"""scripts/adderc_concat.py -- the source of `adderc`, the compiler that runs on a
Hamnix Micro device (adder/adderc/: adderc_main.ad, ssa_thumb.ad;
docs/onboard_compiler.md), as one Adder file.

    python3 -I scripts/adderc_concat.py -o OUT.ad [--board NAME] [--fp32]
        [--embed NAME=PATH]... [--size small|large]

OUT.ad is the self-hosted compiler's front end (lexer, parser, ir, cfg,
regalloc, codegen, ssa: the modules host_ac has, unchanged but for the
buffer sizes below), the Thumb-2 back end ssa_thumb.ad, the import merging of
fused_driver_host_main.ad (without its main and its writers; its
drv_resolve_module renamed drv_resolve_module_cwd so that adderc_main.ad's, which
adds the search path, is the one called; its Linux `__syscallN` calls turned
into adderc_main.ad's adcx_sysN), adderc_main.ad, and a generated module with the
files adderc carries (--embed: the run-time; the prelude is always there) and
the board it makes programs for by default.  Compile it with host_ac's LLVM
lane for the device (thumbv7em, linked with user/rt) or for the PC (x86-64,
linked with scripts/adderc_host_sys.c).  Nothing here is hand-edited: running the
script again gives the same file.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CDIR = os.path.join(ROOT, "adder", "compiler")
# adderc's own modules (the back end, the driver, the prelude) are kept apart
# from the compiler's: host_ac does not use them, and a build that rebuilds
# host_ac when a file of adder/compiler changes need not when these do
ADIR = os.path.join(ROOT, "adder", "adderc")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from concat_compiler_source import strip_compiler_imports  # noqa: E402

MODULES = ["lexer.ad", "parser.ad", "ir.ad", "cfg.ad", "regalloc.ad",
           "codegen.ad", "ssa.ad", "ssa_thumb.ad"]
ADDERC_MODULES = ("ssa_thumb.ad", "adderc_main.ad", "adderc_prelude.ad", "adderc_softfp.ad")


def modpath(mod):
    return os.path.join(ADIR if mod in ADDERC_MODULES else CDIR, mod)

# Functions of fused_driver_host_main.ad that adderc does not use (they write the
# native back end's ELF or the LLVM text, or belong to host_ac's flags).
DRIVER_DROP = ["main", "drv_write_elf", "drv_write_ll", "drv_emit_ck_runtime",
               "drv_wrap_audit", "drv_promote_audit", "drv_scan_unsafe_pragma",
               "drv_src_puts"]

# Buffer sizes for the device ("small", every board) -- (module, name, size).
# The arrays a name sizes are found by their on-disk length: every
# `X: Array[N, T]` whose N equals the constant's on-disk value and whose name
# carries the given prefix family.  A constant and its arrays always change
# together.  The values are what a program of a few thousand lines needs
# (docs/onboard_compiler.md, "Memory").
SMALL = {
    "lexer.ad": [("MAX_TOKENS", 65536, 20480, r"tok_"),
                 ("STRBUF_SIZE", 524288, 98304, r"strbuf")],
    "parser.ad": [("MAX_NODES", 65536, 10240, r"nd_"),
                  ("P_CONST_MAX", 16384, 2048, r"p_const_")],
    "cfg.ad": [("CI_MAX", 16384, 2048, r"ci_"),
               ("BB_MAX", 8192, 512, r"bb_")],
    "codegen.ad": [("DUP_CAP", 262144, 8192, r"dup_n")],
    "ssa.ad": [("SSA_VAL_MAX", 65536, 4096, r"sv_"),
               ("SSA_ARG_MAX", 131072, 8192, r"arg_"),
               ("SSA_BB_MAX", 1024, 128, r"sb_")],
    "ssa_thumb.ad": [("TH_IMG_CAP", 1310720, 229376, r"th_img"),
                     ("TH_VAL_MAX", 65536, 4096, r"th_"),
                     ("TH_BB_MAX", 1024, 128, r"th_"),
                     ("TH_CFX_MAX", 32768, 4096, r"th_cfx_"),
                     ("TH_DFX_MAX", 32768, 4096, r"th_dfx_"),
                     ("TH_BFX_MAX", 16384, 4096, r"th_bfx_"),
                     ("TH_CE_MAX", 32768, 4096, r"th_ce_(?:off|len)"),
                     ("TH_FN_MAX", 8192, 2048, r"th_(?:fn_|ce_lo|ce_hi|wl)"),
                     ("TH_GLOB_MAX", 8192, 2048, r"th_goff"),
                     ("TH_RELOC_MAX", 8192, 1024, r"th_reloc")],
    "fused_driver_host_main.ad": [("DRV_SRC_CAP", 25165824, 196608, r"drv_src"),
                                  ("DRV_FILE_CAP", 4194304, 98304, r"drv_file"),
                                  ("DRV_EXP_CAP", 262144, 32768, r"drv_exp_buf"),
                                  ("DRV_DROP_MAX", 16384, 2048, r"drv_drop_"),
                                  ("DRV_PATHS_CAP", 65536, 16384, r"drv_paths")],
}
# exact lines that follow from the sizes above
SMALL_LINES = {
    # [block * NM_MAX + name]: SSA_BB_MAX * NM_MAX (256)
    "ssa.ad": [("ssa_curdef: Array[262144, uint32]", "ssa_curdef: Array[32768, uint32]"),
               ("ssa_incphi: Array[262144, uint32]", "ssa_incphi: Array[32768, uint32]")],
    # [instruction * CI_MAX_USE + k]: CI_MAX * CI_MAX_USE (16)
    "cfg.ad": [("ci_use: Array[262144, uint32]", "ci_use: Array[32768, uint32]")],
}


# Memory used in turns (size small): the merged source and the tokens are
# dead once the program is parsed, and the code generator's tables (the SSA
# values, the back end's per-value tables, the image) are needed only after
# that, so both sets live in one arena, adc_arena (adderc_main.ad calls
# adc_arena_init at the start and adc_arena_codegen, which zeroes the second
# set, after parsing).  Each array becomes a pointer into it; indexing a
# pointer is the same source.
OVERLAY_FIRST = ["drv_src", "drv_file", "tok_type", "tok_line", "tok_val_start",
                 "tok_val_len", "tok_num_val", "tok_is_float"]
OVERLAY_SECOND_RE = r"(sv_[a-z0-9_]*|arg_val|arg_pred|arg_next|ssa_curdef|ssa_incphi|th_img" \
    r"|th_slot|th_uses|th_kind|th_start|th_end|th_vnext|th_pos_head|th_alloca|th_free|th_active|th_kind_done)"
ESIZE = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4,
         "uint64": 8, "int64": 8}


def overlay(text):
    sets = ([], [])
    def repl(m, which):
        name, n, ty = m.group(1), int(m.group(2)), m.group(3)
        sets[which].append((name, n * ESIZE[ty], ty))
        return "\n%s: Ptr[%s] = cast[Ptr[%s]](0)" % (name, ty, ty)
    for name in OVERLAY_FIRST:
        text, k = re.subn(r"\n(%s): Array\[(\d+), (\w+)\]" % name, lambda m: repl(m, 0), text)
        if k != 1:
            raise SystemExit("[adderc_concat] overlay: %s declared %d times" % (name, k))
    text = re.sub(r"\n%s: Array\[(\d+), (\w+)\]" % OVERLAY_SECOND_RE,
                  lambda m: repl(m, 1), text)
    src = ["\n# generated by scripts/adderc_concat.py: arrays used in turns (see overlay())\n"]
    offs = []
    size = 0
    for which in (0, 1):
        o = 0
        for name, nb, ty in sets[which]:
            offs.append((name, o, ty))
            o = (o + nb + 7) & ~7
        size = max(size, o)
        if which == 0:
            first = o
    second = o
    src.append("ADC_ARENA: uint32 = %d\nadc_arena: Array[%d, uint64]\n\n" % (size, size // 8))
    src.append("def adc_arena_init():\n    a: uint64 = cast[uint64](&adc_arena[0])\n")
    for name, o, ty in offs:
        src.append("    %s = cast[Ptr[%s]](a + %d)\n" % (name, ty, o))
    src.append("\n\n# the code generator's tables start as zeros, as in .bss\n")
    src.append("def adc_arena_codegen():\n    i: uint32 = 0\n    while i < %d:\n"
               "        adc_arena[i] = 0\n        i = i + 1\n" % (second // 8))
    return text, "".join(src), first, second


def resize(mod, text, table):
    for const, old, new, prefix in table.get(mod, []):
        line = "\n%s: uint32 = %d" % (const, old)
        if text.count(line) != 1:
            raise SystemExit("[adderc_concat] %s: expected one '%s'" % (mod, line.strip()))
        text = text.replace(line, "\n%s: uint32 = %d" % (const, new))
        pat = re.compile(r"\n(%s[A-Za-z0-9_]*): Array\[%d," % (prefix, old))
        text, n = pat.subn(lambda m: "\n%s: Array[%d," % (m.group(1), new), text)
        if n == 0:
            raise SystemExit("[adderc_concat] %s: no %s* array of %d" % (mod, prefix, old))
    return text


def drop_defs(text, names):
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        m = re.match(r"def ([A-Za-z_][A-Za-z0-9_]*)\(", lines[i])
        if m and m.group(1) in names:
            i += 1
            while i < len(lines) and (lines[i] == "" or lines[i][0] in " \t#"):
                i += 1
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def adder_string(data):
    out = []
    for b in data:
        if b == 0x5C:
            out.append("\\\\")
        elif b == 0x22:
            out.append('\\"')
        elif b == 0x0A:
            out.append("\\n")
        elif b == 0x09:
            out.append("\\t")
        elif 0x20 <= b < 0x7F:
            out.append(chr(b))
        else:
            out.append("?")         # non-ASCII (in comments): one byte each
    return '"' + "".join(out) + '"'


def files_module(embeds, board, fp64):
    src = ["# generated by scripts/adderc_concat.py: the files adderc carries\n"]
    src.append("def adc_nfiles() -> uint32:\n    return %d\n\n" % len(embeds))
    for fn, idx in (("adc_file_name", 0), ("adc_file_data", 2)):
        src.append("def %s(i: uint32) -> Ptr[uint8]:\n" % fn)
        for k, e in enumerate(embeds):
            src.append("    if i == %d:\n        return %s\n" % (k, adder_string(e[idx])))
        src.append("    return cast[Ptr[uint8]](0)\n\n")
    src.append("def adc_file_len(i: uint32) -> uint32:\n")
    for k, e in enumerate(embeds):
        src.append("    if i == %d:\n        return %d\n" % (k, len(e[2])))
    src.append("    return 0\n\n")
    src.append("def adc_board_default() -> Ptr[uint8]:\n    return %s\n\n"
               % adder_string(board.encode()))
    src.append("def adc_fp64_default() -> uint32:\n    return %d\n" % fp64)
    return "".join(src)


def main(argv):
    out = None
    board = "qemu-mps2"
    fp64 = 1
    size = "small"
    embeds = []
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "-o":
            out = argv[i + 1]; i += 2
        elif a == "--board":
            board = argv[i + 1]; i += 2
        elif a == "--fp32":
            fp64 = 0; i += 1
        elif a == "--size":
            size = argv[i + 1]; i += 2
        elif a == "--embed":
            name, path = argv[i + 1].split("=", 1)
            with open(path, "rb") as f:
                embeds.append((name.encode(), path, f.read()))
            i += 2
        else:
            sys.stderr.write(__doc__)
            return 2
    if out is None:
        sys.stderr.write(__doc__)
        return 2
    for pre in ("adderc_prelude.ad", "adderc_softfp.ad"):
        with open(modpath(pre), "rb") as f:
            embeds.append((b"@adderc/" + pre.encode(), pre, f.read()))
    table = SMALL if size == "small" else {}
    chunks = ["# GENERATED by scripts/adderc_concat.py -- do not edit.\n"]
    for mod in MODULES:
        with open(modpath(mod)) as f:
            text = f.read()
        text = resize(mod, text, table)
        if size == "small":
            for old, new in SMALL_LINES.get(mod, []):
                if text.count("\n" + old) != 1:
                    raise SystemExit("[adderc_concat] %s: expected one '%s'" % (mod, old))
                text = text.replace("\n" + old, "\n" + new)
        text = strip_compiler_imports(text)
        text = re.sub(r"__syscall(\d)\(", r"adcx_sys\1(", text)
        chunks.append("\n# ===== begin %s =====\n%s\n# ===== end %s =====\n" % (mod, text, mod))
    with open(os.path.join(CDIR, "fused_driver_host_main.ad")) as f:
        drv = f.read()
    drv = drop_defs(drv, set(DRIVER_DROP))
    if drv.count("\ndef drv_resolve_module(") != 1:
        raise SystemExit("[adderc_concat] fused_driver_host_main.ad: drv_resolve_module not found")
    drv = drv.replace("\ndef drv_resolve_module(", "\ndef drv_resolve_module_cwd(")
    drv = resize("fused_driver_host_main.ad", drv, table)
    if size == "small":
        # drv_process_file's list of a file's imports, on the stack of every
        # level of the walk: 4 KB of names instead of 32 KB
        for old, new in (("    imp_names_buf: Array[32768, uint8]\n", "    imp_names_buf: Array[4096, uint8]\n"),
                         ("imp_buf_pos + mlen + 1 < 32768:", "imp_buf_pos + mlen + 1 < 4096:")):
            if drv.count(old) != 1:
                raise SystemExit("[adderc_concat] driver: expected one '%s'" % old.strip())
            drv = drv.replace(old, new)
    drv = strip_compiler_imports(drv)
    drv = re.sub(r"__syscall(\d)\(", r"adcx_sys\1(", drv)
    chunks.append("\n# ===== begin fused_driver_host_main.ad (adderc's part) =====\n%s\n" % drv)
    with open(modpath("adderc_main.ad")) as f:
        chunks.append("\n# ===== begin adderc_main.ad =====\n%s\n" % strip_compiler_imports(f.read()))
    chunks.append("\n# ===== begin adc_files.ad (generated) =====\n")
    chunks.append(files_module(embeds, board, fp64))
    whole = "".join(chunks)
    if size == "small":
        whole, arena, first, second = overlay(whole)
        whole += arena
    else:
        whole += ("\ndef adc_arena_init():\n    return\n\n"
                  "def adc_arena_codegen():\n    return\n")
    chunks = [whole]
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w") as f:
        f.write("".join(chunks))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
