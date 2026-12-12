#!/usr/bin/env python3
"""Port the savestate menu patch's POPS offsets from one POPS build to another.

    port_menu_offsets.py pops_01g.prx pops_03g.prx

Takes the offsets menu.c and diag.c use for the 6.61 pops_01g (PSP-1000) and
finds the same places in another decrypted POPS: code by matching the
surrounding instructions with address fields masked out, data (jump tables,
globals) by decoding the same lui/lo pair at the matched code site.  Prints a
table to paste into menu.c, plus every check that failed.
"""
import struct
import sys

# name: (offset in 01g, kind)  kind: code | data
CODE = {
    'ADD_ITEM': 0x284ec, 'ADD_CALL': 0x29e00, 'CLOSE': 0x24fd8,
    'BACK_CALL': 0x30f58, 'X3': 0x30fa8, 'CASE3': 0x3102c, 'X46': 0x30fe4,
    'CASE46': 0x3108c, 'GENERIC': 0x30f3c, 'NOOP': 0x33708, 'END': 0x3370c,
    'LBL7_BEQ': 0x2540c, 'RENDER': 0x369e8,
    'MENU_PEEK1': 0x28010, 'MENU_PEEK2': 0x34c30,
}
DATA = {
    'JT_LOGIC': 0xfe988, 'JT_DRAWA': 0xfe658, 'JT_DRAWB': 0xfe7ac,
    'DRAWTAB': 0xfd840, 'STRTAB': 0xf3d04, 'LANG': 0x163610,
    'STATE': 0x14d090, 'COUNT': 0x14d098, 'REV': 0x14ecd0, 'L2P': 0x14ecf0,
    'P2L': 0x14ed10, 'ACT': 0x14ed30,
}


def image(path):
    d = open(path, 'rb').read()
    phoff = struct.unpack_from('<I', d, 0x1c)[0]
    phnum = struct.unpack_from('<H', d, 0x2c)[0]
    img = bytearray()
    text_end = 0
    data_va = 0
    for i in range(phnum):
        ty, off, va, pa, fsz, msz, fl, al = struct.unpack_from('<8I', d, phoff + 32 * i)
        if ty != 1:
            continue
        if len(img) < va + msz:
            img += bytes(va + msz - len(img))
        img[va:va + fsz] = d[off:off + fsz]
        if va == 0:
            text_end = fsz
        else:
            data_va = va
    return bytes(img), text_end, data_va


def w(img, off):
    return struct.unpack_from('<I', img, off)[0]


IMM_OPS = set(range(8, 16)) | set(range(32, 47)) | {0x31, 0x35, 0x39, 0x3d}


BRANCH_OPS = {1, 4, 5, 6, 7, 20, 21, 22, 23}
LOOSE = False                           # also mask branch offsets


def mask(x):
    op = x >> 26
    if op in (2, 3):                    # j / jal: absolute target
        return x & 0xfc000000
    if op in IMM_OPS:                   # lui, addiu, lw, sw ...: immediate
        return x & 0xffff0000
    if LOOSE and op in BRANCH_OPS:      # a branch out of a switch moves
        return x & 0xffff0000
    return x


def find_code(a, b, b_text, off, before=12, after=12):
    """Strict match first; only if that finds nothing, mask branches too."""
    global LOOSE
    LOOSE = False
    hits = _find_code(a, b, b_text, off, before, after)
    if not hits:
        LOOSE = True
        hits = _find_code(a, b, b_text, off, before, after)
        LOOSE = False
    return hits


def _find_code(a, b, b_text, off, before, after):
    lo = max(0, off - 4 * before)
    sig = [mask(w(a, x)) for x in range(lo, off + 4 * after, 4)]
    hits = []
    n = len(sig)
    first = sig[0]
    for s in range(0, b_text - 4 * n, 4):
        if mask(w(b, s)) != first:
            continue
        if all(mask(w(b, s + 4 * i)) == sig[i] for i in range(1, n)):
            hits.append(s + (off - lo))
    return hits


def map_site(a, a_text, b, b_text, p):
    """p in a -> the same place in b, or None.  Twin functions (same code,
    different tables) are told apart by their order, which both builds keep."""
    for win in (6, 12, 24):
        hits = find_code(a, b, b_text, p, win, win)
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            own = find_code(a, a, a_text, p, win, win)
            if len(own) == len(hits) and p in own:
                return hits[own.index(p)]
    return None


def data_refs(img, text_end, target, slack=0x400):
    """Code sites (lui offset, lo offset, delta) that form target+delta."""
    out = []
    for p in range(0, text_end, 4):
        x = w(img, p)
        if x >> 26 != 0x0f:
            continue
        rt = (x >> 16) & 31
        hi = (x & 0xffff) << 16
        for q in range(p + 4, min(p + 40, text_end), 4):
            y = w(img, q)
            op = y >> 26
            if op in IMM_OPS and op != 0x0f and ((y >> 21) & 31) == rt:
                addr = (hi + struct.unpack('<h', struct.pack('<H', y & 0xffff))[0]) & 0xffffffff
                if abs(addr - target) <= slack:
                    out.append((p, q, target - addr))
                break
    return out


def lo_addr(img, p, q):
    hi = (w(img, p) & 0xffff) << 16
    lo = struct.unpack('<h', struct.pack('<H', w(img, q) & 0xffff))[0]
    return (hi + lo) & 0xffffffff


def main():
    # In the PRX file, code addresses the data segment relative to its own
    # start (relocation type), and text/rodata relative to 0.
    a, a_text, a_dva = image(sys.argv[1])
    b, b_text, b_dva = image(sys.argv[2])
    res = {}
    bad = []
    for name, off in CODE.items():
        hits = None
        for win in (12, 8, 6, 4):
            hits = find_code(a, b, b_text, off, win, win)
            if len(hits) == 1:
                break
        if hits and len(hits) == 1:
            res[name] = hits[0]
        else:
            bad.append('%s: %d matches' % (name, len(hits or [])))
    for name, off in DATA.items():
        votes = {}
        rel = a_dva if off >= a_dva else 0
        for p, q, delta in data_refs(a, a_text, off - rel, 0x40)[:40]:
            pb = map_site(a, a_text, b, b_text, p)
            if pb is None:
                continue
            qb = pb + (q - p)
            if (w(b, pb) >> 26) != 0x0f:
                continue
            v = (lo_addr(b, pb, qb) + delta + (b_dva if rel else 0)) & 0xffffffff
            votes[v] = votes.get(v, 0) + 1
        if votes:
            best = max(votes, key=votes.get)
            res[name] = best
            if len(votes) > 1:
                bad.append('%s: votes %s' % (name, {hex(k): v for k, v in votes.items()}))
        else:
            bad.append('%s: no code reference matched' % name)
    for name in list(CODE) + list(DATA):
        src = CODE.get(name, DATA.get(name))
        print('%-11s 01g 0x%06x  ->  0x%06x' % (name, src, res[name]) if name in res
              else '%-11s 01g 0x%06x  ->  ?' % (name, src))
    for x in bad:
        print('WARN', x)
    return res


if __name__ == '__main__':
    main()
