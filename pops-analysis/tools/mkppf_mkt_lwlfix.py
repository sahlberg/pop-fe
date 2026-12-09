#!/usr/bin/env python3
"""Build the Mortal Kombat Trilogy PSP fix for ANY release, from its disc image.

usage: mkppf_mkt_lwlfix.py <disc.cue> <out.ppf> [EXE name]

POPS mis-executes `lwl r; lwr r; nop; LOAD r,off(r)` (root cause found on
SLUS-00330 v1.1, 2026-12-09; see mkt_lwlpair.py).  This finds the game
executable on the data track (TRILOGY.EXE, or PSX.EXE on the 1996-09-25
beta), plans the same in-place rewrites with mkt_lwlpair.plan(), refuses to
continue if any site cannot be patched, checks every patched word against the
bytes actually on the disc, and writes a PPF against the data track (the
file pop-fe's gamedb hash is taken from).

FLUFF.BIN (the menu overlay) also contains the pattern; like the
hardware-tested v1.1 fix it is left alone: it is not resident in a fight.
"""
import os, struct, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mkt_lwlpair
import ppf as ppflib
from lwlpair_scan import iso_files

SECTOR, RAWHDR, USER = 2352, 24, 2048


def data_track(cue):
    for line in open(cue, errors='replace'):
        if line.strip().upper().startswith('FILE'):
            return os.path.join(os.path.dirname(cue), line.split('"')[1])
    raise SystemExit('no FILE line in ' + cue)


def find_file(img, name):
    """(lba, size) of a root-directory file on a raw MODE2/2352 image."""
    assert img[0x9319:0x931e] == b'CD001', 'not a raw 2352-byte ISO9660 image'
    U = lambda lba: img[lba * SECTOR + RAWHDR:lba * SECTOR + RAWHDR + USER]
    pvd = U(16)
    root, rsize = struct.unpack_from('<I', pvd, 158)[0], struct.unpack_from('<I', pvd, 166)[0]
    data = b''.join(U(root + k) for k in range((rsize + USER - 1) // USER))
    o = 0
    while o < len(data):
        ln = data[o]
        if ln == 0:
            o = (o // USER + 1) * USER
            continue
        nl = data[o + 32]
        nm = data[o + 33:o + 33 + nl].decode(errors='replace').split(';')[0]
        if nm.upper() == name.upper():
            return struct.unpack_from('<I', data, o + 2)[0], struct.unpack_from('<I', data, o + 10)[0]
        o += ln
    return None


def main():
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    cue, dest = sys.argv[1], sys.argv[2]
    img = open(data_track(cue), 'rb').read()
    names = [sys.argv[3]] if len(sys.argv) > 3 else ['TRILOGY.EXE', 'PSX.EXE']
    for name in names:
        hit = find_file(img, name)
        if hit:
            break
    else:
        raise SystemExit('none of %s on the disc' % names)
    lba, size = hit
    exe = b''.join(img[(lba + k) * SECTOR + RAWHDR:(lba + k) * SECTOR + RAWHDR + USER]
                   for k in range((size + USER - 1) // USER))[:size]
    mkt_lwlpair.load(exe)
    out, skipped = mkt_lwlpair.plan()
    if skipped:
        raise SystemExit('sites with no safe in-place transform: %r' % skipped)
    if not out:
        raise SystemExit('no sites found in ' + name)

    def image_off(va):
        fo = va - mkt_lwlpair.TADDR + 0x800
        return (lba + fo // USER) * SECTOR + RAWHDR + fo % USER

    spans = sorted((va, va + 4 * len(w)) for va, w in out.items())
    for (a0, a1), (b0, b1) in zip(spans, spans[1:]):
        assert a1 <= b0, 'overlapping patches at %08x and %08x' % (a0, b0)
    recs, changed = [], 0
    for va in sorted(out):
        for k, word in enumerate(out[va]):
            a = va + 4 * k
            old = mkt_lwlpair.W[(a - mkt_lwlpair.TADDR) // 4]
            io = image_off(a)
            assert struct.unpack_from('<I', img, io)[0] == old, hex(a)   # disc == planner's view
            if word == old:
                continue
            changed += 1
            data = struct.pack('<I', word)
            # a word never straddles a sector (2048 is a multiple of 4); merge runs
            if recs and recs[-1][0] + len(recs[-1][1]) == io:
                recs[-1] = (recs[-1][0], recs[-1][1] + data)
            else:
                recs.append((io, data))
    desc = 'MKT PSP: POPS lwl/lwr+load fix, %d sites' % len(out)
    nbytes = ppflib.encode(dest, desc, recs)
    print('%s: %s at LBA %d, load 0x%08x, %d sites, %d words changed, %d records -> %s (%d bytes)'
          % (os.path.basename(cue), name, lba, mkt_lwlpair.TADDR, len(out), changed, len(recs), dest, nbytes))


if __name__ == '__main__':
    main()
