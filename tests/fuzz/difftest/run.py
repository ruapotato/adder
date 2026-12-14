#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 David Hamner
"""tests/fuzz/difftest/run.py -- differential testing of every Adder lane.

Each program from gen.py is compiled and run several ways; the outputs must
agree with the C oracle (the same program in C, built by clang -O0). There
are two oracles, because the language has two sets of integer rules
(LANGUAGE.md "Signedness of operations", "The frozen bootstrap"; gen.py):
the lanes seed, ad and adopt are frozen at the rules of before 2026-12-07
and are compared with the "frozen" oracle (p_frozen.c), every other lane
with the "current" one (p.c). The Adder source is the same for both.

  seed    the Python seed, x86_64-linux, run on the host
  ad      the self-hosted compiler's native x86_64 backend (codegen.ad),
          wrapped into a Linux ELF by ../ad_codegen_host.py
  adopt   the same with --opt
  llvm    host_ac --backend=llvm, clang -O2, x86_64, run on the host
  llvm0   the same at clang -O0
  thumb   host_ac --backend=llvm --target=thumbv7em-none-eabihf, clang -O2,
          linked with rt_thumb.c, run under qemu-arm -cpu cortex-m7
  thumbz  the same at -Oz (host_ac -Oz: every function `minsize optsize`;
          clang -Oz)
  adderc  adderc, the compiler that runs on a Hamnix Micro device, built for the
          PC (scripts/adderc_host.sh; $ADDERC or build/adderc/adderc), writing a static
          Linux ARM program itself (--linux); run under qemu-arm -cpu cortex-m7
  adderc32  the same with --fp32: float64 in software (the Cortex-M4F's way)

A lane that refuses a program cleanly ("reject") is counted, not failed.
A lane that crashes, hangs or prints something else is a FAIL; the case is
kept under the output directory with the source, the C oracle and each
lane's output.

  python3 tests/fuzz/difftest/run.py --seed 1 --count 200 -j 4
  python3 tests/fuzz/difftest/run.py --quick          # CI size: 30 programs, profile llvm
  python3 tests/fuzz/difftest/run.py --one 1234 --keep  # rerun one seed
  python3 tests/fuzz/difftest/run.py --no-float32 --lanes llvm,thumb ...
  python3 tests/fuzz/difftest/run.py --emit-c 1234 --rules frozen

Exit status: 0 = no failure, 1 = at least one failure.
"""

import argparse
import collections
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import gen  # noqa: E402

ALL_LANES = ["seed", "ad", "adopt", "llvm", "llvm0", "thumb", "thumbz", "adderc", "adderc32"]
# The frozen bootstrap (the Python seed, the hand-written x86_64 back end)
# keeps the integer rules of before 2026-12-07; the others follow LANGUAGE.md.
FROZEN_LANES = ("seed", "ad", "adopt")
ORACLE = {"current": "c", "frozen": "cfrozen"}      # rule set -> result name
ORACLE_SRC = {"current": "p.c", "frozen": "p_frozen.c"}


def lane_rules(ln):
    return "frozen" if ln in FROZEN_LANES else "current"
ADDERC = Path(os.environ.get("ADDERC", REPO / "build" / "adderc" / "adderc"))
HOST_AC = Path(os.environ.get("ADDER_HOST_AC", REPO / "build" / "cutover" / "host_ac.elf"))
CLANG = os.environ.get("BENCH_CLANG") or (shutil.which("clang-19") and "clang-19") or "clang"
THUMB_CF = ["--target=thumbv7em-none-eabihf", "-mcpu=cortex-m7", "-mfpu=fpv5-d16",
            "-mfloat-abi=hard", "-ffreestanding", "-fno-builtin", "-w"]
COMPILE_TIMEOUT = 120
RUN_TIMEOUT = 10


class R:
    """One lane's result: kind in ok | reject | crash | runfail | skip."""
    def __init__(self, kind, out="", code=0, detail=""):
        self.kind, self.out, self.code, self.detail = kind, out, code, detail

    def key(self):
        return (self.out, self.code)


def sh(cmd, timeout, cwd=None, env=None):
    try:
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True,
                           timeout=timeout, errors="replace")
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return "timeout", "", "timeout"


def run_bin(cmd):
    rc, out, err = sh(cmd, RUN_TIMEOUT)
    if rc == "timeout":
        return R("runfail", detail="run timeout")
    if rc < 0:
        return R("runfail", out, rc, f"signal {-rc}")
    return R("ok", out, rc & 0xFF)


def first_err(text):
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("warning") or ": warning:" in line:
            continue
        if re.match(r"^\d+ \|", line) or line.startswith("|") or line.startswith("note:"):
            continue
        return line[:200]
    return text.strip()[:200]


def compiler_crashed(rc, err):
    if rc == "timeout":
        return True
    if isinstance(rc, int) and rc < 0:
        return True
    return "Traceback (most recent call last)" in err


# ----------------------------------------------------------------- lanes
def lane_c(d, rules="current"):
    # clang -O0: gcc folds `(double)(int16_t)(-x)` into `-(double)x`, which is
    # -0.0 for x == 0 even at -O0, and so produced wrong expected values.
    exe = d / (ORACLE[rules] + ".bin")
    rc, out, err = sh([CLANG, "-O0", "-w", "-fwrapv", "-fno-strict-aliasing",
                       "-ffp-contract=off", "-o", str(exe), str(d / ORACLE_SRC[rules])], COMPILE_TIMEOUT)
    if rc != 0:
        return R("crash", detail="oracle does not compile: " + first_err(err))
    return run_bin([str(exe)])


def lane_seed(d):
    env = dict(os.environ)
    rc, out, err = sh([sys.executable, "-m", "compiler.adder", "compile", "--target=x86_64-linux",
                       str(d / "p.ad"), "-o", str(d / "seed.bin")], COMPILE_TIMEOUT, cwd=str(REPO), env=env)
    if compiler_crashed(rc, err):
        return R("crash", detail=first_err(err[-2000:]) if rc != "timeout" else "compile timeout")
    if rc != 0:
        return R("reject", detail=first_err(err + out))
    return run_bin([str(d / "seed.bin")])


def lane_ad(d, opt):
    import ad_codegen_host as ach
    src = (d / "p.ad").read_text()
    try:
        res = ach.run_through_codegen_ad(0, src, d / ("adopt" if opt else "ad"), keep=True, opt=opt)
    except Exception as e:  # driver error
        return R("crash", detail=f"harness: {e}")
    if res.kind == "unsupported":
        return R("reject", detail=str(res.detail)[:200])
    if res.kind == "drivererror":
        return R("crash", detail=str(res.detail)[:200])
    if res.kind == "runfail":
        return R("runfail", res.stdout or "", 0, res.detail)
    return R("ok", (res.stdout + "\n") if res.stdout else "", res.exit)


def emit_ll(d, name, extra):
    ll = d / f"{name}.ll"
    rc, out, err = sh([str(HOST_AC), "--backend=llvm"] + extra + [str(d / "p.ad"), str(ll)], COMPILE_TIMEOUT)
    if compiler_crashed(rc, err):
        return None, R("crash", detail="host_ac: " + (first_err(err) if rc != "timeout" else "timeout"))
    if rc != 0:
        return None, R("reject", detail=first_err(err + out))
    return ll, None


def lane_llvm(d, opt="-O2", name="llvm"):
    ll, bad = emit_ll(d, name, [])
    if bad:
        return bad
    bailed = re.findall(r"^; BAILED @(\S+) reason=(\d+) site=(\d+)", ll.read_text(), re.M)
    if bailed:
        # on x86_64 a bailed function's body would come from the native
        # backend; this harness links the .ll alone, so it is a refusal
        return R("reject", detail=f"BAILED reason={bailed[0][1]} site={bailed[0][2]}")
    rc, out, err = sh([CLANG, opt, "-w", str(ll), str(REPO / "scripts" / "adder_llvm_runtime.c"),
                       "-o", str(d / f"{name}.bin")], COMPILE_TIMEOUT)
    if rc != 0:
        return R("crash", detail="clang: " + first_err(err))
    return run_bin([str(d / f"{name}.bin")])


_RT_O = None


def thumb_rt():
    global _RT_O
    if _RT_O is None:
        o = REPO / "build" / "difftest" / f"rt_thumb.{os.getpid()}.o"
        o.parent.mkdir(parents=True, exist_ok=True)
        rc, out, err = sh([CLANG] + THUMB_CF + ["-O2", "-c", str(HERE / "rt_thumb.c"), "-o", str(o)], 60)
        if rc != 0:
            raise RuntimeError("rt_thumb.c: " + err)
        _RT_O = o
    return _RT_O


def lane_thumb(d, opt="-O2", name="thumb"):
    ll, bad = emit_ll(d, name, ["--target=thumbv7em-none-eabihf", opt])
    if bad:
        return bad
    o = d / f"{name}.o"
    rc, out, err = sh([CLANG] + THUMB_CF + [opt, "-x", "ir", "-c", str(ll), "-o", str(o)], COMPILE_TIMEOUT)
    if rc != 0:
        return R("crash", detail="clang: " + first_err(err))
    elf = d / f"{name}.bin"
    rc, out, err = sh(["ld.lld", "-static", "-e", "_start", str(o), str(thumb_rt()), "-o", str(elf)], 60)
    if rc != 0:
        return R("crash", detail="ld.lld: " + first_err(err))
    return run_bin(["qemu-arm", "-cpu", "cortex-m7", str(elf)])


def lane_adderc(d, name="adderc", extra=()):
    elf = d / f"{name}.bin"
    rc, out, err = sh([str(ADDERC), "--linux"] + list(extra) + [str(d / "p.ad"), "-o", str(elf)], COMPILE_TIMEOUT)
    if compiler_crashed(rc, err):
        return R("crash", detail="adderc: " + (first_err(err) if rc != "timeout" else "timeout"))
    if rc != 0:
        return R("reject", detail=first_err(err + out))
    return run_bin(["qemu-arm", "-cpu", "cortex-m7", str(elf)])


LANE_FN = {
    "adderc": lane_adderc,
    "adderc32": lambda d: lane_adderc(d, "adderc32", ["--fp32"]),
    "seed": lane_seed,
    "ad": lambda d: lane_ad(d, False),
    "adopt": lambda d: lane_ad(d, True),
    "llvm": lane_llvm,
    "llvm0": lambda d: lane_llvm(d, "-O0", "llvm0"),
    "thumb": lane_thumb,
    "thumbz": lambda d: lane_thumb(d, "-Oz", "thumbz"),
}


# ----------------------------------------------------------------- one case
def check(seed, features, lanes, workroot, keep, size):
    d = workroot / f"s{seed}"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    # one Adder text, and the C oracle of each rule set a lane here follows
    a, c_cur, c_frozen = gen.Program(seed, features, size).render_both()
    (d / "p.ad").write_text(a)
    ctext = {"current": c_cur, "frozen": c_frozen}
    res = {}
    for rules in oracle_rules(lanes):
        (d / ORACLE_SRC[rules]).write_text(ctext[rules])
        res[ORACLE[rules]] = lane_c(d, rules)
    if any(r.kind == "runfail" and "timeout" in r.detail for r in res.values()):
        # the program itself runs too long (calls nested in loops multiply):
        # nothing to compare against
        if not keep:
            shutil.rmtree(d, ignore_errors=True)
        return seed, [], {name: ("skip", "") for name in res}
    for ln in lanes:
        try:
            res[ln] = LANE_FN[ln](d)
        except Exception as e:  # never let one lane kill the run
            res[ln] = R("crash", detail=f"harness exception: {e!r}")
    fails = []
    for rules in oracle_rules(lanes):
        ref = res[ORACLE[rules]]
        if ref.kind != "ok":
            fails.append((ORACLE[rules], ref.kind + " " + ref.detail))
    for ln in lanes:
        r = res[ln]
        ref = res[ORACLE[lane_rules(ln)]]
        if r.kind in ("crash", "runfail"):
            fails.append((ln, f"{r.kind}: {r.detail}"))
        elif r.kind == "ok" and ref.kind == "ok" and r.key() != ref.key():
            fails.append((ln, "MISMATCH " + describe_diff(ref, r, a)))
    for ln, r in res.items():
        (d / f"out.{ln}.txt").write_text(f"kind={r.kind} code={r.code} detail={r.detail}\n{r.out}")
    if not fails and not keep:
        shutil.rmtree(d, ignore_errors=True)
    summary = {ln: (r.kind, r.detail if r.kind == "reject" else "") for ln, r in res.items()}
    return seed, fails, summary


def oracle_rules(lanes):
    """The rule sets whose oracle the given lanes need (current first)."""
    return [rs for rs in gen.RULES if any(lane_rules(ln) == rs for ln in lanes)] or ["current"]


def describe_diff(ref, r, src=""):
    """First differing output line, and the print statement that made it."""
    if ref.code != r.code and ref.out == r.out:
        return f"exit {r.code} != {ref.code}"
    a, b = ref.out.splitlines(), r.out.splitlines()
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else "<none>"
        y = b[i] if i < len(b) else "<none>"
        if x != y:
            where = ""
            pid = (x.split() or [""])[0]
            m = re.search(r"^\s*(prf?\(" + re.escape(pid) + r", .*)$", src, re.M) if pid.isdigit() else None
            if m:
                where = " at `" + m.group(1)[:160] + "`"
            return f"line {i + 1}: got {y!r} want {x!r}{where}"
    return "?"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seed", type=int, default=1, help="first program seed")
    ap.add_argument("--count", type=int, default=100, help="number of programs")
    ap.add_argument("--one", type=int, help="run just this seed")
    ap.add_argument("--quick", action="store_true", help="CI size: 30 programs, small")
    ap.add_argument("-j", "--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 3))
    ap.add_argument("--lanes", default=",".join(ALL_LANES))
    ap.add_argument("--size", type=float, default=1.0, help="program size factor")
    ap.add_argument("--keep", action="store_true", help="keep passing cases too")
    ap.add_argument("--out", default=str(REPO / "build" / "difftest"))
    ap.add_argument("--emit", type=int, help="print the Adder source for this seed and exit")
    ap.add_argument("--emit-c", type=int, help="print the C oracle for this seed and exit")
    ap.add_argument("--rules", default="current", choices=gen.RULES,
                    help="the rule set of the oracle --emit-c prints (default current;"
                    " frozen: what the lanes " + ", ".join(FROZEN_LANES) + " are compared with)")
    ap.add_argument("--profile", default="all",
                    help="feature set(s), comma separated: " + ", ".join(sorted(gen.PROFILES))
                    + " (llvm: inside the LLVM lane's subset; seed: avoid the seed's known"
                    " limits; native: inside the native backend's subset)")
    for f in gen.ALL_FEATURES:
        ap.add_argument(f"--no-{f}", action="store_true", help=f"disable feature {f}")
    args = ap.parse_args()
    if args.quick and args.profile == "all":
        args.profile = "llvm"              # CI: every lane compiles every program
    off = set()
    for prof in args.profile.split(","):
        if prof not in gen.PROFILES:
            ap.error(f"unknown profile {prof}")
        off |= set(gen.PROFILES[prof])
    features = [f for f in gen.ALL_FEATURES
                if f not in off and not getattr(args, "no_" + f.replace("-", "_"))]
    if args.emit is not None or args.emit_c is not None:
        a, c = gen.Program(args.emit if args.emit is not None else args.emit_c, features, args.size,
                           args.rules).render()
        sys.stdout.write(a if args.emit is not None else c)
        return 0
    lanes = [x for x in args.lanes.split(",") if x]
    for ln in lanes:
        if ln not in LANE_FN:
            ap.error(f"unknown lane {ln}")
    if any(ln in ("llvm", "llvm0", "thumb", "thumbz") for ln in lanes) and not HOST_AC.exists():
        print(f"no {HOST_AC}: bootstrap it (scripts/_adder_cc.sh adder_cc_bootstrap)", file=sys.stderr)
        return 2
    if not shutil.which("qemu-arm"):
        for ln in ("thumb", "thumbz", "adderc", "adderc32"):
            if ln in lanes:
                print(f"qemu-arm missing: dropping the {ln} lane", file=sys.stderr)
                lanes.remove(ln)
    if ("adderc" in lanes or "adderc32" in lanes) and not ADDERC.exists():
        print(f"no {ADDERC}: build it (scripts/adderc_host.sh)", file=sys.stderr)
        return 2
    if any(ln in ("ad", "adopt") for ln in lanes):
        import ad_codegen_host as ach
        ach.build_driver()
    size = args.size
    if args.quick:
        args.count, size = 30, min(size, 0.6)
    seeds = [args.one] if args.one is not None else list(range(args.seed, args.seed + args.count))
    workroot = Path(args.out)
    workroot.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    nfail = 0
    stats = collections.defaultdict(collections.Counter)
    reasons = collections.defaultdict(collections.Counter)
    with ProcessPoolExecutor(max_workers=args.jobs) as ex:
        futs = [ex.submit(check, s, features, lanes, workroot, args.keep or args.one is not None, size)
                for s in seeds]
        for fu in futs:
            seed, fails, summary = fu.result()
            for ln, (kind, why) in summary.items():
                stats[ln][kind] += 1
                if kind == "reject":
                    reasons[ln][re.sub(r"\d+", "N", why)[:110]] += 1
            if fails:
                nfail += 1
                print(f"FAIL seed {seed}: " + "; ".join(f"{ln}: {w}" for ln, w in fails), flush=True)
    dt = time.time() - t0
    print(f"\n{len(seeds)} programs in {dt:.0f}s, {nfail} failing (cases in {workroot})")
    for ln in [ORACLE[rs] for rs in oracle_rules(lanes)] + lanes:
        print(f"  {ln:7s} " + " ".join(f"{k}={v}" for k, v in sorted(stats[ln].items())))
    for ln in lanes:
        for why, n in reasons[ln].most_common(4):
            print(f"    {ln} reject x{n}: {why}")
    return 1 if nfail else 0


if __name__ == "__main__":
    sys.exit(main())
