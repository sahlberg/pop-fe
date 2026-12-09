"""Find tight busy-wait loops that poll a PS1 I/O register.

These are the classic emulator hang points: the game spins until a hardware
status bit changes, and if the emulator never sets it, the main loop dies.
"""
import os as _os, sys as _sys, struct
HERE = _os.path.dirname(_os.path.abspath(__file__))
EXE = _os.environ.get('PM_EXE', _os.path.join(HERE, '..', 'SLUS_008.84'))
_sys.path.insert(0, HERE)

HDR = 0x800
# read the load address from the PS-EXE header -- it is NOT always 0x80010000
# (Mortal Kombat Trilogy loads at 0x80100000, and a hardcoded TADDR reports
# every address 0xF0000 out)
TADDR = struct.unpack_from("<I", open(EXE, "rb").read(), 0x18)[0]
code = open(EXE, 'rb').read()[HDR:]
n = len(code) // 4
w = struct.unpack(f'<{n}I', code[:n * 4])

REGS = ['zero', 'at', 'v0', 'v1', 'a0', 'a1', 'a2', 'a3', 't0', 't1', 't2', 't3',
        't4', 't5', 't6', 't7', 's0', 's1', 's2', 's3', 's4', 's5', 's6', 's7',
        't8', 't9', 'k0', 'k1', 'gp', 'sp', 'fp', 'ra']
LOADS = {0x20: 'lb', 0x21: 'lh', 0x23: 'lw', 0x24: 'lbu', 0x25: 'lhu'}
BR = {0x04, 0x05, 0x06, 0x07, 0x14, 0x15, 0x16, 0x17}

IO_NAMES = [
    (0x1040, 0x1050, 'SIO0/pad'),
    (0x1050, 0x1060, 'SIO1'),
    (0x1070, 0x1078, 'IRQ'),
    (0x1080, 0x1100, 'DMA'),
    (0x1100, 0x1130, 'Timers'),
    (0x1800, 0x1804, 'CDROM'),
    (0x1810, 0x1818, 'GPU'),
    (0x1820, 0x1828, 'MDEC'),
    (0x1c00, 0x1e00, 'SPU'),
]


def ioname(off):
    for lo, hi, nm in IO_NAMES:
        if lo <= off < hi:
            return nm
    return f'io+0x{off:04x}'


def sx(v):
    return v - 0x10000 if v & 0x8000 else v


# map register -> io base, tracked linearly (lui reg,0x1f80 [+ ori/addiu])
iobase = {}
loops = []
for i in range(n):
    x = w[i]
    op = x >> 26
    if op == 0x0f:
        rt = (x >> 16) & 0x1f
        iobase[rt] = (x & 0xffff) << 16 if (x & 0xffff) == 0x1f80 else None
        continue
    if op in (0x0d, 0x09):                      # ori / addiu
        rs, rt = (x >> 21) & 0x1f, (x >> 16) & 0x1f
        b = iobase.get(rs)
        iobase[rt] = (b + (x & 0xffff)) if (b is not None and op == 0x0d) else \
                     (b + sx(x & 0xffff)) if b is not None else None
        continue
    # backward branch = loop
    if op in BR or op == 1:
        tgt = TADDR + i * 4 + 4 + (sx(x & 0xffff) << 2)
        va = TADDR + i * 4
        if not (0 < va - tgt <= 0x60):
            continue
        # scan the loop body for a load through an io-based register
        lo_i = (tgt - TADDR) // 4
        hits = []
        for j in range(lo_i, i + 1):
            y = w[j]
            yop = y >> 26
            if yop in LOADS:
                base = (y >> 21) & 0x1f
                b = iobase.get(base)
                off = sx(y & 0xffff)
                if b is not None and 0x1000 <= (b & 0xffff) + off < 0x2000:
                    eff = (b & 0xffff) + off
                    hits.append((TADDR + j * 4, LOADS[yop], eff))
        if hits:
            loops.append((tgt, va, hits))

print(f'{len(loops)} tight backward loops (<=0x60 bytes) polling an I/O register\n')
seen = set()
for tgt, va, hits in loops:
    key = (tgt, va)
    if key in seen:
        continue
    seen.add(key)
    regs = ', '.join(f'{ioname(e)} 0x1F80{e:04X}' for _, _, e in hits)
    print(f'  loop {tgt:08x}..{va:08x}   polls {regs}')
    for a, mn, e in hits:
        print(f'      {a:08x}: {mn} 0x1F80{e:04X}')
