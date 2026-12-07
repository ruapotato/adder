#!/usr/bin/env python3
# wrap_linux.py IN OUT: host_ac's native "user ELF" (ELF32 wrapper, 64-bit
# code at vaddr 0, data at DATA_BASE) -> a Linux x86_64 ELF64 that runs
# main(argc, argv) and exits with its result.  The code is position
# independent and reaches its data RIP-relative, so both segments are moved
# up by one constant.
import struct, sys
src = open(sys.argv[1], 'rb').read()
assert src[:5] == b'\x7fELF\x01'
e_entry, e_phoff = struct.unpack_from('<II', src, 24)
e_phnum = struct.unpack_from('<H', src, 44)[0]
segs = []
for i in range(e_phnum):
    p_type, p_off, p_va, p_pa, p_fsz, p_msz, p_fl, p_al = struct.unpack_from('<8I', src, e_phoff + 32 * i)
    assert p_type == 1
    segs.append((p_va, src[p_off:p_off + p_fsz], p_msz))
code_va, code, code_msz = segs[0]
assert code_va == 0
# the emitter's stub at e_entry: ... call main ...; find the call rel32
stub = code[e_entry:]
k = stub.index(b'\xe8')
rel = struct.unpack_from('<i', stub, k + 1)[0]
main = e_entry + k + 5 + rel
BASE = 0x400000
# our stub goes after the code
st_off = len(code)
tgt = main - (st_off + 12)
mystub = (b'\x48\x8b\x3c\x24'            # mov rdi, [rsp]      argc
          b'\x48\x8d\x74\x24\x08'        # lea rsi, [rsp+8]    argv
          b'\xe8' + struct.pack('<i', main - (st_off + 14)) +
          b'\x89\xc7'                    # mov edi, eax
          b'\xb8\x3c\x00\x00\x00'        # mov eax, 60
          b'\x0f\x05')                   # syscall
code = code + mystub
out = bytearray()
phnum = len(segs)
hdr = 64 + 56 * phnum
def pad(n):
    return (n + 0xFFF) & ~0xFFF
offs = []
o = pad(hdr)
blobs = [code] + [s[1] for s in segs[1:]]
vas = [0] + [s[0] for s in segs[1:]]
mszs = [len(code)] + [s[2] for s in segs[1:]]
for b in blobs:
    offs.append(o)
    o = pad(o + len(b))
out += b'\x7fELF\x02\x01\x01' + b'\0' * 9
out += struct.pack('<HHIQQQIHHHHHH', 2, 62, 1, BASE + st_off, 64, 0, 0, 64, 56, phnum, 0, 0, 0)
for b, va, off, msz in zip(blobs, vas, offs, mszs):
    out += struct.pack('<IIQQQQQQ', 1, 7, off, BASE + va, BASE + va, len(b), max(msz, len(b)), 0x1000)
for b, off in zip(blobs, offs):
    out += b'\0' * (off - len(out))
    out += b
open(sys.argv[2], 'wb').write(out)
