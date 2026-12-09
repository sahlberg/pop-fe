"""Derive the game's RAM usage: static references, zero holes, heap init."""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
DECRYPTED = _os.path.join(HERE, '..', 'decrypted')
EXE = _os.environ.get('PM_EXE', _os.path.join(HERE, '..', 'SLUS_008.84'))
_sys.path.insert(0, HERE)
import struct, collections

EXE = EXE
HDR = 0x800
# read the load address from the PS-EXE header -- it is NOT always 0x80010000
# (Mortal Kombat Trilogy loads at 0x80100000, and a hardcoded TADDR reports
# every address 0xF0000 out)
TADDR = struct.unpack_from("<I", open(EXE, "rb").read(), 0x18)[0]
TEXT_END = 0x80086800

raw = open(EXE, 'rb').read()
code = raw[HDR:]
n = len(code) // 4
w = struct.unpack(f'<{n}I', code[:n * 4])


def sx(v):
    return v - 0x10000 if v & 0x8000 else v


# ---- 1. all statically formed 0x80xxxxxx addresses (lui + dependent op) ----
refs = set()
for i, x in enumerate(w):
    if (x >> 26) != 0x0f:
        continue
    hi = x & 0xffff
    if not (0x8000 <= hi <= 0x801f):
        continue
    rt = (x >> 16) & 0x1f
    base = hi << 16
    used = False
    for j in range(i + 1, min(i + 16, n)):
        y = w[j]
        op = y >> 26
        b = (y >> 21) & 0x1f
        if b == rt:
            if op in (0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x28, 0x29,
                      0x2a, 0x2b, 0x2e, 0x32, 0x3a, 0x09):
                refs.add((base + sx(y & 0xffff)) & 0xffffffff)
                used = True
            elif op == 0x0d:
                refs.add(base + (y & 0xffff))
                used = True
        if op == 0x0f and ((y >> 16) & 0x1f) == rt:
            break
    if not used:
        refs.add(base)

hi_refs = sorted(r for r in refs if r >= TEXT_END)
print(f'static refs total {len(refs)}; above text-end 0x{TEXT_END:08x}: {len(hi_refs)}')
print('  highest 25:', ' '.join(f'{a:08x}' for a in hi_refs[-25:]))
print('  lowest 25 above text:', ' '.join(f'{a:08x}' for a in hi_refs[:25]))

# ---- 2. 64KB-aligned candidate bases and whether anything is referenced in [base, base+0x400) ----
print()
print('=== 64KB-aligned candidate bases, refs landing in [base, base+0x400) ===')
for base in range(0x80090000, 0x80200000, 0x10000):
    inwin = [r for r in refs if base <= r < base + 0x400]
    near = [r for r in refs if base <= r < base + 0x10000]
    print(f'  0x{base:08x}: refs in first 1KB = {len(inwin):<3} refs in whole 64KB = {len(near)}')

# ---- 3. large zero runs inside the loaded image (unused padding) ----
print()
print('=== zero runs >= 0x400 inside the loaded text image ===')
runs, start = [], None
for off in range(0, len(code)):
    if code[off] == 0:
        if start is None:
            start = off
    else:
        if start is not None and off - start >= 0x400:
            runs.append((TADDR + start, off - start))
        start = None
if start is not None and len(code) - start >= 0x400:
    runs.append((TADDR + start, len(code) - start))
for a, ln in runs:
    print(f'  {a:08x} .. {a+ln:08x}  ({ln} bytes)')
