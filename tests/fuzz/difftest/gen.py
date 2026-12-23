# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 David Hamner
"""tests/fuzz/difftest/gen.py -- random, well-defined Adder programs, each
rendered twice: as Adder source and as an equivalent C program (the oracle).

The Adder text is one; the C oracle exists for two rule sets, because the
language has two (LANGUAGE.md "Signedness of operations" and "The frozen
bootstrap"):

  "current"  the rules of LANGUAGE.md since 2026-12-07, which the LLVM lane,
             thumbv7em and adderc follow: an operand narrower than 32 bits is
             promoted to int32; `a op b` and `a if c else b` are done in the
             common type of the promoted operands, `-x`, `~x`, `x << n`,
             `x >> n` in the promoted type of x; an operation in a 32-bit
             type wraps at 32 bits; the operands of a comparison and of
             `/ // %` are converted to that type first, which also decides
             signed or unsigned; an untyped literal takes the other
             operand's type (an expression of literals only is an int64);
             an integer -> float conversion is signed or unsigned by the
             operand's type under these rules.
  "frozen"   the rules before that date, which the Python seed and the
             hand-written x86_64 back end keep for ever: arithmetic is done
             on the 64-bit words and wraps at 64 bits; `/ % >> < <= > >=`
             are signed or unsigned by the common type of the operands'
             declared (unpromoted) types.

In both, every generated program is free of undefined behaviour under the
Adder value model (LANGUAGE.md, docs/cortex_m7.md):

  * every integer value is held in a 64-bit two's-complement word; a load
    sign- or zero-extends by the declared type, a store truncates to it,
    and `cast[T](x)` truncates and re-extends;
  * division and modulo truncate towards zero; divisors are never zero and
    never -1 under a minimum dividend (in either rule set); shift counts
    are 0..63, also for a 32-bit left operand: LANGUAGE.md does not say
    what a count of 32 or more gives there, and the "current" oracle models
    what the lanes do (the shift is done on the 64-bit word of the left
    operand and the result is cut to the type: `u32 << 40` is 0, `i32 >> 40`
    is 0 or -1);
  * float operations are IEEE; a float is converted to an integer only after
    it is clamped into the target's range;
  * operands are side-effect free (calls inside expressions go to functions
    that write nothing), because Adder evaluates a binary operator's RIGHT
    operand first;
  * every loop has a constant trip bound.

The program prints one line per checked value (a decimal uint64; floats as
their IEEE bit pattern, any NaN as one canonical pattern).

The generator makes the same random draws in the same order for both rule
sets, so the Adder text does not depend on the rule set. The C text is built
once, with the places where the rule sets differ marked (see dual()), and
resolved for one rule set at the end.

Usage as a module: `Program(seed, features, size, rules).render()` ->
(adder_src, c_src) for that rule set ("current" by default);
`Program(...).render_both()` -> (adder_src, c_current, c_frozen).
"""

import random
import re

INT_TYPES = ["int8", "uint8", "int16", "uint16", "int32", "uint32", "int64", "uint64"]
FLOAT_TYPES = ["float64", "float32"]
BITS = {"int8": 8, "uint8": 8, "int16": 16, "uint16": 16, "int32": 32, "uint32": 32,
        "int64": 64, "uint64": 64, "bool": 8, "float32": 32, "float64": 64}
CTYPE = {"int8": "int8_t", "uint8": "uint8_t", "int16": "int16_t", "uint16": "uint16_t",
         "int32": "int32_t", "uint32": "uint32_t", "int64": "int64_t", "uint64": "uint64_t",
         "bool": "uint8_t", "float32": "float", "float64": "double"}

# Every feature can be switched off (run.py --no-FEATURE) to isolate a bug
# class or to get past a known one.
ALL_FEATURES = [
    "float64",      # float64 values, arithmetic, conversions
    "float32",      # float32 values
    "f32lit",       # bare float literals in float32 context (no cast)
    "structs",      # classes: locals, globals, fields
    "structarr",    # arrays of classes, &a[i], Ptr[Class] arithmetic
    "nested",       # a class field that is itself a class
    "arrfield",     # an Array[N, T] field inside a class
    "ptrs",         # Ptr[T] locals and parameters, p[i]
    "ptrarith",     # p + k and q - p on Ptr[T]
    "globals",      # scalar globals with initialisers, global arrays
    "manyargs",     # functions with up to 12 parameters
    "recursion",    # bounded recursive functions
    "loops",        # while / do-while / for-range, break / continue
    "earlyret",     # return from inside loops and branches
    "divmod",       # / and % (guarded)
    "shifts",       # << and >> (counts 0..63)
    "ternary",      # `a if c else b`
    "augassign",    # op= on locals, fields, elements
    "chaincmp",     # a < b < c
    "bareint",      # bare integer literals as operands (not cast[T](lit))
    "forarr",       # for x in array
    "localarr",     # local Array[N, T]
    "dowhile",      # do: ... while c
    "forrange",     # for i in range(...)
    "f32global",    # float32 globals
    "localfarr",    # local Array[N, float32/float64]
    "ptrfloat",     # Ptr[float64] / Ptr[float32] locals and parameters
    "u64float",     # uint64 <-> float conversions of values >= 2^63
    "arr2d",        # two-dimensional integer arrays, global and local
    "ptrint",       # Ptr[T] <-> uint64 casts and indexing through the result
    "cabi",         # some functions are `extern "C" def` (LLVM lane; the seed refuses them)
    "mixsign",      # `/ % >> < <= > >=` (and /= %= >>=) on operands of two integer types
    "arrinit",      # local arrays initialised from a list (`= [a, b]`; the rest is zero)
    "fnptr",        # main calls some functions through a Fn[...] pointer (its own draws:
                    # the program is otherwise the same as without it)
]

# Feature sets that keep programs inside one lane's accepted subset.
PROFILES = {
    "all": ["cabi"],
    # the LLVM lane (and so thumbv7em, which has no fallback backend)
    "llvm": ["ternary", "forrange", "f32global", "localfarr", "forarr", "cabi"],
    # extern "C" functions; the seed lane refuses the whole program
    "cabi": ["ternary", "forrange", "f32global", "localfarr", "forarr"],
    # (kept for old command lines: the seed's uint64 <-> float limit is fixed)
    "seed": [],
    "native": ["ternary", "f32global", "localfarr", "ptrfloat", "forarr",
               "float32", "structarr", "nested", "arrfield", "manyargs", "fnptr"],
}

INT_MIN = {t: (-(1 << (BITS[t] - 1)) if t[0] == "i" else 0) for t in INT_TYPES}
INT_MAX = {t: ((1 << (BITS[t] - 1)) - 1 if t[0] == "i" else (1 << BITS[t]) - 1) for t in INT_TYPES}

# Safe float ranges for a float -> T conversion (inside T, exactly
# representable as a double, so `cast[T]` of the clamped value is defined).
FCLAMP = {
    "int8": ("-128.0", "127.0"), "uint8": ("0.0", "255.0"),
    "int16": ("-32768.0", "32767.0"), "uint16": ("0.0", "65535.0"),
    "int32": ("-2147483648.0", "2147483647.0"), "uint32": ("0.0", "4294967295.0"),
    "int64": ("-9223372036854774784.0", "9223372036854774784.0"),
    "uint64": ("0.0", "18446744073709549568.0"),
}


def is_int(t):
    return t in INT_TYPES


def is_signed(t):
    return t in INT_TYPES and t[0] == "i"


def is_float(t):
    return t in FLOAT_TYPES


def common_type(a, b):
    """The common type of integer types a and b (LANGUAGE.md "Signedness of
    operations"): the wider one if both have one sign; if not, the signed one
    when it is wider than the unsigned one, else the unsigned one."""
    if is_signed(a) == is_signed(b):
        return a if BITS[a] >= BITS[b] else b
    sg, un = (a, b) if is_signed(a) else (b, a)
    return sg if BITS[sg] > BITS[un] else un


RULES = ("current", "frozen")

# The static type of an expression of literals only under the current rules:
# it takes the other operand's promoted type; alone it is an int64.
U = "untyped"


def promote(st):
    """C's integer promotion (LANGUAGE.md): a type narrower than 32 bits
    (and bool) becomes int32."""
    if st == U:
        return U
    return "int32" if BITS[st] < 32 else st


def common_st(a, b):
    """The type `a op b` is done in under the current rules: the common type
    of the promoted types; an untyped operand takes the other one's."""
    a, b = promote(a), promote(b)
    if a == U:
        return b
    if b == U:
        return a
    return common_type(a, b)


def st_signed(st):
    return st == U or is_signed(st)


def kwrap(T, body):
    """C text that cuts the uint64_t `body` to the promoted type T and extends
    it again (nothing to do for a 64-bit or untyped T)."""
    if T == U or BITS[T] == 64:
        return body
    return f"((uint64_t)({CTYPE[T]})({body}))"


def dual(ftmpl, ktmpl, *kids):
    """C text for both rule sets: ftmpl is the frozen oracle's text, ktmpl the
    current one's, each with one `@` per sub-expression of `kids`, in the
    same order. Only the text between the sub-expressions is stored twice
    (between marker characters), so nesting does not multiply the text;
    resolve() picks one side."""
    fs, ks = ftmpl.split("@"), ktmpl.split("@")
    assert len(fs) == len(ks) == len(kids) + 1, (ftmpl, ktmpl)
    out = []
    for i, (f, k) in enumerate(zip(fs, ks)):
        out.append(f if f == k else f"\x01{f}\x02{k}\x03")
        if i < len(kids):
            out.append(kids[i])
    return "".join(out)


_DUAL = re.compile("\x01([^\x01-\x03]*)\x02([^\x01-\x03]*)\x03")


def resolve(text, rules):
    """The C text of one rule set."""
    g = 2 if rules == "current" else 1
    out = _DUAL.sub(lambda m: m.group(g), text)
    assert not re.search("[\x01-\x03]", out)
    return out


class E:
    """A generated expression: Adder text, C text, Adder type.

    C text of an integer or bool expression is a uint64_t-valued expression
    holding the 64-bit word; of a float expression a double/float value.
    It carries both rule sets (see dual()).

    `t` is the type the generator asked for (the frozen rules' type); `st` is
    the expression's static type under the current rules (LANGUAGE.md's
    table: U for an expression of literals only, int32 for an operation on
    narrow operands, ...). Under the current rules the C text holds the
    value sign- or zero-extended from `st`."""
    __slots__ = ("a", "c", "t", "lit", "st")

    def __init__(self, a, c, t, lit=None, st=None):
        self.a, self.c, self.t, self.lit = a, c, t, lit
        self.st = t if st is None else st


class Struct:
    def __init__(self, name, fields):
        self.name = name
        self.fields = fields        # list of (fname, kind, type)  kind: s|a|n


class Var:
    """A storage location the generator may read or write.

    kind: 'scalar' (t is a scalar type), 'arr' (t = elem type, n = length),
    'struct' (t = Struct), 'sarr' (array of Struct, n), 'ptr' (pointer to
    scalar elem t with `n` valid elements from the pointer), 'sptr' (pointer
    to Struct with n valid elements)."""
    def __init__(self, name, kind, t, n=0, writable=True, cname=None):
        self.name, self.kind, self.t, self.n = name, kind, t, n
        self.writable = writable
        self.cname = cname or name


class Func:
    def __init__(self, name, params, ret, pure):
        self.name, self.params, self.ret, self.pure = name, params, ret, pure


class Program:
    def __init__(self, seed, features=None, size=1.0, rules="current"):
        if rules not in RULES:
            raise ValueError(f"rules must be one of {RULES}")
        self.rules = rules
        self.r = random.Random(seed)
        self.rp = random.Random(seed * 2654435761 + 12345)   # fnptr's draws
        self.seed = seed
        self.f = set(ALL_FEATURES if features is None else features)
        self.size = size
        self.structs = []
        self.globals = []           # Var
        self.funcs = []             # Func, in definition order
        self.ad = []                # Adder output lines
        self.cc = []                # C output lines
        self.nid = 0
        self.scopes = []            # list of lists of Var
        self.cur = None             # current Func
        self.loop_depth = 0
        self.in_main = False

    # ------------------------------------------------------------ helpers
    def has(self, f):
        return f in self.f

    def uid(self, p):
        self.nid += 1
        return f"{p}{self.nid}"

    def chance(self, p):
        return self.r.random() < p

    def scalar_types(self, allow_float=True):
        ts = list(INT_TYPES)
        if allow_float and self.has("float64"):
            ts += ["float64"]
        if allow_float and self.has("float32"):
            ts += ["float32"]
        return ts

    def pick_type(self, allow_float=True):
        ts = self.scalar_types(allow_float)
        # bias to the interesting widths
        return self.r.choice(ts + ["int32", "int64", "uint32", "uint8"])

    def emit(self, ind, a, c):
        if a is not None:
            self.ad.append("    " * ind + a)
        if c is not None:
            self.cc.append("    " * ind + c)

    def visible(self):
        out = list(self.globals)
        for s in self.scopes:
            out.extend(s)
        return out

    def declare(self, v):
        self.scopes[-1].append(v)

    # ------------------------------------------------------------ literals
    def int_lit(self, t):
        r = self.r
        lo, hi = INT_MIN[t], INT_MAX[t]
        k = r.random()
        if k < 0.25:
            v = r.choice([0, 1, 2, 3, 7, 10, 100])
        elif k < 0.45:
            v = r.choice([lo, hi, lo + 1, hi - 1, -1, -2, 0x55, 0x80, 0x7F, 0xFF])
        elif k < 0.6:
            v = r.choice([1 << b for b in range(BITS[t])] + [(1 << b) - 1 for b in range(1, BITS[t])])
        else:
            v = r.randint(lo, hi) if r.random() < 0.5 else r.randint(max(lo, -1000), min(hi, 1000))
        if v < lo or v > hi:
            v = v % (hi + 1) if lo == 0 else max(lo, min(hi, v))
        return v

    def ilit_e(self, t, v=None, bare=None):
        if v is None:
            v = self.int_lit(t)
        cval = self.c_int_const(v)
        if bare is None:
            bare = self.has("bareint") and self.chance(0.5)
        txt = str(v) if v >= 0 or self.chance(0.7) else f"-{-v}"
        if self.chance(0.15) and v >= 0:
            txt = hex(v)
        if bare and 0 <= v < (1 << 31):
            return E(txt, f"(uint64_t)({cval})", t, lit=v, st=U)
        return E(f"cast[{t}]({txt})", f"(uint64_t)({CTYPE[t]})({cval})", t)

    @staticmethod
    def c_int_const(v):
        if v < 0:
            if v == -(1 << 63):
                return "(-9223372036854775807LL - 1)"
            return f"({v}LL)"
        return f"{v}ULL"

    FLOAT_LITS = ["0.0", "1.0", "2.0", "0.5", "1.5", "-0.25", "3.0", "0.1", "100.0",
                  "1000000.0", "0.001", "123.456", "16777217.0", "1e10", "2.5e-3",
                  "4294967296.0", "9007199254740993.0", "-7.75", "65536.5", "1e300", "3.4e38"]

    def flit_e(self, t):
        s = self.r.choice(self.FLOAT_LITS)
        neg = s.startswith("-")
        body = s[1:] if neg else s
        a = f"-{body}" if neg else body
        cbody = body if "." in body or "e" in body else body + ".0"
        c = f"(-{cbody})" if neg else cbody
        if t == "float32":
            # A bare float literal is a float64 (it promotes a float32 operand,
            # as in the seed); bare ones only initialise float32 variables
            # (see stmt), where the value is converted.
            return E(f"cast[float32]({a})", f"((float)({c}))", t)
        return E(a, f"((double)({c}))", t)

    # ------------------------------------------------------------ reads
    def readable(self, t):
        """Places that hold a value of scalar type t: list of E builders."""
        out = []
        for v in self.visible():
            if v.kind == "scalar" and v.t == t:
                out.append(lambda v=v: self.load_scalar(v.name, v.cname, t))
            elif v.kind == "arr" and v.t == t:
                out.append(lambda v=v: self.elem_read(v))
            elif v.kind == "ptr" and v.t == t:
                out.append(lambda v=v: self.ptr_read(v))
                if self.has("ptrint"):
                    out.append(lambda v=v: self.ptrint_read(v))
            elif v.kind == "arr2" and v.t == t:
                out.append(lambda v=v: self.elem2_read(v))
            elif v.kind in ("struct", "sarr", "sptr"):
                for path_a, path_c, ft in self.struct_paths(v):
                    if ft == t:
                        out.append(lambda pa=path_a, pc=path_c: self.wrap_load(pa, pc, t))
        return out

    def wrap_load(self, a, c, t):
        if is_float(t):
            return E(a, f"({c})", t)
        return E(a, f"((uint64_t)({c}))", t)

    def load_scalar(self, an, cn, t):
        return self.wrap_load(an, cn, t)

    def idx_e(self, n, depth=1):
        """An int64 index expression in [0, n)."""
        r = self.r
        if n == 1 or self.chance(0.4):
            k = r.randrange(n)
            return f"{k}", f"{k}"
        if depth <= 0:
            # a scalar variable reduced modulo n (no nested element reads)
            sc = [v for v in self.visible() if v.kind == "scalar" and is_int(v.t)]
            if not sc:
                k = r.randrange(n)
                return f"{k}", f"{k}"
            v = r.choice(sc)
            return (f"cast[int64](cast[uint64]({v.name}) % cast[uint64]({n}))",
                    f"(int64_t)((uint64_t)({v.cname}) % {n}ULL)")
        # a loop variable or an arbitrary int expression reduced modulo n
        e = self.expr(r.choice(INT_TYPES), depth)
        return (f"cast[int64](cast[uint64]({e.a}) % cast[uint64]({n}))",
                f"(int64_t)((uint64_t)({e.c}) % {n}ULL)")

    def elem2_read(self, v):
        ia, ic = self.idx_e(v.n, 0)
        ja, jc = self.idx_e(v.m, 0)
        return self.wrap_load(f"{v.name}[{ia}][{ja}]", f"{v.cname}[{ic}][{jc}]", v.t)

    def ptrint_read(self, v):
        """p through an integer: cast[Ptr[T]](cast[uint64](p) + k*sizeof(T))[0]"""
        k = self.r.randrange(v.n)
        sz = BITS[v.t] // 8
        return self.wrap_load(
            f"cast[Ptr[{v.t}]](cast[uint64]({v.name}) + cast[uint64]({k * sz}))[0]",
            f"{v.cname}[{k}]", v.t)

    def elem_read(self, v):
        ia, ic = self.idx_e(v.n, 0)
        return self.wrap_load(f"{v.name}[{ia}]", f"{v.cname}[{ic}]", v.t)

    def ptr_read(self, v):
        ia, ic = self.idx_e(v.n, 0)
        return self.wrap_load(f"{v.name}[{ia}]", f"{v.cname}[{ic}]", v.t)

    def struct_paths(self, v, want_writable=False):
        """(adder_path, c_path, type) for every scalar leaf reachable from v."""
        outs = []
        if v.kind == "struct":
            bases = [(v.name, v.cname)]
            st = v.t
        elif v.kind == "sarr":
            ia, ic = self.idx_e(v.n, 0)
            bases = [(f"{v.name}[{ia}]", f"{v.cname}[{ic}]")]
            st = v.t
        else:  # sptr
            ia, ic = self.idx_e(v.n, 0)
            bases = [(f"{v.name}[{ia}]", f"{v.cname}[{ic}]")]
            st = v.t
        for ba, bc in bases:
            self._leaves(st, ba, bc, outs)
        return outs

    def _leaves(self, st, ba, bc, outs):
        for fname, kind, ft in st.fields:
            if kind == "s":
                outs.append((f"{ba}.{fname}", f"{bc}.{fname}", ft))
            elif kind == "a":
                et, n = ft
                k = self.r.randrange(n)
                outs.append((f"{ba}.{fname}[{k}]", f"{bc}.{fname}[{k}]", et))
            elif kind == "n":
                self._leaves(ft, f"{ba}.{fname}", f"{bc}.{fname}", outs)

    # ------------------------------------------------------------ expressions
    def expr(self, t, depth):
        if t == "bool":
            return self.bool_expr(depth)
        if is_float(t):
            return self.float_expr(t, depth)
        return self.int_expr(t, depth)

    def leaf(self, t):
        cands = self.readable(t)
        if cands and self.chance(0.75):
            return self.r.choice(cands)()
        if is_float(t):
            return self.flit_e(t)
        return self.ilit_e(t)

    def pure_call(self, t, depth):
        fs = [f for f in self.funcs if f.pure and f.ret == t and f is not self.cur]
        if not fs:
            return None
        f = self.r.choice(fs)
        aa = self.call_args(f, depth)
        if aa is None:
            return None
        args_a, args_c = aa
        a = f"{f.name}({', '.join(args_a)})"
        c = f"{f.name}({', '.join(args_c)})"
        if is_float(t):
            return E(a, c, t)
        return E(a, f"((uint64_t){c})", t)

    def call_args(self, f, depth):
        """Argument lists (adder, c) for a call to f, or None."""
        args_a, args_c = [], []
        for i, (pn, pt) in enumerate(f.params):
            if i == 0 and getattr(f, "recursive", False):
                k = self.r.randint(0, 12)
                args_a.append(str(k))
                args_c.append(str(k))
                continue
            e = self.arg_expr(pt, depth)
            if e is None:
                return None
            args_a.append(e.a)
            args_c.append(e.c)
        return args_a, args_c

    def arg_expr(self, pt, depth):
        if isinstance(pt, tuple):       # pointer parameter
            return self.ptr_arg(pt)
        e = self.expr(pt, depth)
        if is_int(pt):
            return E(e.a, f"(({CTYPE[pt]})({e.c}))", pt)
        return e

    def ptr_arg(self, pt):
        _, kind, et, need = pt
        cands = []
        for v in self.visible():
            if kind == "ptr" and v.kind == "arr" and v.t == et and v.n >= need:
                for k in range(v.n - need + 1):
                    cands.append((f"&{v.name}[{k}]", f"&{v.cname}[{k}]"))
            if kind == "ptr" and v.kind == "ptr" and v.t == et and v.n >= need:
                cands.append((v.name, v.cname))
            if kind == "sptr" and v.kind == "sarr" and v.t is et and v.n >= need:
                for k in range(v.n - need + 1):
                    cands.append((f"&{v.name}[{k}]", f"&{v.cname}[{k}]"))
            if kind == "sptr" and v.kind == "sptr" and v.t is et and v.n >= need:
                cands.append((v.name, v.cname))
            if kind == "sptr" and v.kind == "struct" and v.t is et and need == 1:
                cands.append((f"&{v.name}", f"&{v.cname}"))
            if kind == "ptr" and v.kind == "scalar" and v.t == et and need == 1 \
                    and not self.cur_is_param(v):
                cands.append((f"&{v.name}", f"&{v.cname}"))
        if not cands:
            return None
        a, c = self.r.choice(cands)
        return E(a, c, pt)

    def cur_is_param(self, v):
        return self.cur is not None and any(v.name == pn for pn, _ in self.cur.params)

    def int_expr(self, t, depth):
        r = self.r
        if depth <= 0:
            return self.leaf(t)
        k = r.random()
        if k < 0.18:
            return self.leaf(t)
        if k < 0.55:
            return self.int_binop(t, depth)
        if k < 0.62:
            # `-x` / `~x` keep x's type (and its 64-bit word is not narrowed)
            e = self.typed(self.int_expr(t, depth - 1))
            op = r.choice(["-", "~"])
            # current rules: done in the promoted type of x, and wrapped
            T = promote(e.st)
            if self.chance(0.3):
                return E(f"cast[{t}]({op}({e.a}))",
                         dual(f"((uint64_t)({CTYPE[t]})({op}(@)))",
                              f"((uint64_t)({CTYPE[t]})({kwrap(T, f'({op}(@))')}))", e.c), t)
            # (literals only stay untyped: e.lit is not None marks it)
            return E(f"({op}({e.a}))",
                     dual(f"((uint64_t)({op}(@)))", kwrap(T, f"((uint64_t)({op}(@)))"), e.c), t,
                     lit=0 if e.lit is not None else None, st=T)
        if k < 0.74:
            # conversion from another integer type
            st = r.choice(INT_TYPES)
            e = self.int_expr(st, depth - 1)
            return E(f"cast[{t}]({e.a})", f"((uint64_t)({CTYPE[t]})({e.c}))", t)
        if k < 0.80 and (self.has("float64") or self.has("float32")):
            ft = r.choice([x for x in FLOAT_TYPES if self.has(x)])
            e = self.float_expr(ft, depth - 1)
            lo, hi = FCLAMP[t]
            if t == "uint64" and not self.has("u64float"):
                hi = "9223372036854774784.0"
            if ft == "float64":
                ca = f"fcl64({e.a}, {lo}, {hi})"
                cc = f"fcl64({e.c}, {lo}, {hi})"
            else:
                # float32 clamp bounds must be exact floats inside the range
                lo32, hi32 = self.f32_bounds(t)
                if t == "uint64" and not self.has("u64float"):
                    hi32 = "9223371487098961920.0"
                ca = f"fcl32({e.a}, cast[float32]({lo32}), cast[float32]({hi32}))"
                cc = f"fcl32({e.c}, (float){lo32}, (float){hi32})"
            return E(f"cast[{t}]({ca})", f"((uint64_t)({CTYPE[t]})({cc}))", t)
        if k < 0.86 and self.has("ternary"):
            c = self.bool_expr(depth - 1)
            x = self.typed(self.int_expr(t, depth - 1))
            y = self.typed(self.int_expr(t, depth - 1))
            # a conditional of two arms of type t has type t (current rules:
            # the common type of the arms, each converted to it)
            T = common_st(x.st, y.st)
            return E(f"({x.a} if {c.a} else {y.a})",
                     dual("((uint64_t)((@) ? (@) : (@)))",
                          f"((uint64_t)((@) ? ({kwrap(T, '(@)')}) : ({kwrap(T, '(@)')})))",
                          c.c, x.c, y.c), t, st=T)
        if k < 0.93:
            e = self.pure_call(t, depth - 1)
            if e is not None:
                return e
        if k < 0.97:
            # a comparison used as an integer
            c = self.bool_expr(depth - 1)
            return E(f"cast[{t}]({c.a})", f"((uint64_t)({CTYPE[t]})({c.c}))", t)
        return self.leaf(t)

    @staticmethod
    def f32_bounds(t):
        return {"int8": ("-128.0", "127.0"), "uint8": ("0.0", "255.0"),
                "int16": ("-32768.0", "32767.0"), "uint16": ("0.0", "65535.0"),
                "int32": ("-2147483648.0", "2147483520.0"), "uint32": ("0.0", "4294967040.0"),
                "int64": ("-9223372036854775808.0", "9223371487098961920.0"),
                "uint64": ("0.0", "18446742974197923840.0")}[t]

    def operand(self, t, depth):
        """A sub-expression, sometimes a bare literal."""
        if self.has("bareint") and self.chance(0.2):
            return self.ilit_e(t, bare=True)
        return self.int_expr(t, depth - 1)

    def int_binop(self, t, depth):
        r = self.r
        ops = ["+", "-", "*", "&", "|", "^", "+", "-"]
        if self.has("divmod"):
            ops += ["/", "%", "//"]
        if self.has("shifts"):
            ops += ["<<", ">>"]
        op = r.choice(ops)
        x = self.operand(t, depth)
        s = is_signed(t)
        if op in ("/", "%", "//", ">>") and self.has("mixsign") and self.chance(0.3):
            return self.mixed_binop(t, op, depth)
        if op in ("/", "%", "//"):
            x = self.typed(x)
            d = self.int_expr(t, depth - 1)
            m = r.choice([1, 3, 7, 15, 63, 127])
            off = r.choice([1, 2, 3])
            # divisor = (d & m) + off, optionally negated (never -1 when signed
            # -- off >= 2 then -- so INT64_MIN / -1 cannot happen)
            ma, mst = self.lit_ts(t, m)
            oa, ost = self.lit_ts(t, off)
            da = f"(({d.a}) & {ma}) + {oa}"
            dc = f"((({d.c}) & {m}ULL) + {off}ULL)"
            # (1..130 in any promoted type: the same text for both rule sets)
            dst = common_st(common_st(d.st, mst), ost)
            if s and r.random() < 0.3:
                off2 = r.choice([2, 3])
                da = f"cast[{t}](-((({d.a}) & {self.lit_txt(t, m)}) + {self.lit_txt(t, off2)}))"
                # the cast is the oracle's too: for int8, -(127 + 3) wraps
                # to 126 (it can never wrap to 0 or -1)
                dc = f"((uint64_t)({CTYPE[t]})(-((({d.c}) & {m}ULL) + {off2}ULL)))"
                dst = t
            cop = "%" if op == "%" else "/"
            T = common_st(x.st, dst)
            return E(f"({x.a} {op} ({da}))", self.c_div(cop, s, T, x.c, dc), t, st=T)
        if op in ("<<", ">>"):
            x = self.typed(x)
            if r.random() < 0.5:
                n = r.randrange(64)
                ya, yc = self.lit_txt(t, n), f"{n}ULL"
            else:
                y = self.int_expr(t, depth - 1)
                ya, yc = f"(({y.a}) & {self.lit_txt(t, 63)})", f"(({y.c}) & 63ULL)"
            # current rules: the promoted type of x; the count's type does
            # not matter (and only its low 6 bits are used here)
            T = promote(x.st)
            if op == "<<":
                c = dual("((uint64_t)(@) << (@))", kwrap(T, "((uint64_t)(@) << (@))"), x.c, yc)
            else:
                c = self.c_shr(s, T, x.c, yc)
            # a shift has its left operand's type: literals only stay untyped
            return E(f"({x.a} {op} {ya})", c, t, lit=0 if x.lit is not None else None, st=T)
        y = self.operand(t, depth)
        if x.lit is not None and y.lit is not None:
            y = self.typed(y)
        # current rules: done in the common type, a 32-bit result wrapped
        T = common_st(x.st, y.st)
        f = f"((uint64_t)(@) {op} (uint64_t)(@))"
        return E(f"({x.a} {op} {y.a})", dual(f, kwrap(T, f), x.c, y.c), t,
                 lit=0 if x.lit is not None and y.lit is not None else None, st=T)

    @staticmethod
    def c_div(cop, fsigned, T, xc, yc):
        """C text of `x / y` or `x % y`. Frozen: on the 64-bit words, signed
        if fsigned. Current: both operands converted to the common type T,
        signed or unsigned by T, the result wrapped to T."""
        if fsigned:
            f = f"((uint64_t)((int64_t)(@) {cop} (int64_t)(@)))"
        else:
            f = f"((uint64_t)(@) {cop} (uint64_t)(@))"
        kc = "(int64_t)" if st_signed(T) else "(uint64_t)"
        k = kwrap(T, f"((uint64_t)({kc}{kwrap(T, '(@)')} {cop} {kc}{kwrap(T, '(@)')}))")
        return dual(f, k, xc, yc)

    @staticmethod
    def c_shr(fsigned, T, xc, yc):
        """C text of `x >> n`: arithmetic or logical by fsigned (frozen), by
        x's promoted type T (current)."""
        sg, un = "((uint64_t)((int64_t)(@) >> (@)))", "((uint64_t)(@) >> (@))"
        return dual(sg if fsigned else un, kwrap(T, sg if st_signed(T) else un), xc, yc)

    @staticmethod
    def c_cmp(op, fsigned, x, y):
        """C text of one comparison `x op y` (without the outer cast).
        Frozen: the 64-bit words, signed if fsigned. Current: both operands
        converted to their common type, signed or unsigned by it."""
        fc = "(int64_t)" if fsigned else "(uint64_t)"
        T = common_st(x.st, y.st)
        kc = "(int64_t)" if st_signed(T) else "(uint64_t)"
        return dual(f"{fc}(@) {op} {fc}(@)",
                    f"{kc}{kwrap(T, '(@)')} {op} {kc}{kwrap(T, '(@)')}", x.c, y.c)

    def mixed_binop(self, t, op, depth):
        """`x op y` with x of type t and y of another integer type: done in
        their common type (`>>` in x's), the result cast back to t."""
        r = self.r
        t2 = r.choice(INT_TYPES)
        x = self.typed(self.int_expr(t, depth - 1))
        if x.lit is not None or t == "int64":
            x = E(f"cast[{t}]({x.a})", x.c, t)
        y = self.int_expr(t2, depth - 1)
        if op == ">>":
            ya, yc = f"(({y.a}) & {self.lit_txt(t2, 63)})", f"(({y.c}) & 63ULL)"
            c = self.c_shr(is_signed(t), promote(x.st), x.c, yc)
            return E(f"cast[{t}]({x.a} >> {ya})", f"((uint64_t)({CTYPE[t]})({c}))", t)
        m = r.choice([1, 3, 7, 127])
        off = r.choice([1, 2, 3])
        ya = f"cast[{t2}]((({y.a}) & {self.lit_txt(t2, m)}) + {self.lit_txt(t2, off)})"
        yc = f"((uint64_t)({CTYPE[t2]})((({y.c}) & {m}ULL) + {off}ULL))"
        cop = "%" if op == "%" else "/"
        c = self.c_div(cop, is_signed(common_type(t, t2)), common_st(x.st, t2), x.c, yc)
        return E(f"cast[{t}]({x.a} {op} {ya})", f"((uint64_t)({CTYPE[t]})({c}))", t)

    @staticmethod
    def typed(e):
        """Give an untyped (all-literal) integer expression its type (an
        expression of literals only is an int64 already)."""
        if e.lit is None or e.t == "int64":
            return e
        return E(f"cast[{e.t}]({e.a})", e.c, e.t)

    def lit_ts(self, t, v):
        """A small literal as Adder text, bare or cast, and its static type."""
        if self.has("bareint") and self.chance(0.5):
            return str(v), U
        return f"cast[{t}]({v})", t

    def lit_txt(self, t, v):
        return self.lit_ts(t, v)[0]

    def float_expr(self, t, depth):
        r = self.r
        if depth <= 0:
            return self.leaf(t)
        k = r.random()
        if k < 0.2:
            return self.leaf(t)
        if k < 0.55:
            op = r.choice(["+", "-", "*", "/", "+", "*"])
            x = self.float_expr(t, depth - 1)
            y = self.float_expr(t, depth - 1)
            cty = CTYPE[t]
            return E(f"({x.a} {op} {y.a})", f"(({cty})(({cty})({x.c}) {op} ({cty})({y.c})))", t)
        if k < 0.62:
            x = self.float_expr(t, depth - 1)
            return E(f"-({x.a})", f"(-({x.c}))", t)
        if k < 0.75:
            st = r.choice(INT_TYPES)
            if st == "uint64" and not self.has("u64float"):
                st = "int64"
            # converted by the class of the operand (an operator result
            # of type st has type st)
            e = self.int_expr(st, depth - 1)
            e = self.cmp_operand(e, st) if self.chance(0.3) else self.typed(e)
            # (current rules: by the operand's type under those rules; a
            # narrow unsigned type's operator result is an int32)
            fc = "(int64_t)" if is_signed(st) else "(uint64_t)"
            kc = "(int64_t)" if st_signed(e.st) else "(uint64_t)"
            cc = dual(f"(({CTYPE[t]}){fc}(@))", f"(({CTYPE[t]}){kc}(@))", e.c)
            return E(f"cast[{t}]({e.a})", cc, t)
        if k < 0.82:
            ot = "float32" if t == "float64" else "float64"
            if self.has(ot):
                e = self.float_expr(ot, depth - 1)
                return E(f"cast[{t}]({e.a})", f"(({CTYPE[t]})({e.c}))", t)
        if k < 0.88 and self.has("ternary"):
            c = self.bool_expr(depth - 1)
            x = self.float_expr(t, depth - 1)
            y = self.float_expr(t, depth - 1)
            return E(f"({x.a} if {c.a} else {y.a})", f"(({c.c}) ? ({x.c}) : ({y.c}))", t)
        if k < 0.95:
            e = self.pure_call(t, depth - 1)
            if e is not None:
                return e
        return self.leaf(t)

    @staticmethod
    def cmp_operand(e, t):
        if e.a.startswith("(") or e.lit is not None:
            return E(f"cast[{t}]{e.a}" if e.a.startswith("(") else f"cast[{t}]({e.a})",
                     f"((uint64_t)({CTYPE[t]})({e.c}))", t)
        return e

    def bool_expr(self, depth):
        r = self.r
        k = r.random()
        if depth <= 0 or k < 0.6:
            t = self.pick_type()
            x = self.expr(t, max(depth - 1, 0))
            y = self.expr(t, max(depth - 1, 0))
            t2 = t
            if is_int(t):
                # an operator result (`(a - b) < (c - d)`) has the common type
                # of its operands; one side may be of another integer type
                x = self.typed(x)
                if self.has("mixsign") and self.chance(0.3):
                    t2 = r.choice(INT_TYPES)
                    y = self.expr(t2, max(depth - 1, 0))
                    # an int64 expression may be of literals only (untyped:
                    # it would take the other operand's type): pin both
                    if y.lit is not None or t2 == "int64":
                        y = E(f"cast[{t2}]({y.a})", y.c, t2)
                    if x.lit is not None or t == "int64":
                        x = E(f"cast[{t}]({x.a})", x.c, t)
                y = self.typed(y)
            op = r.choice(["<", "<=", ">", ">=", "==", "!="])
            if is_float(t):
                c = f"((uint64_t)(({x.c}) {op} ({y.c})))"
            elif t2 != t:
                c = f"((uint64_t)({self.c_cmp(op, is_signed(common_type(t, t2)), x, y)}))"
                return E(f"({x.a} {op} {y.a})", c, "bool")
            else:
                c = f"((uint64_t)({self.c_cmp(op, is_signed(t), x, y)}))"
            if self.has("chaincmp") and not is_float(t) and r.random() < 0.15:
                z = self.typed(self.expr(t, max(depth - 1, 0)))
                op2 = r.choice(["<", "<=", ">", ">=", "==", "!="])
                # each link is decided on its own pair
                c = (f"((uint64_t)({self.c_cmp(op, is_signed(t), x, y)} && "
                     f"{self.c_cmp(op2, is_signed(t), y, z)}))")
                return E(f"({x.a} {op} {y.a} {op2} {z.a})", c, "bool")
            return E(f"({x.a} {op} {y.a})", c, "bool")
        if k < 0.8:
            x = self.bool_expr(depth - 1)
            y = self.bool_expr(depth - 1)
            op = r.choice(["and", "or"])
            cop = "&&" if op == "and" else "||"
            return E(f"({x.a} {op} {y.a})", f"((uint64_t)(({x.c}) {cop} ({y.c})))", "bool")
        if k < 0.9:
            x = self.bool_expr(depth - 1)
            return E(f"(not {x.a})", f"((uint64_t)!({x.c}))", "bool")
        return self.bool_expr(0)

    # ------------------------------------------------------------ stores
    def store_text(self, ta, tc, t, e):
        """`target = e` where e has type t or another type (then cast)."""
        if e.t != t:
            if is_int(t) and is_int(e.t):
                e = E(f"cast[{t}]({e.a})", e.c, t)
            elif is_float(t) and is_float(e.t):
                e = E(f"cast[{t}]({e.a})", f"(({CTYPE[t]})({e.c}))", t)
        if is_int(t):
            return f"{ta} = {e.a}", f"{tc} = ({CTYPE[t]})({e.c});"
        return f"{ta} = {e.a}", f"{tc} = ({CTYPE[t]})({e.c});"

    def writable_places(self):
        """(adder target, c target, type) for writable scalar places."""
        out = []
        for v in self.visible():
            if not v.writable:
                continue
            if self.cur and self.cur.pure and v in self.globals:
                continue
            if self.cur and self.cur.pure and v.kind in ("ptr", "sptr"):
                continue
            if v.kind == "scalar":
                out.append((v.name, v.cname, v.t))
            elif v.kind in ("arr", "ptr"):
                ia, ic = self.idx_e(v.n, 1)
                out.append((f"{v.name}[{ia}]", f"{v.cname}[{ic}]", v.t))
            elif v.kind == "arr2":
                ia, ic = self.idx_e(v.n, 1)
                ja, jc = self.idx_e(v.m, 1)
                out.append((f"{v.name}[{ia}][{ja}]", f"{v.cname}[{ic}][{jc}]", v.t))
            elif v.kind in ("struct", "sarr", "sptr"):
                for pa, pc, ft in self.struct_paths(v):
                    out.append((pa, pc, ft))
        return out

    # ------------------------------------------------------------ statements
    def stmts(self, ind, n, depth):
        for _ in range(n):
            self.stmt(ind, depth)

    def stmt(self, ind, depth):
        r = self.r
        k = r.random()
        ed = r.choice([1, 2, 2, 3, 3, 4])
        if k < 0.17:
            t = self.pick_type()
            e = self.expr(t, ed)
            if t == "float32" and self.has("f32lit") and self.chance(0.3):
                lit = self.flit_e("float64")
                e = E(lit.a, f"((float)({lit.c}))", "float32")
            name = self.uid("v")
            sa, sc = self.store_text(name, name, t, e)
            self.emit(ind, f"{name}: {t} = {sa.split(' = ', 1)[1]}",
                      f"{CTYPE[t]} {sc}")
            self.declare(Var(name, "scalar", t))
            return
        if k < 0.42:
            places = self.writable_places()
            if places:
                ta, tc, t = r.choice(places)
                if self.has("augassign") and is_int(t) and r.random() < 0.3:
                    self.aug_assign(ind, ta, tc, t, ed)
                    return
                if self.has("augassign") and is_float(t) and r.random() < 0.2:
                    # a float place: done in the wider float type of the two
                    op = r.choice(["+", "-", "*", "/"])
                    et = r.choice([x for x in FLOAT_TYPES if self.has(x)])
                    e = self.float_expr(et, ed - 1)
                    self.emit(ind, f"{ta} {op}= {e.a}",
                              f"{tc} = ({CTYPE[t]})(({tc}) {op} ({e.c}));")
                    return
                e = self.expr(t if r.random() < 0.8 else self.pick_type(allow_float=is_float(t)), ed)
                if is_float(t) != is_float(e.t):
                    e = self.expr(t, ed)
                sa, sc = self.store_text(ta, tc, t, e)
                self.emit(ind, sa, sc)
                return
        if k < 0.55:
            self.print_stmt(ind, r.choice(self.scalar_types()), ed)
            return
        if k < 0.67 and depth > 0:
            self.if_stmt(ind, depth)
            return
        if k < 0.77 and depth > 0 and self.has("loops"):
            self.loop_stmt(ind, depth)
            return
        if k < 0.85 and not (self.cur and self.cur.pure):
            if self.call_stmt(ind):
                return
        if k < 0.9 and self.loop_depth > 0 and self.has("loops"):
            c = self.bool_expr(1)
            kw = r.choice(["break", "continue"])
            self.emit(ind, f"if {c.a}:", f"if ({c.c}) {{")
            self.emit(ind + 1, kw, f"{kw};")
            self.emit(ind, None, "}")
            return
        if k < 0.94 and self.has("earlyret") and self.cur is not None and not self.in_main:
            c = self.bool_expr(1)
            e = self.expr(self.cur.ret, ed)
            self.emit(ind, f"if {c.a}:", f"if ({c.c}) {{")
            self.ret_stmt(ind + 1, e)
            self.emit(ind, None, "}")
            return
        self.print_stmt(ind, r.choice(self.scalar_types()), ed)

    def aug_assign(self, ind, ta, tc, t, ed):
        r = self.r
        ops = ["+", "-", "*", "&", "|", "^"]
        if self.has("divmod"):
            ops += ["/", "%"]
        if self.has("shifts"):
            ops += ["<<", ">>"]
        op = r.choice(ops)
        s = is_signed(t)
        ct = CTYPE[t]
        cur = f"(uint64_t)({tc})"
        if op in ("/", "%"):
            t2 = t
            if self.has("mixsign") and self.chance(0.3):
                t2 = r.choice(INT_TYPES)     # done in the common type of t, t2
                s = is_signed(common_type(t, t2))
            d = self.int_expr(t2, ed - 1)
            m = r.choice([3, 7, 127])
            ma = self.lit_txt(t2, m)
            oa, ost = self.lit_ts(t2, 2)
            ea = f"cast[{t2}](({d.a}) & {ma}) + {oa}"
            ec = f"((({d.c}) & {m}ULL) + 2ULL)"
            if s:
                f = f"@ = ({ct})((int64_t)((uint64_t)(@)) {op} (int64_t)(@));"
            else:
                f = f"@ = ({ct})(((uint64_t)(@)) {op} (@));"
            # current rules: `t = t op v` in the common type of t and v
            # (v is 2..129 in the promoted type of t2), then cut to t
            T = common_st(t, common_st(t2, ost))
            kc = "(int64_t)" if st_signed(T) else "(uint64_t)"
            k = f"@ = ({ct})({kc}{kwrap(T, '((uint64_t)(@))')} {op} {kc}{kwrap(T, '(@)')});"
            self.emit(ind, f"{ta} {op}= {ea}", dual(f, k, tc, tc, ec))
            return
        if op in ("<<", ">>"):
            # the same text for both rule sets: the promoted type of t has
            # t's sign for every value a t holds, and the store cuts to t
            n = r.randrange(64)
            if op == "<<":
                c = f"{tc} = ({ct})(({cur}) << {n});"
            elif s:
                c = f"{tc} = ({ct})((int64_t)({cur}) >> {n});"
            else:
                c = f"{tc} = ({ct})(({cur}) >> {n});"
            self.emit(ind, f"{ta} {op}= {self.lit_txt(t, n)}", c)
            return
        # (+ - * & | ^: the low bits do not depend on the type it is done in)
        e = self.int_expr(t, ed - 1)
        self.emit(ind, f"{ta} {op}= {e.a}", f"{tc} = ({ct})(({cur}) {op} (uint64_t)({e.c}));")

    def print_stmt(self, ind, t, ed):
        e = self.expr(t, ed)
        self.print_e(ind, e)

    def print_e(self, ind, e):
        if self.cur is not None and self.cur.pure:
            # a pure function has no side effects: keep the value in a local
            name = self.uid("k")
            self.emit(ind, f"{name}: {e.t} = {e.a}", f"{CTYPE[e.t]} {name} = ({CTYPE[e.t]})({e.c});")
            self.declare(Var(name, "scalar", e.t))
            return
        pid = self.uid("")
        if e.t == "float64":
            self.emit(ind, f"prf({pid}, {e.a})", f"prf({pid}, {e.c});")
        elif e.t == "float32":
            self.emit(ind, f"prf({pid}, cast[float64]({e.a}))", f"prf({pid}, (double)({e.c}));")
        else:
            self.emit(ind, f"pr({pid}, cast[uint64]({e.a}))", f"pr({pid}, (uint64_t)({e.c}));")

    def ret_stmt(self, ind, e):
        t = self.cur.ret
        if e.t != t:
            e = self.expr(t, 1)
        if is_int(t) and self.chance(0.2):
            self.emit(ind, f"return cast[{t}]({e.a})", f"return ({CTYPE[t]})({e.c});")
        else:
            # the value is narrowed to the declared result type
            self.emit(ind, f"return {e.a}", f"return ({CTYPE[t]})({e.c});")

    def if_stmt(self, ind, depth):
        r = self.r
        c = self.bool_expr(r.choice([1, 2, 3]))
        self.emit(ind, f"if {c.a}:", f"if ({c.c}) {{")
        self.block(ind + 1, depth - 1)
        n_elif = r.choice([0, 0, 1, 2])
        for _ in range(n_elif):
            c2 = self.bool_expr(2)
            self.emit(ind, f"elif {c2.a}:", f"}} else if ({c2.c}) {{")
            self.block(ind + 1, depth - 1)
        if r.random() < 0.5:
            self.emit(ind, "else:", "} else {")
            self.block(ind + 1, depth - 1)
        self.emit(ind, None, "}")

    def body_stmts(self, ind, depth):
        n0 = len(self.ad)
        self.stmts(ind, self.r.randint(1, max(1, int(3 * self.size))), depth)
        if len(self.ad) == n0:
            self.emit(ind, "pass", None)

    def block(self, ind, depth):
        self.scopes.append([])
        n0 = len(self.ad)
        self.stmts(ind, self.r.randint(1, max(1, int(3 * self.size))), depth)
        if len(self.ad) == n0:
            self.emit(ind, "pass", None)      # a statement may emit nothing
        self.scopes.pop()

    def loop_stmt(self, ind, depth):
        r = self.r
        kind = r.choice(["while", "for", "for", "dowhile", "forarr"])
        if kind == "forarr" and not self.has("forarr"):
            kind = "for"
        if kind == "for" and not self.has("forrange"):
            kind = "while"
        if kind == "dowhile" and not self.has("dowhile"):
            kind = "while"
        self.loop_depth += 1
        if kind == "while":
            iv = self.uid("i")
            it = r.choice(["int32", "int64", "uint32", "int16", "uint8"])
            n = r.randint(0, 6)
            self.emit(ind, f"{iv}: {it} = 0", f"{CTYPE[it]} {iv} = 0;")
            self.emit(ind, f"while {iv} < {self.lit_txt(it, n)}:", f"while ((uint64_t){iv} < {n}ULL) {{")
            self.emit(ind + 1, f"{iv} = {iv} + {self.lit_txt(it, 1)}", f"{iv} = ({CTYPE[it]})({iv} + 1);")
            self.scopes.append([Var(iv, "scalar", it, writable=False)])
            self.body_stmts(ind + 1, depth - 1)
            self.scopes.pop()
            self.emit(ind, None, "}")
        elif kind == "dowhile":
            iv = self.uid("i")
            n = r.randint(1, 5)
            self.emit(ind, f"{iv}: int32 = 0", f"int32_t {iv} = 0;")
            self.emit(ind, "do:", "do {")
            self.emit(ind + 1, f"{iv} = {iv} + 1", f"{iv} = {iv} + 1;")
            self.scopes.append([Var(iv, "scalar", "int32", writable=False)])
            self.body_stmts(ind + 1, depth - 1)
            self.scopes.pop()
            self.emit(ind, f"while {iv} < {n}", f"}} while ({iv} < {n});")
        elif kind == "for":
            iv = self.uid("i")
            it = r.choice(["int32", "int64"])
            if r.random() < 0.3:
                a, b, s = r.randint(3, 9), r.randint(-3, 2), -r.randint(1, 3)
                rng = f"range({a}, {b}, {s})"
                cfor = f"for ({iv} = {a}; {iv} > {b}; {iv} += {s}) {{"
            elif r.random() < 0.5:
                b = r.randint(0, 6)
                rng = f"range({b})"
                cfor = f"for ({iv} = 0; {iv} < {b}; {iv} += 1) {{"
            else:
                a, b, s = r.randint(-3, 3), r.randint(0, 8), r.randint(1, 3)
                rng = f"range({a}, {b}, {s})"
                cfor = f"for ({iv} = {a}; {iv} < {b}; {iv} += {s}) {{"
            self.emit(ind, f"{iv}: {it} = 0", f"{CTYPE[it]} {iv} = 0;")
            self.emit(ind, f"for {iv} in {rng}:", cfor)
            self.scopes.append([Var(iv, "scalar", it, writable=False)])
            self.body_stmts(ind + 1, depth - 1)
            self.scopes.pop()
            self.emit(ind, None, "}")
        else:
            arrs = [v for v in self.visible() if v.kind == "arr" and v not in self.globals]
            if not arrs:
                self.loop_depth -= 1
                return
            v = r.choice(arrs)
            xv = self.uid("x")
            ix = self.uid("ix")
            self.emit(ind, f"for {xv} in {v.name}:",
                      f"for (int {ix} = 0; {ix} < {v.n}; {ix}++) {{ {CTYPE[v.t]} {xv} = {v.cname}[{ix}];")
            self.scopes.append([Var(xv, "scalar", v.t, writable=False)])
            self.body_stmts(ind + 1, depth - 1)
            self.scopes.pop()
            self.emit(ind, None, "}")
        self.loop_depth -= 1

    def call_stmt(self, ind):
        fs = [f for f in self.funcs if f is not self.cur]
        if not fs:
            return False
        f = self.r.choice(fs)
        aa = self.call_args(f, 2)
        if aa is None:
            return False
        args_a, args_c = aa
        call_a = f"{f.name}({', '.join(args_a)})"
        call_c = f"{f.name}({', '.join(args_c)})"
        name = self.uid("r")
        t = f.ret
        self.emit(ind, f"{name}: {t} = {call_a}", f"{CTYPE[t]} {name} = {call_c};")
        self.declare(Var(name, "scalar", t))
        if self.chance(0.7):
            self.print_e(ind, self.load_scalar(name, name, t))
        return True

    # ------------------------------------------------------------ top level
    def gen_structs(self):
        if not self.has("structs"):
            return
        for i in range(self.r.randint(1, 3)):
            name = f"S{i}"
            fields = []
            for j in range(self.r.randint(1, 5)):
                k = self.r.random()
                if k < 0.12 and self.has("arrfield"):
                    fields.append((f"a{j}", "a", (self.r.choice(INT_TYPES), self.r.randint(1, 4))))
                elif k < 0.22 and self.has("nested") and self.structs:
                    fields.append((f"n{j}", "n", self.r.choice(self.structs)))
                else:
                    fields.append((f"f{j}", "s", self.pick_type()))
            st = Struct(name, fields)
            self.structs.append(st)
            self.ad.append(f"class {name}:")
            self.cc.append(f"struct __attribute__((aligned(8))) {name} {{")
            for fname, kind, ft in fields:
                if kind == "s":
                    self.ad.append(f"    {fname}: {ft}")
                    self.cc.append(f"    {CTYPE[ft]} {fname};")
                elif kind == "a":
                    self.ad.append(f"    {fname}: Array[{ft[1]}, {ft[0]}]")
                    self.cc.append(f"    {CTYPE[ft[0]]} {fname}[{ft[1]}];")
                else:
                    self.ad.append(f"    {fname}: {ft.name}")
                    self.cc.append(f"    struct {ft.name} {fname};")
            self.ad.append("")
            self.cc.append("};")

    def gen_globals(self):
        r = self.r
        if not self.has("globals"):
            return
        for _ in range(r.randint(1, 5)):
            t = self.pick_type()
            name = self.uid("g")
            if is_int(t):
                v = self.int_lit(t)
                txt = str(v) if (v >= 0 or r.random() < 0.5) else str(v)
                if v >= 0 and r.random() < 0.2:
                    txt = hex(v)
                if r.random() < 0.15:
                    self.ad.append(f"{name}: {t}")
                    self.cc.append(f"static {CTYPE[t]} {name};")
                else:
                    self.ad.append(f"{name}: {t} = {txt}")
                    self.cc.append(f"static {CTYPE[t]} {name} = ({CTYPE[t]})({self.c_int_const(v)});")
            elif t == "float64":
                lit = r.choice(self.FLOAT_LITS)
                cl = lit if ("." in lit or "e" in lit) else lit + ".0"
                self.ad.append(f"{name}: float64 = {lit}")
                self.cc.append(f"static double {name} = {cl};")
            elif self.has("f32global"):
                self.ad.append(f"{name}: float32")
                self.cc.append(f"static float {name};")
            else:
                continue
            self.globals.append(Var(name, "scalar", t))
        for _ in range(r.randint(0, 3)):
            t = self.pick_type()
            n = r.randint(1, 8)
            name = self.uid("ga")
            self.ad.append(f"{name}: Array[{n}, {t}]")
            self.cc.append(f"static {CTYPE[t]} {name}[{n}];")
            self.globals.append(Var(name, "arr", t, n))
        if self.has("arr2d"):
            for _ in range(r.randint(0, 2)):
                t = self.pick_type(allow_float=False)
                n, m = r.randint(1, 4), r.randint(1, 5)
                name = self.uid("g2d")
                self.ad.append(f"{name}: Array[{n}, Array[{m}, {t}]]")
                self.cc.append(f"static {CTYPE[t]} {name}[{n}][{m}];")
                v = Var(name, "arr2", t, n)
                v.m = m
                self.globals.append(v)
        if self.structs:
            for _ in range(r.randint(0, 2)):
                st = r.choice(self.structs)
                name = self.uid("gs")
                self.ad.append(f"{name}: {st.name}")
                self.cc.append(f"static struct {st.name} {name};")
                self.globals.append(Var(name, "struct", st))
            if self.has("structarr"):
                for _ in range(r.randint(0, 2)):
                    st = r.choice(self.structs)
                    n = r.randint(1, 5)
                    name = self.uid("gsa")
                    self.ad.append(f"{name}: Array[{n}, {st.name}]")
                    self.cc.append(f"static struct {st.name} {name}[{n}];")
                    self.globals.append(Var(name, "sarr", st, n))
        self.ad.append("")

    def gen_func(self, idx, pure):
        r = self.r
        name = f"fn{idx}"
        nparams = r.randint(0, 12 if self.has("manyargs") else 4)
        if nparams > 6 and r.random() < 0.5:
            nparams = r.randint(0, 6)
        params = []
        for j in range(nparams):
            if self.has("ptrs") and not pure and r.random() < 0.15:
                need = r.randint(1, 4)
                if self.structs and self.has("structarr") and r.random() < 0.5:
                    st = r.choice(self.structs)
                    params.append((f"p{j}", ("ptr", "sptr", st, need)))
                else:
                    params.append((f"p{j}", ("ptr", "ptr", self.pick_type(allow_float=self.has("ptrfloat")), need)))
            else:
                params.append((f"p{j}", self.pick_type()))
        ret = self.pick_type()
        f = Func(name, params, ret, pure)
        self.cur = f
        pa, pc = [], []
        scope = []
        for pn, pt in params:
            if isinstance(pt, tuple):
                _, kind, et, need = pt
                if kind == "sptr":
                    pa.append(f"{pn}: Ptr[{et.name}]")
                    pc.append(f"struct {et.name} *{pn}")
                    scope.append(Var(pn, "sptr", et, need))
                else:
                    pa.append(f"{pn}: Ptr[{et}]")
                    pc.append(f"{CTYPE[et]} *{pn}")
                    scope.append(Var(pn, "ptr", et, need))
            else:
                pa.append(f"{pn}: {pt}")
                pc.append(f"{CTYPE[pt]} {pn}")
                scope.append(Var(pn, "scalar", pt))
        cabi = 'extern "C" ' if self.has("cabi") and r.random() < 0.3 else ""
        self.ad.append(f"{cabi}def {name}({', '.join(pa)}) -> {ret}:")
        self.cc.append(f"static {CTYPE[ret]} {name}({', '.join(pc) or 'void'}) {{")
        self.scopes = [scope]
        self.local_aggregates(1)
        self.stmts(1, r.randint(2, max(2, int(8 * self.size))), 2)
        self.ret_stmt(1, self.expr(ret, 3))
        self.cc.append("}")
        self.ad.append("")
        self.scopes = []
        self.cur = None
        self.funcs.append(f)

    def zero_text(self, t):
        if t == "float64":
            return "0.0"
        if t == "float32":
            return "cast[float32](0.0)"
        return f"cast[{t}](0)"

    def zero_struct(self, ind, st, ba):
        for fname, kind, ft in st.fields:
            if kind == "s":
                self.emit(ind, f"{ba}.{fname} = {self.zero_text(ft)}", None)
            elif kind == "a":
                for i in range(ft[1]):
                    self.emit(ind, f"{ba}.{fname}[{i}] = {self.zero_text(ft[0])}", None)
            else:
                self.zero_struct(ind, ft, f"{ba}.{fname}")

    def zero_local(self, ind, v):
        """Local aggregates are not zeroed by the compilers (see README):
        the program clears them itself, so the C oracle's `= {0}` holds."""
        if v.kind == "arr":
            for i in range(v.n):
                self.emit(ind, f"{v.name}[{i}] = {self.zero_text(v.t)}", None)
        elif v.kind == "struct":
            self.zero_struct(ind, v.t, v.name)
        elif v.kind == "sarr":
            for i in range(v.n):
                self.zero_struct(ind, v.t, f"{v.name}[{i}]")

    def local_aggregates(self, ind):
        r = self.r
        if self.has("localarr"):
            for _ in range(r.randint(0, 2)):
                t = self.pick_type(allow_float=False) if r.random() < 0.8 else self.pick_type()
                if is_float(t) and not self.has("localfarr"):
                    t = "int32"
                n = r.randint(1, 6)
                name = self.uid("la")
                if self.has("arrinit") and r.random() < 0.4:
                    els = [self.expr(t, 1) for _ in range(r.randint(1, n))]
                    self.emit(ind, f"{name}: Array[{n}, {t}] = [{', '.join(e.a for e in els)}]",
                              f"{CTYPE[t]} {name}[{n}] = {{{', '.join(f'({CTYPE[t]})({e.c})' for e in els)}}};")
                    self.declare(Var(name, "arr", t, n))
                    continue
                self.emit(ind, f"{name}: Array[{n}, {t}]", f"{CTYPE[t]} {name}[{n}] = {{0}};")
                self.declare(Var(name, "arr", t, n))
                self.zero_local(ind, self.scopes[-1][-1])
        if self.has("arr2d") and r.random() < 0.3:
            t = self.pick_type(allow_float=False)
            n, m = r.randint(1, 3), r.randint(1, 4)
            name = self.uid("l2d")
            v = Var(name, "arr2", t, n)
            v.m = m
            if self.has("arrinit") and r.random() < 0.4:
                rows = [[self.ilit_e(t) for _ in range(r.randint(1, m))] for _ in range(r.randint(1, n))]
                ra = ", ".join("[" + ", ".join(e.a for e in row) + "]" for row in rows)
                rc = ", ".join("{" + ", ".join(f"({CTYPE[t]})({e.c})" for e in row) + "}" for row in rows)
                self.emit(ind, f"{name}: Array[{n}, Array[{m}, {t}]] = [{ra}]", f"{CTYPE[t]} {name}[{n}][{m}] = {{{rc}}};")
                self.declare(v)
            else:
                self.emit(ind, f"{name}: Array[{n}, Array[{m}, {t}]]", f"{CTYPE[t]} {name}[{n}][{m}] = {{{{0}}}};")
                self.declare(v)
                for i in range(n):
                    for j in range(m):
                        self.emit(ind, f"{name}[{i}][{j}] = {self.zero_text(t)}", None)
        if self.structs and r.random() < 0.5:
            st = r.choice(self.structs)
            name = self.uid("ls")
            self.emit(ind, f"{name}: {st.name}", f"struct {st.name} {name} = {{0}};")
            self.declare(Var(name, "struct", st))
            self.zero_local(ind, self.scopes[-1][-1])
        if self.structs and self.has("structarr") and r.random() < 0.4:
            st = r.choice(self.structs)
            n = r.randint(1, 4)
            name = self.uid("lsa")
            self.emit(ind, f"{name}: Array[{n}, {st.name}]", f"struct {st.name} {name}[{n}] = {{0}};")
            v = Var(name, "sarr", st, n)
            self.declare(v)
            self.zero_local(ind, v)
            if self.has("ptrs") and n >= 2:
                k = r.randrange(n)
                pn = self.uid("sp")
                self.emit(ind, f"{pn}: Ptr[{st.name}] = &{name}[{k}]",
                          f"struct {st.name} *{pn} = &{name}[{k}];")
                self.declare(Var(pn, "sptr", st, n - k, writable=not (self.cur and self.cur.pure)))
                if n - k >= 2 and self.has("ptrarith"):
                    j = r.randint(1, n - k - 1)
                    qn = self.uid("sq")
                    self.emit(ind, f"{qn}: Ptr[{st.name}] = {pn} + {j}",
                              f"struct {st.name} *{qn} = {pn} + {j};")
                    self.declare(Var(qn, "sptr", st, n - k - j))
                    if not any(k2 == "n" for _, k2, _ in st.fields) and not (self.cur and self.cur.pure):
                        pid = self.uid("")
                        self.emit(ind, f"pr({pid}, cast[uint64]({qn} - {pn}))",
                                  f"pr({pid}, (uint64_t)((char *){qn} - (char *){pn}));")
        if self.has("ptrs"):
            arrs = [v for v in self.visible() if v.kind == "arr" and v.n >= 2
                    and (self.has("ptrfloat") or not is_float(v.t))]
            if arrs and r.random() < 0.6:
                v = r.choice(arrs)
                k = r.randrange(v.n)
                pn = self.uid("pp")
                self.emit(ind, f"{pn}: Ptr[{v.t}] = &{v.name}[{k}]",
                          f"{CTYPE[v.t]} *{pn} = &{v.cname}[{k}];")
                self.declare(Var(pn, "ptr", v.t, v.n - k,
                                 writable=not (self.cur and self.cur.pure and v in self.globals)))
                if v.n - k >= 2 and self.has("ptrarith"):
                    j = r.randint(1, v.n - k - 1)
                    qn = self.uid("pq")
                    self.emit(ind, f"{qn}: Ptr[{v.t}] = {pn} + {j}",
                              f"{CTYPE[v.t]} *{qn} = {pn} + {j};")
                    self.declare(Var(qn, "ptr", v.t, v.n - k - j,
                                     writable=not (self.cur and self.cur.pure and v in self.globals)))
                    if not (self.cur and self.cur.pure):
                        pid = self.uid("")
                        self.emit(ind, f"pr({pid}, cast[uint64]({qn} - {pn}))",
                                  f"pr({pid}, (uint64_t)((char *){qn} - (char *){pn}));")
                    if not (self.cur and self.cur.pure) and r.random() < 0.5 and not is_float(v.t):
                        # `p += j` / `p -= j` move by j elements
                        pid = self.uid("")
                        self.emit(ind, f"{pn} += {j}", f"{pn} += {j};")
                        self.emit(ind, f"pr({pid}, cast[uint64]({pn}[0]))",
                                  f"pr({pid}, (uint64_t)({pn}[0]));")
                        self.emit(ind, f"{pn} -= {j}", f"{pn} -= {j};")

    def gen_recursive(self, idx):
        """def fnK(n: int32, acc: T) -> T: bounded self recursion."""
        r = self.r
        t = self.pick_type(allow_float=False)
        name = f"fn{idx}"
        f = Func(name, [("n", "int32"), ("acc", t)], t, True)
        self.cur = f
        self.scopes = [[Var("n", "scalar", "int32"), Var("acc", "scalar", t)]]
        self.ad.append(f"def {name}(n: int32, acc: {t}) -> {t}:")
        self.cc.append(f"static {CTYPE[t]} {name}(int32_t n, {CTYPE[t]} acc) {{")
        self.emit(1, "if n <= 0:", "if (n <= 0) {")
        self.emit(2, "return acc", "return acc;")
        self.emit(1, None, "}")
        e = self.int_expr(t, 2)
        self.emit(1, f"return {name}(n - 1, cast[{t}]({e.a}))", f"return {name}(n - 1, ({CTYPE[t]})({e.c}));")
        self.cc.append("}")
        self.ad.append("")
        self.scopes = []
        self.cur = None
        # callers must pass a small n: wrap as a Func whose first param is
        # generated as a bounded literal (see arg_expr special case)
        f.params = [("n", "int32"), ("acc", t)]
        f.recursive = True
        self.funcs.append(f)

    def gen_main(self):
        self.in_main = True
        self.cur = Func("main", [], "int32", False)
        self.ad.append("def main() -> int32:")
        self.cc.append("int main(void) {")
        self.scopes = [[]]
        self.local_aggregates(1)
        for f in self.funcs:
            for _ in range(self.r.randint(1, 2)):
                aa = self.call_args(f, 2)
                if aa is None:
                    continue
                args_a, args_c = aa
                name = self.uid("r")
                t = f.ret
                callee = f.name
                if self.has("fnptr") and self.rp.random() < 0.35:
                    # through a pointer (named fp<id>: uid() would shift the
                    # other names)
                    callee = f"fp{name}"
                    ta, tc = [], []
                    for _, pt in f.params:
                        if isinstance(pt, tuple):
                            et = pt[2]
                            ta.append(f"Ptr[{et.name}]" if pt[1] == "sptr" else f"Ptr[{et}]")
                            tc.append(f"struct {et.name} *" if pt[1] == "sptr" else f"{CTYPE[et]} *")
                        else:
                            ta.append(pt)
                            tc.append(CTYPE[pt])
                    self.emit(1, f"{callee}: Fn[{', '.join([t] + ta)}] = {f.name}",
                              f"{CTYPE[t]} (*{callee})({', '.join(tc) or 'void'}) = {f.name};")
                self.emit(1, f"{name}: {t} = {callee}({', '.join(args_a)})",
                          f"{CTYPE[t]} {name} = {callee}({', '.join(args_c)});")
                self.print_e(1, self.load_scalar(name, name, t))
        self.stmts(1, self.r.randint(3, max(3, int(10 * self.size))), 2)
        # dump all global state
        for v in self.globals:
            self.dump_var(1, v)
        for v in self.scopes[0]:
            if v.kind in ("arr", "struct", "sarr", "arr2"):
                self.dump_var(1, v)
        self.emit(1, "return 0", "return 0;")
        self.cc.append("}")
        self.scopes = []
        self.cur = None

    def dump_var(self, ind, v):
        if v.kind == "scalar":
            self.print_e(ind, self.load_scalar(v.name, v.cname, v.t))
        elif v.kind == "arr":
            for i in range(v.n):
                self.print_e(ind, self.wrap_load(f"{v.name}[{i}]", f"{v.cname}[{i}]", v.t))
        elif v.kind == "arr2":
            for i in range(v.n):
                for j in range(v.m):
                    self.print_e(ind, self.wrap_load(f"{v.name}[{i}][{j}]", f"{v.cname}[{i}][{j}]", v.t))
        elif v.kind in ("struct", "sarr"):
            bases = [(v.name, v.cname)] if v.kind == "struct" else \
                [(f"{v.name}[{i}]", f"{v.cname}[{i}]") for i in range(v.n)]
            for ba, bc in bases:
                self.dump_struct(ind, v.t, ba, bc)

    def dump_struct(self, ind, st, ba, bc):
        for fname, kind, ft in st.fields:
            if kind == "s":
                self.print_e(ind, self.wrap_load(f"{ba}.{fname}", f"{bc}.{fname}", ft))
            elif kind == "a":
                for i in range(ft[1]):
                    self.print_e(ind, self.wrap_load(f"{ba}.{fname}[{i}]", f"{bc}.{fname}[{i}]", ft[0]))
            else:
                self.dump_struct(ind, ft, f"{ba}.{fname}", f"{bc}.{fname}")

    def render(self):
        """(adder_src, c_src): the C oracle for this Program's rule set."""
        a, cur, frozen = self.render_both()
        return a, (cur if self.rules == "current" else frozen)

    def render_both(self):
        """(adder_src, c_current, c_frozen)."""
        self.ad += ADDER_PRELUDE.splitlines()
        self.cc += C_PRELUDE.splitlines()
        self.gen_structs()
        self.gen_globals()
        nf = self.r.randint(1, max(1, int(6 * self.size)))
        for i in range(nf):
            if self.has("recursion") and self.r.random() < 0.12:
                self.gen_recursive(i)
            else:
                self.gen_func(i, pure=self.r.random() < 0.45)
        self.gen_main()
        a = "\n".join(self.ad) + "\n"
        c = "\n".join(self.cc) + "\n"
        assert not re.search("[\x01-\x03]", a)
        return a, resolve(c, "current"), resolve(c, "frozen")


ADDER_PRELUDE = """\
# generated by tests/fuzz/difftest/gen.py
extern def sys_write(fd: int32, buf: Ptr[uint8], count: uint64) -> int64

_digs: Array[32, uint8]
_fbits: Array[1, float64]

def prn(val: uint64, last: uint8) -> int32:
    nd: int64 = 0
    v: uint64 = val
    _digs[31] = last
    if v == cast[uint64](0):
        _digs[30] = cast[uint8](48)
        nd = 1
    while v > cast[uint64](0):
        q: uint64 = v / cast[uint64](10)
        d: uint64 = v - q * cast[uint64](10)
        _digs[30 - nd] = cast[uint8](d + cast[uint64](48))
        nd = nd + 1
        v = q
    sys_write(cast[int32](1), &_digs[31 - nd], cast[uint64](nd + 1))
    return 0

def pr(id: uint64, val: uint64) -> int32:
    prn(id, cast[uint8](32))
    prn(val, cast[uint8](10))
    return 0

def prf(id: uint64, x: float64) -> int32:
    if x != x:
        pr(id, cast[uint64](0x7FF8000000000000))
        return 0
    _fbits[0] = x
    p: Ptr[uint64] = cast[Ptr[uint64]](&_fbits[0])
    pr(id, p[0])
    return 0

def fcl64(x: float64, lo: float64, hi: float64) -> float64:
    if x != x:
        return 0.0
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x

def fcl32(x: float32, lo: float32, hi: float32) -> float32:
    if x != x:
        return cast[float32](0.0)
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x
"""

C_PRELUDE = """\
/* generated by tests/fuzz/difftest/gen.py -- the C oracle */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
static int pr(uint64_t id, uint64_t v) {
    printf("%llu %llu\\n", (unsigned long long)id, (unsigned long long)v);
    return 0;
}
static int prf(uint64_t id, double x) {
    uint64_t b;
    if (x != x) return pr(id, 0x7FF8000000000000ULL);
    memcpy(&b, &x, 8);
    return pr(id, b);
}
static double fcl64(double x, double lo, double hi) {
    if (x != x) return 0.0;
    if (x < lo) return lo;
    if (x > hi) return hi;
    return x;
}
static float fcl32(float x, float lo, float hi) {
    if (x != x) return 0.0f;
    if (x < lo) return lo;
    if (x > hi) return hi;
    return x;
}
"""


if __name__ == "__main__":
    import sys
    # gen.py SEED [c [current|frozen]]
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    a, c = Program(seed, rules=sys.argv[3] if len(sys.argv) > 3 else "current").render()
    sys.stdout.write(a if (len(sys.argv) < 3 or sys.argv[2] != "c") else c)
