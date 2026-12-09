"""Inventory the game's COP2/GTE usage and look for hardware-timing assumptions.

    python3 gtescan.py                 # whole executable
    python3 gtescan.py 80052f18 80053c50

POPS recompiles MIPS; a recompiler that does not reproduce the GTE's interlock
behaviour breaks exactly the kind of hand-written renderer this game uses.  This
lists which GTE commands the game issues, and every place it reads a GTE result
fewer than N instructions after issuing the command that produces it.
"""
import os as _os, sys as _sys, struct

HERE = _os.path.dirname(_os.path.abspath(__file__))
EXE = _os.environ.get('PM_EXE', _os.path.join(HERE, '..', 'SLUS_008.84'))
HDR = 0x800
# read the load address from the PS-EXE header -- it is NOT always 0x80010000
# (Mortal Kombat Trilogy loads at 0x80100000, and a hardcoded TADDR reports
# every address 0xF0000 out)
TADDR = struct.unpack_from("<I", open(EXE, "rb").read(), 0x18)[0]

# GTE command function codes -> name, documented cycle count
GTE_CMD = {
    0x01: ('RTPS', 15),   0x06: ('NCLIP', 8),  0x0c: ('OP', 6),
    0x10: ('DPCS', 8),    0x11: ('INTPL', 8),  0x12: ('MVMVA', 8),
    0x13: ('NCDS', 19),   0x14: ('CDP', 13),   0x16: ('NCDT', 44),
    0x1b: ('NCCS', 17),   0x1c: ('CC', 11),    0x1e: ('NCS', 14),
    0x20: ('NCT', 30),    0x28: ('SQR', 5),    0x29: ('DCPL', 8),
    0x2a: ('DPCT', 17),   0x2d: ('AVSZ3', 5),  0x2e: ('AVSZ4', 6),
    0x30: ('RTPT', 23),   0x3d: ('GPF', 5),    0x3e: ('GPL', 5),
    0x3f: ('NCCT', 39),
}


def load():
    d = open(EXE, 'rb').read()
    tsize = struct.unpack_from('<I', d, 0x1c)[0]
    return d[HDR:HDR + tsize]


def decode(w):
    """Return ('cmd', fn, name) / ('mf', rt, rd) / ('mt', rt, rd) / ('lwc2'|'swc2', rt) / None"""
    op = w >> 26
    if op == 0x12:
        if w & (1 << 25):
            return ('cmd', w & 0x3f, GTE_CMD.get(w & 0x3f, ('?%02x' % (w & 0x3f), 0))[0])
        rs = (w >> 21) & 0x1f
        rt, rd = (w >> 16) & 0x1f, (w >> 11) & 0x1f
        if rs == 0:
            return ('mfc2', rt, rd)
        if rs == 2:
            return ('cfc2', rt, rd)
        if rs == 4:
            return ('mtc2', rt, rd)
        if rs == 6:
            return ('ctc2', rt, rd)
        return None
    if op == 0x32:
        return ('lwc2', (w >> 16) & 0x1f, None)
    if op == 0x3a:
        return ('swc2', (w >> 16) & 0x1f, None)
    return None


def main(lo=None, hi=None):
    text = load()
    end = TADDR + len(text)
    lo = lo or TADDR
    hi = hi or end
    print(f'executable {TADDR:08x}-{end:08x}, scanning {lo:08x}-{hi:08x}\n')

    words = struct.unpack(f'<{len(text)//4}I', text[:len(text) // 4 * 4])

    counts, sites = {}, []
    for i, w in enumerate(words):
        va = TADDR + i * 4
        if not (lo <= va < hi):
            continue
        d = decode(w)
        if d:
            sites.append((va, i, d))
            key = d[0] if d[0] != 'cmd' else 'cmd:' + d[2]
            counts[key] = counts.get(key, 0) + 1

    print('=== COP2 usage ===')
    for k in sorted(counts, key=lambda k: -counts[k]):
        n = counts[k]
        if k.startswith('cmd:'):
            nm = k[4:]
            cyc = next((c for f, (m, c) in GTE_CMD.items() if m == nm), '?')
            print(f'  {nm:<8} {n:>6}   ({cyc} cycles)')
        else:
            print(f'  {k:<8} {n:>6}')
    unknown = [k for k in counts if k.startswith('cmd:?')]
    if unknown:
        print('\n  !! undocumented GTE function codes:', unknown)

    # --- early result reads -------------------------------------------------
    # Real hardware interlocks: mfc2/cfc2/swc2 issued before the command retires
    # stalls the CPU.  Code that reads sooner than the command's cycle count is
    # relying on that interlock; a recompiler that ignores it reads stale data.
    print('\n=== reads of GTE results issued before the command could retire ===')
    print('    (these rely on the hardware interlock)\n')
    hits = 0
    for n, (va, i, d) in enumerate(sites):
        if d[0] != 'cmd':
            continue
        cyc = GTE_CMD.get(d[1], (None, 0))[1]
        if not cyc:
            continue
        # count instructions until the first result read
        for k in range(1, cyc + 1):
            j = i + k
            if j >= len(words):
                break
            d2 = decode(words[j])
            if d2 and d2[0] in ('mfc2', 'cfc2', 'swc2'):
                print(f'  {va:08x} {d[2]:<6} ({cyc:>2} cyc)  ->  '
                      f'{TADDR + j*4:08x} {d2[0]} after only {k} instruction(s)')
                hits += 1
                break
    print(f'\n  {hits} such sites')


if __name__ == '__main__':
    a = _sys.argv[1:]
    main(int(a[0], 16) if a else None, int(a[1], 16) if len(a) > 1 else None)
