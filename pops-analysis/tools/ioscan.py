"""Inventory the game's direct hardware I/O -- including the pointer-based kind.

Every earlier scan (classify2.py, the "three direct hardware accesses" claim)
looked for `lui rX,0x1f80` and therefore saw almost nothing.  This game keeps
its I/O base addresses as *words in the data segment* and loads them, so that
addressing mode never appears.

Two passes:
  1. find every data word whose value is in 0x1F801000..0x1F802000
  2. count the `lui`/offset pairs in the code that form the ADDRESS OF that
     data word -- i.e. how many code sites reach for that pointer

The ref count is what matters: it says how big a surface each hardware block is.

    python3 ioscan.py            # the table
    python3 ioscan.py -v         # plus every referencing site
"""
import os, sys, struct

HERE = os.path.dirname(os.path.abspath(__file__))
EXE = os.environ.get('PM_EXE', os.path.join(HERE, '..', 'SLUS_008.84'))
EXEHDR = 0x800
# read the load address from the PS-EXE header -- see the note in negoff.py
TADDR = struct.unpack_from("<I", open(EXE, "rb").read(), 0x18)[0]

_img = open(EXE, 'rb').read()
_n = (len(_img) - EXEHDR) // 4
_w = struct.unpack_from(f'<{_n}I', _img, EXEHDR)

DMA_CH = {0x80: 'DMA ch0 (MDECin)', 0x90: 'DMA ch1 (MDECout)', 0xA0: 'DMA ch2 (GPU)',
          0xB0: 'DMA ch3 (CD)', 0xC0: 'DMA ch4 (SPU)', 0xD0: 'DMA ch5 (PIO)',
          0xE0: 'DMA ch6 (OTC)', 0xF0: 'DMA DPCR/DICR'}


def block(a):
    if 0x1F801000 <= a <= 0x1F80103F: return 'Memory control'
    if 0x1F801040 <= a <= 0x1F80105F: return 'SIO0/SIO1 (pad/memcard)'
    if 0x1F801070 <= a <= 0x1F801077: return 'IRQ I_STAT/I_MASK'
    if 0x1F801080 <= a <= 0x1F8010FF: return DMA_CH.get(a & 0xF0, 'DMA')
    if 0x1F801100 <= a <= 0x1F80110F: return 'Root counter 0'
    if 0x1F801110 <= a <= 0x1F80111F: return 'Root counter 1'
    if 0x1F801120 <= a <= 0x1F80112F: return 'Root counter 2'
    if 0x1F801800 <= a <= 0x1F801803: return 'CD-ROM'
    if 0x1F801810 <= a <= 0x1F801813: return 'GPU GP0'
    if 0x1F801814 <= a <= 0x1F801817: return 'GPU GP1/STAT'
    if 0x1F801820 <= a <= 0x1F801827: return 'MDEC'
    if 0x1F801C00 <= a <= 0x1F801FFF: return 'SPU'
    return 'other I/O'


def pointer_words():
    """{data vaddr: io address} for every word that holds an I/O register address."""
    out = {}
    for i in range(_n):
        v = _w[i]
        if 0x1F801000 <= v <= 0x1F802000:
            out[TADDR + i * 4] = v
    return out


# opcodes whose immediate combines with a preceding lui to form an address
_ADDR_OPS = {0x08, 0x09, 0x0D, 0x20, 0x21, 0x23, 0x24, 0x25, 0x28, 0x29, 0x2B}


def refs_to(addrs, window=12):
    """{target address: [site vaddr]} for lui+immediate pairs forming each target."""
    hits = {a: [] for a in addrs}
    for i in range(_n - 1):
        x = _w[i]
        if (x >> 26) != 0x0F:                       # lui
            continue
        rt, hi = (x >> 16) & 31, x & 0xFFFF
        for j in range(i + 1, min(i + window, _n)):
            y = _w[j]
            op = y >> 26
            if op not in _ADDR_OPS or ((y >> 21) & 31) != rt:
                continue
            lo = y & 0xFFFF
            if lo & 0x8000:
                lo -= 0x10000
            t = ((hi << 16) + lo) & 0xFFFFFFFF
            if t in hits:
                hits[t].append(TADDR + i * 4)
            break
    return hits


def main(verbose=False):
    ptrs = pointer_words()
    hits = refs_to(set(ptrs))

    rows = {}
    for va, io in ptrs.items():
        b = block(io)
        r = rows.setdefault(b, {'ptrs': [], 'io': set(), 'refs': 0})
        r['ptrs'].append(va)
        r['io'].add(io)
        r['refs'] += len(hits[va])

    print(f'{EXE}\n')
    print(f'{"block":26s} {"refs":>5s}  {"registers":34s} pointer words')
    print('-' * 100)
    for b in sorted(rows, key=lambda k: -rows[k]['refs']):
        r = rows[b]
        io = ' '.join(f'{v:08X}' for v in sorted(r['io']))
        pw = ' '.join(f'{v:08x}' for v in sorted(r['ptrs']))
        print(f'{b:26s} {r["refs"]:5d}  {io:34s} {pw}')

    if verbose:
        print('\nreferencing sites:')
        for va in sorted(ptrs):
            if hits[va]:
                sites = ' '.join(f'{s:08x}' for s in hits[va])
                print(f'  {va:08x} -> {ptrs[va]:08X}  {block(ptrs[va])}\n      {sites}')


if __name__ == '__main__':
    main('-v' in sys.argv)
