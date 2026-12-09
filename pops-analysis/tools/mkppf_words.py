#!/usr/bin/env python3
"""Write a PPF that replaces words in a PS-X EXE on a raw MODE2/2352 disc image.

usage: mkppf_words.py <disc.cue> <out.ppf> <EXE path, e.g. MONKEY/SLUS_007.65> "<desc>" ADDR=OLD:NEW [ADDR=OLD:NEW ...]

Each ADDR is a RAM address inside the executable's load image.  OLD is the
word the disc must currently hold there (checked; nothing is written on a
mismatch), NEW the replacement.  The PPF is made against the data track, the
file pop-fe takes its gamedb md5 from.
"""
import os, struct, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ppf as ppflib
from mkppf_mkt_lwlfix import data_track, SECTOR, RAWHDR, USER


def find_path(img, path):
    """(lba, size) of a file given as A/B/NAME (any depth) on a raw 2352 image."""
    U = lambda lba: img[lba * SECTOR + RAWHDR:lba * SECTOR + RAWHDR + USER]
    pvd = U(16)
    lba, size = struct.unpack_from('<I', pvd, 158)[0], struct.unpack_from('<I', pvd, 166)[0]
    for part in [x for x in path.split('/') if x]:
        data = b''.join(U(lba + k) for k in range((size + USER - 1) // USER))
        o, hit = 0, None
        while o < len(data):
            ln = data[o]
            if ln == 0:
                o = (o // USER + 1) * USER
                continue
            nm = data[o + 33:o + 33 + data[o + 32]].decode(errors='replace').split(';')[0]
            if nm.upper() == part.upper():
                hit = struct.unpack_from('<I', data, o + 2)[0], struct.unpack_from('<I', data, o + 10)[0]
                break
            o += ln
        if not hit:
            return None
        lba, size = hit
    return lba, size


def main():
    if len(sys.argv) < 6:
        raise SystemExit(__doc__)
    cue, dest, name, desc = sys.argv[1:5]
    img = open(data_track(cue), 'rb').read()
    hit = find_path(img, name)
    if not hit:
        raise SystemExit('%s not on the disc' % name)
    lba, size = hit
    hdr = img[lba * SECTOR + RAWHDR:lba * SECTOR + RAWHDR + USER]
    assert hdr[:8] == b'PS-X EXE', 'not a PS-X EXE'
    taddr, tsize = struct.unpack_from('<II', hdr, 0x18)
    recs = []
    for spec in sys.argv[5:]:
        a, ov = spec.split('=')
        old, new = (int(v, 16) for v in ov.split(':'))
        a = int(a, 16)
        assert taddr <= a < taddr + tsize and a % 4 == 0, 'address %08x outside the load image' % a
        fo = a - taddr + 0x800
        io = (lba + fo // USER) * SECTOR + RAWHDR + fo % USER
        have = struct.unpack_from('<I', img, io)[0]
        if have != old:
            raise SystemExit('%08x: disc has %08x, expected %08x - nothing written' % (a, have, old))
        data = struct.pack('<I', new)
        if recs and recs[-1][0] + len(recs[-1][1]) == io:
            recs[-1] = (recs[-1][0], recs[-1][1] + data)
        else:
            recs.append((io, data))
        print('  %08x: %08x -> %08x  (image offset 0x%x)' % (a, old, new, io))
    n = ppflib.encode(dest, desc, recs)
    print('%s: %s at LBA %d, %d records -> %s (%d bytes)' % (os.path.basename(cue), name, lba, len(recs), dest, n))


if __name__ == '__main__':
    main()
