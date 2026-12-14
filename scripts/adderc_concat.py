#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 David Hamner
"""scripts/adderc_concat.py -- the source of `adderc`, the compiler that runs on a
Hamnix Micro device (adder/adderc/: adderc_main.ad, ssa_thumb.ad;
docs/onboard_compiler.md), as one Adder file.

    python3 -I scripts/adderc_concat.py -o OUT.ad [--board NAME] [--fp32]
        [--embed NAME=PATH]... [--size small|large]

OUT.ad is the self-hosted compiler's front end (lexer, parser, ir, cfg,
regalloc, codegen, ssa: the modules host_ac has, unchanged but for their
tables: the large ones on a heap that grows, GROUPS below, the others
smaller, SMALL), the Thumb-2 back end ssa_thumb.ad, the import merging of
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
# together.  These are the tables that stay a fixed size; the large ones are
# in GROUPS below and take what the program needs.
SMALL = {
    "parser.ad": [("P_CONST_MAX", 16384, 2048, r"p_const_")],
    "cfg.ad": [("CI_MAX", 16384, 2048, r"ci_"),
               ("BB_MAX", 8192, 512, r"bb_")],
    "codegen.ad": [("DUP_CAP", 262144, 8192, r"dup_n"),
                   ("PS_AUDIT_MAX", 4096, 256, r"ps_audit_"),
                   ("MAX_STRUCT_FIELDS", 4096, 1024, r"sf_")],
    "ssa_thumb.ad": [("TH_FN_MAX", 8192, 2048, r"th_(?:fn_|ce_lo|ce_hi|wl)"),
                     ("TH_GLOB_MAX", 8192, 2048, r"th_goff"),
                     ("TH_RELOC_MAX", 8192, 1024, r"th_reloc")],
    "fused_driver_host_main.ad": [("DRV_EXP_CAP", 262144, 32768, r"drv_exp_buf"),
                                  ("DRV_DROP_MAX", 16384, 2048, r"drv_drop_"),
                                  ("DRV_PATHS_CAP", 65536, 16384, r"drv_paths")],
}
# exact lines that follow from the sizes above
SMALL_LINES = {
    # [instruction * CI_MAX_USE + k]: CI_MAX * CI_MAX_USE (16)
    "cfg.ad": [("ci_use: Array[262144, uint32]", "ci_use: Array[32768, uint32]")],
    # the paths of the closure's files, in order
    "fused_driver_host_main.ad": [
        ("drv_order_buf: Array[131072, uint8]", "drv_order_buf: Array[16384, uint8]"),
        ("        while self_path[cp] != 0 and drv_order_pos < 131072 - 1:",
         "        while self_path[cp] != 0 and drv_order_pos < 16384 - 1:")],
}

# Tables that take the size the program needs (size small).  Each group is a
# set of parallel arrays with one capacity, the constant named; the arrays
# become pointers into one heap (adderc_main.ad: adc_relayout), laid out in
# the order below, and a group grows when the check that used to refuse the
# program is reached: that check gets `and adc_grow(G) == 0` (HOOKS).  A
# group's own arrays stay where they are when it grows; everything above
# moves up.  So the order is by lifetime: the source text first (the lexer
# keeps a pointer into it, and nothing below it changes while it is read),
# the tables of one function and the output image last.
#   (group, capacity constant, its on-disk value, array names)
GROUPS = [
    ("FILE", "DRV_FILE_CAP", 4194304, r"drv_file"),
    ("SRC", "DRV_SRC_CAP", 25165824, r"drv_src"),
    ("STR", "STRBUF_SIZE", 524288, r"strbuf"),
    ("TOK", "MAX_TOKENS", 65536, r"tok_(?:type|line|val_start|val_len|num_val|is_float)"),
    ("ND", "MAX_NODES", 65536, r"nd_[a-z0-9_]+"),
    ("CE", "TH_CE_MAX", 32768, r"th_ce_(?:off|len)"),
    ("CFX", "TH_CFX_MAX", 32768, r"th_cfx_[a-z]+"),
    ("DFX", "TH_DFX_MAX", 32768, r"th_dfx_[a-z]+"),
    ("BFX", "TH_BFX_MAX", 16384, r"th_bfx_[a-z]+"),
    ("SV", "SSA_VAL_MAX", 65536, r"sv_[a-z0-9_]+|thv_[a-z0-9_]+"),
    ("ARG", "SSA_ARG_MAX", 131072, r"arg_(?:val|pred|next)"),
    ("BB", "SSA_BB_MAX", 1024, r"sb_[a-z0-9_]+|ssa_curdef|ssa_incphi|thb_[a-z0-9_]+"),
    ("IMG", "TH_IMG_CAP", 1310720, r"th_img"),
]
# Tables whose elements are small numbers, kept in bytes on the device: a
# token's type (TOK_*: under 256) and its float flag, a node's kind (ND_*) and
# its volatile flag.  A sixth of the token table, a twelfth of the nodes.
RETYPE = [("lexer.ad", "tok_type", "uint32", "uint8"),
          ("lexer.ad", "tok_is_float", "uint32", "uint8"),
          ("parser.ad", "nd_kind", "uint32", "uint8"),
          ("parser.ad", "nd_tvol", "uint32", "uint8")]


def retype(mod, text):
    for m, name, old, new in RETYPE:
        if m != mod:
            continue
        pat = re.compile(r"\n%s: Array\[(\d+), %s\]" % (name, old))
        text, n = pat.subn(lambda mm: "\n%s: Array[%s, %s]" % (name, mm.group(1), new), text)
        if n != 1:
            raise SystemExit("[adderc_concat] %s: expected one %s array of %s" % (mod, name, old))
    return text


# the checks that become growth: (module, the line as it is (with the line
# before it where it is not the only one), and|or, group)
HOOKS = [
    ("lexer.ad", "    if tok_count >= MAX_TOKENS:", "and", "TOK"),
    ("lexer.ad", "    if strbuf_pos < STRBUF_SIZE - 1:", "or", "STR"),
    ("parser.ad", "    if nd_count >= MAX_NODES:", "and", "ND"),
    ("ssa.ad", "    if sv_count >= SSA_VAL_MAX:", "and", "SV"),
    ("ssa.ad", "    if sb_count >= SSA_BB_MAX:", "and", "BB"),
    ("ssa.ad", "    if arg_count >= SSA_ARG_MAX:", "and", "ARG"),
    ("ssa_thumb.ad", "    if TH_HDR + th_len + 2 > TH_IMG_CAP:", "and", "IMG"),
    ("ssa_thumb.ad", "    if th_cfx_n >= TH_CFX_MAX:", "and", "CFX"),
    ("ssa_thumb.ad", "    if th_dfx_n >= TH_DFX_MAX:", "and", "DFX"),
    ("ssa_thumb.ad", "    if th_bfx_n >= TH_BFX_MAX:", "and", "BFX"),
    ("ssa_thumb.ad", "    if th_ce_n >= TH_CE_MAX:", "and", "CE"),
    ("fused_driver_host_main.ad", "def drv_src_put(c: uint8):\n    if drv_src_len < DRV_SRC_CAP - 1:", "or", "SRC"),
]
ESIZE = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4,
         "uint64": 8, "int64": 8}


def hook(mod, text):
    for m, line, how, grp in HOOKS:
        if m != mod:
            continue
        if text.count("\n" + line + "\n") != 1:
            raise SystemExit("[adderc_concat] %s: expected one '%s'" % (mod, line.strip()))
        g = [x[0] for x in GROUPS].index(grp)
        if how == "and":        # a refusal: refuse only when the group cannot grow
            repl = "%s and adc_grow(%d) == 0:" % (line[:-1], g)
        else:                   # room to write: or make room
            repl = "%s or adc_grow(%d) != 0:" % (line[:-1], g)
        text = text.replace("\n" + line + "\n", "\n" + repl + "\n")
    return text


def groups(whole):
    """The arrays of GROUPS as pointers, and the generated module that names
    them to adc_relayout."""
    arrs = []                   # (name, group index, bytes per unit of capacity, type)
    for gi, (gname, const, disk, names) in enumerate(GROUPS):
        line = "\n%s: uint32 = %d" % (const, disk)
        if whole.count(line) != 1:
            raise SystemExit("[adderc_concat] expected one '%s'" % line.strip())
        whole = whole.replace(line, "\n%s: uint32 = 0" % const)
        found = []

        def repl(m, gi=gi, disk=disk, found=found):
            name, n, ty = m.group(1), int(m.group(2)), m.group(3)
            if n % disk != 0:
                raise SystemExit("[adderc_concat] %s[%d] is not sized by %d" % (name, n, disk))
            found.append((name, gi, (n // disk) * ESIZE[ty], ty))
            return "\n%s: Ptr[%s] = cast[Ptr[%s]](0)" % (name, ty, ty)
        whole = re.sub(r"\n(%s): Array\[(\d+), (\w+)\]" % names, repl, whole)
        if not found:
            raise SystemExit("[adderc_concat] group %s has no arrays" % gname)
        arrs += found
    src = ["\n# generated by scripts/adderc_concat.py: the tables that grow (see GROUPS)\n"]
    src.append("ADC_NARR: uint32 = %d\nADC_NGRP: uint32 = %d\n" % (len(arrs), len(GROUPS)))
    src.append("adc_off: Array[%d, uint32]\nadc_unit: Array[%d, uint32]\nadc_grp: Array[%d, uint32]\n"
               % (len(arrs), len(arrs), len(arrs)))
    src.append("adc_cap: Array[%d, uint32]\n\n" % len(GROUPS))
    src.append("def adc_tables():\n")
    for i, (name, gi, unit, ty) in enumerate(arrs):
        src.append("    adc_unit[%d] = %d\n    adc_grp[%d] = %d\n" % (i, unit, i, gi))
    src.append("\n\ndef adc_setptr(i: uint32, a: uint64):\n")
    for i, (name, gi, unit, ty) in enumerate(arrs):
        src.append("    %s i == %d:\n        %s = cast[Ptr[%s]](a)\n" % ("if" if i == 0 else "elif", i, name, ty))
    src.append("\n\ndef adc_setcap(g: uint32, n: uint32):\n")
    for gi, (gname, const, disk, names) in enumerate(GROUPS):
        src.append("    %s g == %d:\n        %s = n\n" % ("if" if gi == 0 else "elif", gi, const))
    src.append("\n\n")
    for gi, (gname, const, disk, names) in enumerate(GROUPS):
        src.append("ADC_G_%s: uint32 = %d\n" % (gname, gi))
    return whole, "".join(src)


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
        if size == "small":
            text = hook(mod, text)
            text = retype(mod, text)
        text = strip_compiler_imports(text)
        text = re.sub(r"__syscall(\d)\(", r"adcx_sys\1(", text)
        chunks.append("\n# ===== begin %s =====\n%s\n# ===== end %s =====\n" % (mod, text, mod))
    with open(os.path.join(CDIR, "fused_driver_host_main.ad")) as f:
        drv = f.read()
    drv = drop_defs(drv, set(DRIVER_DROP))
    if drv.count("\ndef drv_resolve_module(") != 1:
        raise SystemExit("[adderc_concat] fused_driver_host_main.ad: drv_resolve_module not found")
    drv = drv.replace("\ndef drv_resolve_module(", "\ndef drv_resolve_module_cwd(")
    # comments are not copied into the merged text (adderc_main.ad's drv_copy_comment)
    if drv.count("\ndef drv_copy_comment(") != 1:
        raise SystemExit("[adderc_concat] fused_driver_host_main.ad: drv_copy_comment not found")
    drv = drv.replace("\ndef drv_copy_comment(", "\ndef drv_copy_comment_whole(")
    drv = resize("fused_driver_host_main.ad", drv, table)
    if size == "small":
        drv = hook("fused_driver_host_main.ad", drv)
        for old, new in SMALL_LINES["fused_driver_host_main.ad"]:
            if drv.count("\n" + old) != 1:
                raise SystemExit("[adderc_concat] driver: expected one '%s'" % old.strip())
            drv = drv.replace("\n" + old, "\n" + new)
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
        whole, gen = groups(whole)
        whole += gen
    else:
        # fixed tables (the PC's sizes): nothing grows
        whole += ("\nADC_NARR: uint32 = 0\nADC_NGRP: uint32 = 1\nadc_off: Array[1, uint32]\n"
                  "adc_unit: Array[1, uint32]\nadc_grp: Array[1, uint32]\nadc_cap: Array[1, uint32]\n\n"
                  "def adc_tables():\n    return\n\n\ndef adc_setptr(i: uint32, a: uint64):\n    return\n\n\n"
                  "def adc_setcap(g: uint32, n: uint32):\n    return\n\n\n"
                  + "".join("ADC_G_%s: uint32 = %d\n" % (g[0], i) for i, g in enumerate(GROUPS)))
    chunks = [whole]
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w") as f:
        f.write("".join(chunks))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
