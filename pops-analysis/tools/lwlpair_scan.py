#!/usr/bin/env python3
r"""Find the unaligned-load sequence that POPS mis-executes.

THE SHAPE OF THE BUG (Mortal Kombat Trilogy, SLUS-00330, 2026-12-09)

    lwl  r, X(b)
    lwr  r, Y(b)          (either order)
    nop
    LOAD r, off(r)        lh / lb / lw / lhu / lbu, destination == base == r

Current POPS (3.71+; 3.52 is fine) returns garbage for the final load --
measured 0x0000ffff where memory held 0, re-reading the same address a few
instructions later gave the right value.  BOTH features are needed: filling
the nop gap with any independent instruction, OR loading into a register
other than the base, each cures it (both verified on hardware).

RARITY: a C compiler almost never emits this -- it needs a pointer stored at an
unaligned offset.  It comes from hand-written assembly with an unaligned-load
macro (Midway).  20 other games/discs scanned: zero hits.  MKT: 58 in
TRILOGY.EXE and 7 in FLUFF.BIN.

FIX: in place, no free space needed.  `mkt_lwlpair.py` is the planner used for
MKT -- rename the pointer register to $at when $at is dead (liveness checked),
otherwise hoist an independent instruction into the nop.

    python3 lwlpair_scan.py <disc.bin|disc.cue|file.exe> ...

For a .bin/.cue every file in the ISO9660 tree is scanned (code can live in
overlays and data files); a bare file is scanned as-is.  Prints NOT ANALYSABLE
when the image cannot be walked -- never "clean".
"""
import os, struct, sys

LOADS = {0x20, 0x21, 0x23, 0x24, 0x25}


def op(x): return x >> 26
def rs(x): return (x >> 21) & 31
def rt(x): return (x >> 16) & 31


def scan_words(data):
    """Return (lwl/lwr pairs, [offsets of the bad sequence]).

    Vectorised: TEST.DLV-sized files (640 MB, Eggs of Steel) made the old
    per-word Python list run the machine out of memory and get OOM-killed."""
    import numpy as np
    n = len(data) // 4
    if n < 5:
        return 0, []
    W = np.frombuffer(data, dtype='<u4', count=n)
    a, b, d = W[:-4], W[1:-3], W[3:-1]
    oa, ob = a >> 26, b >> 26
    ra, rb = (a >> 16) & 31, (b >> 16) & 31
    pair = (((oa == 0x22) & (ob == 0x26)) | ((oa == 0x26) & (ob == 0x22))) & (ra == rb) & (ra != 0)
    od = d >> 26
    load = (od == 0x20) | (od == 0x21) | (od == 0x23) | (od == 0x24) | (od == 0x25)
    hit = pair & (W[2:-2] == 0) & load & (((d >> 21) & 31) == ra) & (((d >> 16) & 31) == ra)
    return int(pair.sum()), [4 * int(i) for i in np.nonzero(hit)[0]]


def iso_files(path):
    """Yield (name, bytes) for every file on a MODE2/2352 or 2048-byte image."""
    if path.lower().endswith('.cue'):
        for line in open(path, errors='replace'):
            if line.strip().upper().startswith('FILE'):
                name = line.split('"')[1]
                path = os.path.join(os.path.dirname(path), name)
                break
    import mmap
    f = open(path, 'rb')
    b = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    if b[0x9319:0x931e] == b'CD001':                        # 2352-byte raw
        U = lambda lba: b[lba * 2352 + 24:lba * 2352 + 24 + 2048]
    elif b[0x8001:0x8006] == b'CD001':                      # 2048-byte ISO
        U = lambda lba: b[lba * 2048:lba * 2048 + 2048]
    else:
        raise ValueError('no ISO9660 volume descriptor')
    out = []

    def walk(lba, size, prefix, depth=0):
        if depth > 16: return
        data = b''.join(U(lba + k) for k in range((size + 2047) // 2048))
        o = 0
        while o < len(data):
            n = data[o]
            if n == 0:
                o = (o // 2048 + 1) * 2048
                continue
            elba = struct.unpack_from('<I', data, o + 2)[0]
            esz = struct.unpack_from('<I', data, o + 10)[0]
            flags, nl = data[o + 25], data[o + 32]
            name = data[o + 33:o + 33 + nl]
            if name not in (b'\x00', b'\x01'):
                nm = prefix + '/' + name.decode(errors='replace')
                if flags & 2:
                    walk(elba, esz, nm, depth + 1)
                else:
                    out.append((nm, (lambda elba=elba, esz=esz: b''.join(U(elba + k) for k in range((esz + 2047) // 2048))[:esz])))
            o += n
    pvd = U(16)
    walk(struct.unpack_from('<I', pvd, 158)[0], struct.unpack_from('<I', pvd, 166)[0], '')
    return out


def main(paths):
    worst = 0
    for p in paths:
        try:
            try:
                files = iso_files(p)
            except ValueError:                  # no ISO9660 volume: a bare executable
                if p.lower().endswith('.cue'): raise
                files = [(os.path.basename(p), (lambda p=p: open(p, 'rb').read()))]
        except Exception as e:
            print(f'NOT ANALYSABLE  {p}: {e}')
            worst = max(worst, 2)
            continue
        total = 0
        for name, load in files:
            pairs, hits = scan_words(load())
            if hits:
                total += len(hits)
                print(f'  {len(hits):4d} hits  {pairs:5d} lwl/lwr pairs  {name}   '
                      f'first at file offset {hits[0]:#x}')
        print(f'{"HIT" if total else "no hits"}: {total} sequence(s) in {len(files)} file(s)  {p}')
        worst = max(worst, 1 if total else 0)
    return worst


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1:]))
