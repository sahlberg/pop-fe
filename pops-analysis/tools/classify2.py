"""Rigorous classification of every `lui rt, 0x1f80` site: scratchpad vs I/O.

Walks forward from each lui through the enclosing function, tracking the register
(and copies of it), collecting every offset it is used with.
"""
import os as _os, sys as _sys
HERE = _os.path.dirname(_os.path.abspath(__file__))
DECRYPTED = _os.path.join(HERE, '..', 'decrypted')
EXE = _os.environ.get('PM_EXE', _os.path.join(HERE, '..', 'SLUS_008.84'))
_sys.path.insert(0, HERE)
import struct, bisect

EXE = EXE
HDR = 0x800
# read the load address from the PS-EXE header -- it is NOT always 0x80010000
# (Mortal Kombat Trilogy loads at 0x80100000, and a hardcoded TADDR reports
# every address 0xF0000 out)
TADDR = struct.unpack_from("<I", open(EXE, "rb").read(), 0x18)[0]
REGS = ['zero', 'at', 'v0', 'v1', 'a0', 'a1', 'a2', 'a3', 't0', 't1', 't2', 't3',
        't4', 't5', 't6', 't7', 's0', 's1', 's2', 's3', 's4', 's5', 's6', 's7',
        't8', 't9', 'k0', 'k1', 'gp', 'sp', 'fp', 'ra']
LS = {0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x28, 0x29, 0x2a, 0x2b, 0x2e, 0x32, 0x3a}

code = open(EXE, 'rb').read()[HDR:]
n = len(code) // 4
w = struct.unpack(f'<{n}I', code[:n * 4])
rets = [i for i, x in enumerate(w) if x == 0x03e00008]


def sx(v):
    return v - 0x10000 if v & 0x8000 else v


def func_end(i):
    j = bisect.bisect_left(rets, i)
    return rets[j] + 2 if j < len(rets) else n


def analyse(i):
    """Track the register defined by lui at index i. Returns list of (kind, offset)."""
    rt0 = (w[i] >> 16) & 0x1f
    live = {rt0}
    uses = []
    end = min(func_end(i), i + 4000)
    for k in range(i + 1, end):
        x = w[k]
        op = x >> 26
        rs = (x >> 21) & 0x1f
        rtf = (x >> 16) & 0x1f
        rd = (x >> 11) & 0x1f
        if op in LS and rs in live:
            uses.append(('mem', sx(x & 0xffff)))
        elif op == 0x0d and rs in live:          # ori
            uses.append(('ori', x & 0xffff))
            live.add(rtf)
        elif op == 0x09 and rs in live:          # addiu
            uses.append(('addiu', sx(x & 0xffff)))
            live.add(rtf)
        elif op == 0 and (x & 0x3f) in (0x20, 0x21) and (rs in live or rtf in live):
            uses.append(('addreg', None))        # dynamic index add
            live.add(rd)
        elif op == 0 and (x & 0x3f) == 0x25 and rtf == 0 and rs in live:
            live.add(rd)                          # move
        # kill on redefinition
        if op == 0x0f and rtf in live and k != i:
            live.discard(rtf)
        elif op in (0x09, 0x0d, 0x0c, 0x0e, 0x23, 0x24, 0x25, 0x20, 0x21) and rtf in live and rs not in live:
            live.discard(rtf)
        if not live:
            break
    return uses


sites = [i for i, x in enumerate(w) if (x >> 26) == 0x0f and (x & 0xffff) == 0x1f80]
print(f'total `lui rX, 0x1f80` sites: {len(sites)}')

spad, io, mixed, unknown = [], [], [], []
for i in sites:
    uses = analyse(i)
    offs = [o for kind, o in uses if o is not None]
    dyn = any(o is None for _, o in uses)
    if not offs:
        (unknown if not dyn else spad).append((i, uses))
        continue
    lo = [o for o in offs if 0 <= o < 0x400]
    hi = [o for o in offs if 0x1000 <= o < 0x2000]
    other = [o for o in offs if o not in lo and o not in hi]
    if hi and not lo:
        io.append((i, uses))
    elif lo and not hi:
        spad.append((i, uses))
    elif hi and lo:
        mixed.append((i, uses))
    else:
        unknown.append((i, uses))

print(f'  SCRATCHPAD : {len(spad)}')
print(f'  I/O        : {len(io)}')
print(f'  MIXED      : {len(mixed)}   <-- must inspect')
print(f'  UNKNOWN    : {len(unknown)} <-- must inspect')
print()
for name, lst in (('I/O', io), ('MIXED', mixed), ('UNKNOWN', unknown)):
    if not lst:
        continue
    print(f'===== {name} =====')
    for i, uses in lst:
        rt = (w[i] >> 16) & 0x1f
        u = ', '.join(f'{k}{"" if o is None else f"+0x{o & 0xffff:x}"}' for k, o in uses[:10])
        print(f'  {TADDR+i*4:08x} lui ${REGS[rt]:<4}: {u}')
print()
print('=== does anything reference 0x801F0000-0x801F03FF? ===')
for i, x in enumerate(w):
    if (x >> 26) == 0x0f and (x & 0xffff) == 0x801f:
        rt = (x >> 16) & 0x1f
        for j in range(i + 1, min(i + 10, n)):
            y = w[j]
            if ((y >> 21) & 0x1f) == rt:
                off = (y & 0xffff) if (y >> 26) == 0x0d else sx(y & 0xffff)
                print(f'  {TADDR+i*4:08x}: lui ${REGS[rt]},0x801f -> {TADDR+j*4:08x} op=0x{y>>26:02x} off=0x{off & 0xffff:04x}'
                      + ('   *** IN OUR WINDOW ***' if 0 <= off < 0x400 else ''))
                break
