"""Find loads/stores with a NEGATIVE offset through a scratchpad-derived base.

Under POPS these underflow below the emulated scratchpad window (0x13000) and
corrupt the emulator's own PSP scratchpad, where on real hardware they would be
discarded harmlessly.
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
MEM = {0x20: 'lb', 0x21: 'lh', 0x22: 'lwl', 0x23: 'lw', 0x24: 'lbu', 0x25: 'lhu',
       0x26: 'lwr', 0x28: 'sb', 0x29: 'sh', 0x2a: 'swl', 0x2b: 'sw', 0x2e: 'swr',
       0x32: 'lwc2', 0x3a: 'swc2'}
STORES = {0x28, 0x29, 0x2a, 0x2b, 0x2e, 0x3a}


def sx(v):
    return v - 0x10000 if v & 0x8000 else v


def scratch_regs_at(lo, hi):
    """Registers holding a scratchpad-derived value anywhere in [lo,hi).

    Seeded with any register that is `lui r,0x1f80` in range, plus $s0 which the
    renderer inherits from its caller at 0x800526a0.
    """
    live = set()
    if lo >= 0x80052f18:
        live.add(16)                       # $s0 inherited = 0x1F800000
    for va in range(lo, hi, 4):
        x = w[(va - TADDR) // 4]
        op = x >> 26
        rs, rt, rd = (x >> 21) & 0x1f, (x >> 16) & 0x1f, (x >> 11) & 0x1f
        if op == 0x0f:
            (live.add if (x & 0xffff) == 0x1f80 else live.discard)(rt) \
                if (x & 0xffff) == 0x1f80 or rt in live else None
        elif op in (0x09, 0x0d) and rs in live:
            live.add(rt)
        elif op == 0 and (x & 0x3f) in (0x20, 0x21) and (rs in live or rt in live):
            live.add(rd)                   # add/addu with scratchpad base
        elif op == 0 and (x & 0x3f) == 0x25 and rt == 0 and rs in live:
            live.add(rd)                   # move
    return live


RANGES = [('renderer', 0x80052f18, 0x80053c50),
          ('setup',    0x8005251c, 0x80052f18),
          ('whole exe', TADDR, 0x80086800)]

for label, lo, hi in RANGES:
    live = scratch_regs_at(lo, hi)
    hits = []
    for va in range(lo, hi, 4):
        x = w[(va - TADDR) // 4]
        op = x >> 26
        if op not in MEM:
            continue
        base = (x >> 21) & 0x1f
        off = sx(x & 0xffff)
        if base in live and off < 0:
            hits.append((va, MEM[op], base, off, op in STORES))
    nst = sum(1 for h in hits if h[4])
    print(f'=== {label} ({lo:08x}-{hi:08x}): {len(hits)} negative-offset accesses '
          f'via scratchpad-derived base ({nst} are STORES) ===')
    for va, mn, base, off, isst in hits:
        print(f'   {va:08x}: {mn:<5} {off:5d} (${REGS[base]}){"   <-- STORE" if isst else ""}')
    print()
